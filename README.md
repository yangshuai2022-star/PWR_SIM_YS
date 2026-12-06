# PWR_SIM_YS

**简体中文** | [English](README_EN.md)

> Release `v0.2.0`（同步自 `main`）：新增守恒型 **MNA-DAE 网表引擎 (`sim_ys_circuit.h`)**、连续 **ABM 行为建模与时序数字逻辑 (`sim_ys_abm`)**、**UCC28180 连续 PFC 模型** 与 **macOS arm64 + Windows 11 x64 双平台预编译二进制 (`libsim_ys_core.dylib` / `sim_ys_core.dll`)**，连同 240 点多核 Virtual FRA 与统一桌面示波器全部通过四项隔离门禁验证。

> **免许可证费用的工程级开关电源仿真与数字控制闭环验证平台——让用户真实 C99 控制代码直接在变步长开关电路与 DSP 外设时序中运行，并一键完成 Virtual FRA 扫频、裕度评估与示波器复核。**

TR-BDF2 Variable-Step Stiff ODE · MNA-DAE Netlist · Continuous ABM & Logic · Superdense-Time Events · DSP Peripherals · 240-pt Virtual FRA · Exact H(z) & C99 · macOS arm64 + Windows 11 x64 · Open-Core ABI

![Python](https://img.shields.io/badge/Python-%3E%3D3.10-blue)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon%20arm64-black)
![Windows](https://img.shields.io/badge/Windows%2011-x64%20(Ready)-0078D6)
[![GitHub Release](https://img.shields.io/github/v/release/yangshuai2022-star/PWR_SIM_YS)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-orange)

**PWR_SIM_YS** 是开源电力电子工具库 [**power-design-toolkit**](https://github.com/yangshuai2022-star/power-design-toolkit) 作者（**杨帅 / Yang Shuai**）开发的开关级数字控制时域-频域联合仿真工作区。它将**变步长刚性电路求解、DSP 软硬件闭环外设、240 点正交解调虚拟扫频 (Virtual FRA)、精确离散控制器 $H(z)$、单文件 `float32_t` C99 代码生成与 PyQtGraph OpenGL 示波器**整合进一个独立、零商业仿真许可证依赖的工程仓库中。

### 四条核心工程准则

1. **真实 DSP 软硬件闭环，而不是理想数学框图**：每个开关周期按真实芯片时序推进——`PWM/PFM/PS SOC 触发 -> ADC S+H 与转换延时 -> ADCINT ISR (默认 5 µs 计算延时) -> 影子寄存器写入 -> ZERO 装载 -> 互补死区 RED/FED -> PWL/MOSFET Coss 功率级`，同步建模纳秒级 `DAC + 周期斜坡 + COMP(LEB + 35 ns 延时) + XBAR CBC/OST` 硬件快保护路径。
2. **精确离散 $H(z)$ 语义，禁止二次重拟合**：下游控制器包装 (`SimDiscreteTf`) 与 C99 头文件直接使用 `power_control_tools` 产出的精确 `sos` / `b,a` 差分方程系数与抗饱和状态冻结逻辑，并强校验控制器 `fs_hz == f_sw_hz`。
3. **开源外壳与闭源计算内核清晰隔离**：底层 `TR-BDF2` / `MNA-DAE` / `PWL` / `WFS` 数值内核通过仅含 `95` 个 `sim_ys_*` / `wfs_writer_*` 不透明句柄 API 的脱敏动态库提供；DSP 外设、模拟/逻辑/ABM 行为建模库、控制算法、拓扑示例、工具链与桌面示波器**全部开源可读、可自由扩展**。
4. **软件指标与硬件签核严格分层**：编译通过、时域稳态指标、`0` 直通、`0` ISR 过载和 Bode 相位/增益裕度仅代表**软件与模型级证据**，不替代实际功率板的高压隔离、散热与实测环路签核。

---

## 1. 端到端闭环架构与实测效果

```mermaid
flowchart TD
    A["Step 1: 01_sim_config.json (含 Schema 校验)"] --> B["DSP 外设层 (peripherals/: PWM/ADC/DAC/COMP/XBAR)"]
    C["Step 2: 02_user_controller.h (用户纯 C99 控制律)"] --> B
    D["Step 3: 03_user_plant.c (功率级状态方程与信号总线)"] --> E["Open-Core 刚性变步长内核 libsim_ys_core"]
    B --> E
    E --> F["单文件 .wfs 波形档案 + tools/analyze_wfs.py 无头验收"]
    E --> G["C99 正交解调探头 + DspWarmCheckpoint 多核 Virtual FRA (240 点)"]
    G --> H["power_control_tools.fra (反嵌 / Fc·PM·GM·Ms·Mt / 自动整定 3P3Z)"]
    H --> I["导出精确 ctrl_tuned.json 与 C99 float32_t .h -> 回灌开关级闭环复验"]
    F --> J["统一桌面 Scope (时域波形 + 死区放大 + Bode 叠加对比)"]
    H --> J
```

### 实测示例：`48 V → 12 V` 同步 Buck 电压模式（`100 kHz`，`5 µs` ISR，`50 ns` 死区，`4 Ω → 2 Ω` 负载阶跃）

使用内置完整工程 [`user_config/projects/demo_buck_48v12v/`](user_config/projects/demo_buck_48v12v) 一键跑通“开环 → 基线 `2P2Z` 闭环 → 240 点 Virtual FRA → 自动整定 `3P3Z` → 开关级复验”的实测指标与截图如下：

| 工况 | 稳态 `Vout` 均值 / 纹波 `p2p` | 启动 `Vout` 峰值 / `IL_peak` | 穿越频率 `Fc` | 相位裕度 `PM` | 增益裕度 `GM` | `Ms / Mt` | 扫频耗时（14 核）与安全校核 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **开环** (`open-loop`) | `11.913 V` / `107.7 mV` | `12.01 V` / `9.669 A` | — | — | — | — | `shoot_through=0`, `overruns=0`, `ost=0` |
| **基线 `2P2Z` 闭环** | `11.994 V` / `102.8 mV` | `12.32 V` / `9.895 A` | `3431.11 Hz` | `38.51°` | `16.67 dB` | `1.736 / 1.529` | `REVIEW_PM`；**240 点**（`90.08 pts/dec`）`5.677 s`，`0` 告警 |
| **自动整定 `3P3Z` 闭环** | `11.994 V` / `102.7 mV` | `12.16 V` / `9.119 A` | **`5002.89 Hz`** | **`54.93°`** | **`7.31 dB`** | `1.802 / 1.280` | **`PASS`**；**240 点** `5.598 s`，`shoot_through=0`, `overruns=0`, `ost=0` |

![Buck VMC 开环、基线 2P2Z 与自动整定 3P3Z 时域对比波形（含 50 ns 死区放大）](DC/assets/buck_vmc_waveforms.png)

![Buck VMC 原生 Virtual FRA 240 点整定前后 Bode 对比图](DC/assets/buck_vmc_bode.png)

---

## 2. 核心能力矩阵

| 模块 | 关键能力 | 对应目录 / 入口 |
| :--- | :--- | :--- |
| **Open-Core 数值求解与 MNA 引擎** | 刚性变步长 `TR-BDF2`、守恒型 `MNA-DAE` 网表求解 (`sim_ys_circuit.h`)、`Superdense-Time` 混合事件、稠密 LU (`SimScaledLu`)、PWL 矩阵指数与单文件 `.wfs` 归档 | `lib/`、`include/sim_ys/`、`python/sim_ys/` |
| **连续 ABM 与数字逻辑器件库** | 连续运放/跨导放大/滞回比较器/ZCD/载波、时域 `TABLE/FREQ` 卷积、D/SR/JK 触发器、计数器、非线性 `I-V` 器件与 `sim_ys_abm` 静态包装 | [`devices/`](devices/abm/abm_blocks.c)、[`DC/ANALOG_ABM.md`](DC/ANALOG_ABM.md) |
| **芯片无关 DSP 外设层** | 兼容 TI C2000 / STM32G474 语义的 `PWM` / `PFM` / `Phase-Shift` 调制器、`ZERO` 影子装载、互补 `RED/FED` 死区、`16` 通道 ADC SOC/EOC、`DAC+斜坡`、`COMP+LEB`、`XBAR CBC/OST` 与 `DspWarmCheckpoint` 热启动快照 | [`peripherals/`](peripherals/dsp_subsystem.h)、[`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) |
| **功率/模拟/控制原语库** | 零 `malloc` 纯 C99 MOSFET（含非线性 `Coss` 表与体二极管）、PWL 二极管、比较器/ZCD、DF2T SOS 滤波器、`SimDiscreteTf`（精确 `H(z)` + 抗饱和）与自动整定 C99 单文件代码生成 | `devices/`、`control/`、`power_control_tools/` |
| **240 点多核 Virtual FRA** | 零分配 C99 `3x3` 正交最小二乘解调探头、遇到饱和自动缩幅重扫、相位解缠绕、`Fc/PM/GM/Ms/Mt` 计算、旧控制器反嵌与 `1p1z/2p2z/3p3z/type_ii/type_iii/pidf` 自动综合 | [`tools/fra_sweep.py`](tools/fra_sweep.py) |
| **Step-by-Step 用户工作区** | 四步工程模板 + IDE JSON Schema 悬停提示 + 零依赖物理/DSP 范围前置校验器（`--validate-only`） + 内置可直接运行示例 | [`user_config/`](user_config/README.md)、[`DC/USER_CONFIG_MANUAL.md`](DC/USER_CONFIG_MANUAL.md) |
| **统一桌面示波器 Scope** | PySide6 + PyQtGraph OpenGL 示波器，同一窗口既支持多轴 `.wfs` 波形/死区/求解器诊断查看，也支持 FRA `.csv` 双图 Bode 浏览与多曲线叠加对比 | `scope/`、[`tools/open_scope.py`](tools/open_scope.py) |
| **参考拓扑与行为模型案例** | 同步 Buck VMC（开环/闭环/FRA）、同步 Buck PCMC、LLC 半桥、`buck_mna_demo`（MNA 网表）、`abm_compensation` / `current_mirror_ramp`、UCC28180 连续 PFC 与 B2 插件 (`--ctrl-plugin`) | `topologies/`、`examples/`、[`user_config/projects/ucc28180_082511/`](user_config/projects/ucc28180_082511) |

---

## 3. Open-Core 架构、平台支持与授权说明

| 目标平台 | 当前支持状态 | 获取与运行方式 |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | **克隆即可直接运行** | 仓库已内置脱敏 `lib/libsim_ys_core.dylib`、`lib/libsim_ys_abm.a` 与预编译 `bin/*` |
| **Windows 11 x64 (`x86_64`)** | **克隆即可直接运行（同步提供 Release 包）** | 仓库已随仓内置 MSVC 编译的 `lib/sim_ys_core.dll`、`lib/sim_ys_core.lib`、`lib/sim_ys_abm.lib` 与 `bin/*.exe`（亦可在 [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases) 下载对应压缩包） |

> **授权边界（[LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md)）**：
> - 个人学习、高校科研及非商业技术评估可免费使用；
> - **任何商业使用或二次商业分发前，必须事先通知作者（见文末联系方式）并获得书面授权**；
> - 严禁对 `sim_ys_core` 动态库进行逆向工程、反编译或绕过 ABI 边界。

---

## 4. 环境安装与初始化（Setup）

完整图文说明与常见报错排查见 [**安装配置指南 (DC/SETUP_GUIDE.md)**](DC/SETUP_GUIDE.md)。

### macOS Apple Silicon (`arm64`)

要求 **Python >= 3.10**（macOS 系统自带 `/usr/bin/python3` 为 3.9，缺少 `PySide6`/`scipy`，建议 `brew install python@3.12`）：

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# 一键创建 .venv、安装 numpy/scipy/PySide6/pyqtgraph、解除隔离属性并运行冒烟自检
./setup_env.sh
```

<details>
<summary>手动等价命令（如不使用 setup_env.sh）</summary>

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
xattr -dr com.apple.quarantine lib bin
```

</details>

### Windows 11 x64

```powershell
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS
# 预编译的 sim_ys_core.dll / sim_ys_core.lib / sim_ys_abm.lib 与 bin/*.exe 已随仓内置（亦可从 Releases 单独下载）
# 运行一键环境配置（需要 Python >= 3.10；如需自行编译 03_user_plant.c 需安装 Visual Studio / Build Tools）
.\setup_env.ps1
```

---

## 5. 快速上手：3 分钟跑通完整闭环、扫频与示波器

### 5.1 路线 A：零修改先跑通预编译示例与内置 `demo_buck_48v12v`

```sh
# 1) 零编译直接运行预编译 48V->12V Buck VMC 闭环仿真 + 负载阶跃
#    （Windows 请将 ./bin/buck_vmc_sim 替换为 .\bin\buck_vmc_sim.exe，.venv\bin\python 替换为 .venv\Scripts\python）
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs

# 2) 无头定量验收（检查稳态均值/纹波、直通=0、死区实测与开关频率）
.venv/bin/python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 3) 打开统一示波器查看时域波形、死区边缘与求解器步长诊断
.venv/bin/python tools/open_scope.py demo_cl.wfs

# 4) 或者直接一键跑通内置 Step-by-Step 示例（自动校验 -> 编译 -> 闭环 -> 240 点 FRA -> 弹窗看图）
.venv/bin/python user_config/projects/demo_buck_48v12v/04_run_sim.py --mode closed-loop --fra --open-scope

# 5) 体验新增 UCC28180 连续 PFC / MNA 网表 / ABM 行为建模参考模型
./bin/ucc28180_pfc ucc_demo.wfs 0.01 50
./bin/buck_mna_demo --netlist configs/buck_mna_netlist.json --wfs-out mna_demo.wfs
./bin/abm_compensation --wfs-out abm_demo.wfs
.venv/bin/python tools/open_scope.py ucc_demo.wfs
```

**正常终端预期输出示例**：

```text
USER_SIM (closed-loop) PASS: vout_steady=11.993 V (pp=0.103 V), il_peak=9.895 A, shoot_through=0, overruns=0, ost=0
Summary: vout_mean=11.994 V, vout_pp=0.1028 V, shoot_through=0, wfs=.../out/demo_buck_48v12v_closed-loop.wfs
```

### 5.2 路线 B：用 `user_config/` 接入你自己的拓扑参数与 C 控制代码

所有字段的物理单位、合法上下限、耦合约束与 SDK 接口清单已整理在 [**《Step 1–4 参数字典与 SDK 接入手册》**](DC/USER_CONFIG_MANUAL.md)：

```sh
# 1) 复制标准 4 步模板到个人工程目录（产物自动写入 out/ 且不污染 Git）
cp -r user_config/template_step_by_step user_config/projects/my_buck

# 2) 按手册修改参数与控制律：
#    - 01_sim_config.json    : Vin/Vref/L/C/负载/f_sw/死区/ADC 量程/ISR 延时/扫频（VS Code & Cursor 带 Schema 悬停提示）
#    - 02_user_controller.h  : 替换你的纯 C99 控制律（需保持 USER_CTRL_FS_HZ == f_sw_hz）
#    - 03_user_plant.c       : 同为同步 Buck 时一行无需改；更换拓扑再改状态方程与信号总线

# 3) 零编译前置体检（拦截量程饱和、ISR 过载、死区超界、Nyquist 超限与采样率失配）
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --validate-only --fra

# 4) 一键编译运行开环预检 & 闭环验收
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode open-loop
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop --fra --open-scope
```

> 使用 **Claude Code / Codex / Cursor** 等 AI 助手接入项目时，可直接把 [`user_config/AGENT_PROMPT_TEMPLATE.md`](user_config/AGENT_PROMPT_TEMPLATE.md) 复制给你的 Agent，让它严格按 [`AGENTS.md`](AGENTS.md)、[`DC/USER_CONFIG_MANUAL.md`](DC/USER_CONFIG_MANUAL.md) 与 [`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) 自动完成建模与验证。

### 5.3 路线 C：240 点多核 Virtual FRA 扫频、自动整定与 Bode 叠加对比

```sh
# 1) 对预编译仿真器（或任意 user_sim）跑 240 点并发闭环扫频 + 自动整定 3P3Z + 导出 C99 头文件
PYTHONPATH=.:scope .venv/bin/python tools/fra_sweep.py   --runner ./bin/buck_vmc_sim   --mode complete_loop   --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json   --auto-design --target-fc 7000 --target-pm 55   --out-csv user_config/projects/demo_buck_48v12v/out/loop_before.csv   --out-ctrl-json user_config/projects/demo_buck_48v12v/out/ctrl_tuned.json   --out-ctrl-h user_config/projects/demo_buck_48v12v/out/ctrl_tuned.h

# 2) 用整定后的 3P3Z 控制器跑二次开关级扫频复验
PYTHONPATH=.:scope .venv/bin/python tools/fra_sweep.py   --runner ./bin/buck_vmc_sim   --mode complete_loop   --ctrl-json user_config/projects/demo_buck_48v12v/out/ctrl_tuned.json   --out-csv user_config/projects/demo_buck_48v12v/out/loop_after.csv

# 3) 在同一 Scope 窗口打开 Bode 图（支持点击 "+ 叠加对比 CSV" 叠加 loop_before.csv）
.venv/bin/python tools/open_scope.py user_config/projects/demo_buck_48v12v/out/loop_after.csv
```

### 5.4 路线 D：B2 外部控制插件 (`--ctrl-plugin`) 与全量 CMake 构建

```sh
# 仅编译一个只含控制算法的共享库，直接挂载到预编译仿真器（不重编仿真器本体）
cc -O3 -std=c99 -fvisibility=hidden -shared -Iinclude examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
./bin/buck_vmc_sim --mode closed-loop --ctrl-plugin ./sample_plugin.dylib --wfs-out plugin.wfs

# 或使用 CMake 链接 lib/sim_ys_core 重建所有开源外壳二进制（macOS / Linux / Windows 通用）
cmake -S . -B build_out -DCMAKE_BUILD_TYPE=Release
cmake --build build_out --parallel
```

---

## 6. 仓库目录结构

```text
PWR_SIM_YS/
├── user_config/              # Step-by-Step 用户模板、Schema 约束、demo_buck_48v12v 与 AI 提示词
├── include/sim_ys/           # Open-Core 公开 C ABI 头文件（4 个稳定接口）
├── peripherals/              # 芯片无关 DSP 外设抽象层（PWM/PFM/PS/ADC/DAC/COMP/XBAR/FRA）
├── devices/                  # C99 功率器件（MOSFET/二极管）、模拟比较器/ZCD 与数字逻辑原语
├── control/                  # C99 滤波器、补偿器（精确 H(z) SimDiscreteTf）、Clarke/Park/PLL
├── power_control_tools/      # 控制器综合、相位解缠绕、Fc/PM/GM/Ms/Mt、反嵌与自动整定引擎
├── topologies/               # Buck VMC / Buck PCMC / LLC 半桥开源拓扑入口
├── scope/                    # PySide6 + PyQtGraph 统一时域与 Bode 桌面示波器
├── python/sim_ys/            # Python ctypes 封装与轻量 API
├── tools/                    # fra_sweep.py / analyze_wfs.py / validate_user_config.py / open_scope.py
├── examples/ & configs/      # B2 控制插件、buck_mna_demo、ABM 行为建模与 MNA 网表配置
├── DC/                       # 安装指南、ABM/逻辑手册、UCC28180 手册、AI 工作流手册与实测附图
├── lib/ & bin/               # 脱敏 sim_ys_core 双平台库（macOS arm64 + Win11 x64）与预编译运行器
├── setup_env.sh / .ps1       # macOS 与 Windows 一键 Python 环境初始化脚本
└── CMakeLists.txt            # 开源外壳统一构建脚本
```

---

## 7. 文档索引

首次接入请按[模拟电路分步建模指南](DC/ANALOG_AGENT_STEP_BY_STEP.md)操作。行为库接入可查 [数字逻辑器件](DC/LOGIC_DEVICES.md)、[运放及比较器](DC/ANALOG_DEVICE_INTERFACES.md)、[ABM 信号块](DC/ABM_SIGNAL_INTERFACES.md)和[电气器件与示例](DC/ANALOG_ABM.md)。

- [安装配置与排障指南 (`DC/SETUP_GUIDE.md`)](DC/SETUP_GUIDE.md)
- [Step 1–4 参数字典与 SDK 接入手册 (`DC/USER_CONFIG_MANUAL.md`)](DC/USER_CONFIG_MANUAL.md)
- [连续时间模拟行为模型与 ABM 库 (`DC/ANALOG_ABM.md`)](DC/ANALOG_ABM.md) · [数字逻辑器件 (`DC/LOGIC_DEVICES.md`)](DC/LOGIC_DEVICES.md) · [模拟器件接口 (`DC/ANALOG_DEVICE_INTERFACES.md`)](DC/ANALOG_DEVICE_INTERFACES.md)
- [SIMPLIS 网表到可修改 C 电路模型：UCC28180 连续 PFC (`DC/SIMPLIS_TO_C_UCC28180.md`)](DC/SIMPLIS_TO_C_UCC28180.md)
- [AI Agent 外设建模、C2000/STM32 映射与排障手册 (`DC/AGENT_WORKFLOW_GUIDE.md`)](DC/AGENT_WORKFLOW_GUIDE.md)
- [`user_config/` 使用说明](user_config/README.md) · [`01_sim_config.schema.json`](user_config/01_sim_config.schema.json) · [AI 接入提示词模板](user_config/AGENT_PROMPT_TEMPLATE.md)
- [Agent 工程操作规范 (`AGENTS.md`)](AGENTS.md)
- [开源外壳协议 (`LICENSE`)](LICENSE) · [闭源计算内核许可协议 (`CORE_BINARY_LICENSE.md`)](CORE_BINARY_LICENSE.md)

---

## 8. 验证范围与工程边界

- **当前已验证项**：
  - Open-Core 四项安全与一致性门禁（符号导出白名单、二进制零敏感路径、源码零泄漏、隔离黑盒消费者全流程）通过；
  - `user_config/template_step_by_step/` 与 `demo_buck_48v12v/` 通过配置范围与 `USER_CTRL_FS_HZ` 校验、`open-loop` / `closed-loop` 时域波形质检与 240 点 Virtual FRA + `3P3Z` 闭环复验；
  - 本仓所有测试基准（C99 内核/MNA/ABM/逻辑/外设/控制库/Virtual FRA/Scope/校验器共 58 项）已在开发源码基线上全部通过。
- **未宣称项（明确边界）**：
  - 仿真模型假设固定集总参数（或显式给定的 `Coss`/`Ron`/ESR），**不等同于实际电源板的高压绝缘、驱动寄生振荡、热设计或 EMI/EMC 合格证明**；
  - `user_config/template_step_by_step/` 默认构建同步 Buck 拓扑，其他拓扑（Boost/LLC/PSFB/DAB）需在 `03_user_plant.c` 中显式编写对应功率级方程并独立验证。

---

## 9. 作者与联系方式（Contact）

**作者：杨帅 (Yang Shuai)**

Power Electronics · Digital Power · Embedded Control · Control Algorithms

- **GitHub**：[`yangshuai2022-star`](https://github.com/yangshuai2022-star)
- **关联开源项目**：[`power-design-toolkit`](https://github.com/yangshuai2022-star/power-design-toolkit)（电力电子功率级设计、LLC/PFC/DAB 建模、磁性元件与数字化环路工具箱）
- **Email**：`maileyang@qq.com`
- **WeChat**：`maileyang`
- **技术公众号**：**开关电源仿真与实用设计**（*Switching Power Supply Simulation & Practical Design*）

![公众号与微信二维码（开关电源仿真与实用设计）](DC/assets/wechat_official_account.jpg)

> 反馈 Bug 或建议时，请尽量附上操作系统、Python 版本、使用的拓扑/配置文件（`01_sim_config.json`）、预期结果、实际报错输出及示波器截图。涉及**商业授权与定制合作**请通过 Email 或微信直接联系作者。

---

## 10. 许可协议

- 开源外壳代码遵循 [`LICENSE`](LICENSE)；
- 预编译计算内核 `sim_ys_core` 遵循 [`CORE_BINARY_LICENSE.md`](CORE_BINARY_LICENSE.md)。
