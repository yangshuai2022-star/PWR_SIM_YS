# PWR_SIM_YS

**简体中文** | [English](README_EN.md)

> **AI-First 开关电源仿真与数字控制闭环验证引擎（AI-First CAE · Release `v0.3.2`）**

不同于为人类鼠标点击设计的传统商业 GUI 仿真器（PLECS / SIMPLIS / LTspice / Simulink），**PWR_SIM_YS** 天生为 **AI Agent 自主闭环研发**而构建：**文本契约驱动 + 纯 C99 毫秒级无头求解 + 因果结构化诊断 JSON + 8 原语本地 MCP 服务 + 硬件高保真 DSP 外设与 F28004x SIL 适配器**——工程师定好拓扑、锁定硬件约束与验收红线，即可交由 AI 自主修改控制律、并发跑回归矩阵与 Virtual FRA、依据诊断根因自动迭代并交付波形证据，最终由工程师用统一桌面示波器（Scope）与离线 HTML 报告签核。

![Python](https://img.shields.io/badge/Python-%3E%3D3.10-blue)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon%20arm64-black)
![Windows](https://img.shields.io/badge/Windows%2011-x64%20(Ready)-0078D6)
[![GitHub Release](https://img.shields.io/github/v/release/yangshuai2022-star/PWR_SIM_YS)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-orange)

TR-BDF2 Stiff ODE · POP Steady-State · Sparse LU · MNA-DAE Netlists · Energy & Zeno V&V · Continuous ABM & Logic · DSP EventTrace & Fault Injection · C2000 F28004x SIL · 240-pt Virtual FRA · Exact H(z) & C99 · 8-Tool `sim-ys-mcp` · macOS arm64 + Windows 11 x64

**PWR_SIM_YS** 是开源电力电子工具库 [**power-design-toolkit**](https://github.com/yangshuai2022-star/power-design-toolkit) 作者（**杨帅 / Yang Shuai**）开发的 Open-Core 开关级数字控制联合仿真工作区。

## 本轮新增可运行的参考仿真

公开仓包含 **15 个 Demo、28 个预设工况**。模型和控制源码随仓库提供，开关案例通过公开 C ABI 链接现有的 `sim_ys_core`，在本机重新编译仿真运行器。每次运行生成新的 WFS 和 `report.json`，可在 Scope 查看波形，也可直接读取量化指标与验收项。 [案例目录与运行要求](DC/TI_REFERENCE_DEMOS.md)

| 方向 | 公开案例 | 可核对的行为 |
| --- | --- | --- |
| DC/DC 控制 | Buck VMC / PCMC、四相耦合 Buck、移相全桥 | ADC 量化、比较器关断、死区、交错 PWM 和均流 |
| 隔离与双向 | LLC、DAB SPS / EPS、串联谐振 DAB、CLLLC、两级 OBC | PFM、移相、谐振电流、功率方向和母线阶跃 |
| PFC 和并网 | Vienna、T 型三电平、ANPC、单相 LCL 并网 | 中点恢复、电网电流、SOGI 锁相和 PR 跟踪 |
| 光伏与储能 | 增量电导 MPPT、双向电池化成 | 光照阶跃、恒流转恒压和反向功率 |

**SIM_YS 自研控制。** 开源外壳提供 C99 的 PI/PIF、PR、离散补偿器、数字滤波和锁相环。仿真用 DSP 外设模型把 `PWM/PFM/移相 → ADC → 控制更新 → PWM 装载 → 功率级` 连起来。案例说明给出控制周期和仿真参数，方便从控制函数跟到 WFS 信号。 [C99 控制库](control/) · [DSP 外设](peripherals/) · [整定与 FRA](power_control_tools/)

**TI 公开技术资源。** 案例清单列出官方设计链接。模型参考公开拓扑、控制框图与规格，采用 SIM_YS 接口独立实现。各案例说明标出取自资料的参数和本例选取的仿真假设。TI DigitalPower SDK 提供数字电源设计与应用资料，DCL 提供 PI/PID 和直接型补偿器等参考。 [TI DigitalPower SDK](https://www.ti.com/tool/C2000WARE-DIGITALPOWER-SDK) · [TI C2000 Digital Control Library](https://www.ti.com/tool/C2000-DIGITAL-CONTROL-LIBRARY)

```sh
python -m tools.ti_reference_demo list
python -m tools.ti_reference_demo run tidm_02022_multiphase_buck --scenario load_step
python -m tools.ti_reference_demo verify
```

下图为四相 Buck 本次跑出的负载阶跃和稳态电感电流。约 1.0 kW 到 1.67 kW 的负载变化后，末段输出均值为 12.024 V，各相平均电流最大相差 0.56 A。 [四相 Buck 参数与验收](DC/ti_digitalpower_sdk/tidm_02022_multiphase_buck_demo.md)

![四相耦合 Buck 仿真，负载阶跃与电感电流](DC/assets/ti_four_phase_buck_load_step.png)

<details>
<summary>展开全部 15 个 Demo 的波形</summary>

<details>
<summary>TIDM-DC-DC-BUCK · VMC</summary>

![TIDM-DC-DC-BUCK · VMC 仿真波形](DC/assets/ti_reference_waveforms/tidm_dc_dc_buck_vmc.png)

</details>

<details>
<summary>TIDM-DC-DC-BUCK · PCMC</summary>

![TIDM-DC-DC-BUCK · PCMC 仿真波形](DC/assets/ti_reference_waveforms/tidm_dc_dc_buck_pcmc.png)

</details>

<details>
<summary>TIDA-010054 · DAB</summary>

![TIDA-010054 · DAB 仿真波形](DC/assets/ti_reference_waveforms/tida_010054_dab.png)

</details>

<details>
<summary>TIDA-010062 · LLC</summary>

![TIDA-010062 · LLC 仿真波形](DC/assets/ti_reference_waveforms/tida_010062_llc.png)

</details>

<details>
<summary>TIDM-SOLAR-DCDC · MPPT</summary>

![TIDM-SOLAR-DCDC · MPPT 仿真波形](DC/assets/ti_reference_waveforms/tidm_solar_dcdc_mppt.png)

</details>

<details>
<summary>TIDA-010257 · VIENNA</summary>

![TIDA-010257 · VIENNA 仿真波形](DC/assets/ti_reference_waveforms/tida_010257_vienna.png)

</details>

<details>
<summary>TIDM-02000 · PSFB</summary>

![TIDM-02000 · PSFB 仿真波形](DC/assets/ti_reference_waveforms/tidm_02000_psfb.png)

</details>

<details>
<summary>TIDA-010086 · BATTERY</summary>

![TIDA-010086 · BATTERY 仿真波形](DC/assets/ti_reference_waveforms/tida_010086_battery.png)

</details>

<details>
<summary>TIDM-02002 · CLLLC</summary>

![TIDM-02002 · CLLLC 仿真波形](DC/assets/ti_reference_waveforms/tidm_02002_clllc.png)

</details>

<details>
<summary>TIDM-02013 · OBC</summary>

![TIDM-02013 · OBC 仿真波形](DC/assets/ti_reference_waveforms/tidm_02013_obc.png)

</details>

<details>
<summary>TIDA-01606 · TNPC</summary>

![TIDA-01606 · TNPC 仿真波形](DC/assets/ti_reference_waveforms/tida_01606_tnpc.png)

</details>

<details>
<summary>TIDA-010210 · ANPC</summary>

![TIDA-010210 · ANPC 仿真波形](DC/assets/ti_reference_waveforms/tida_010210_anpc.png)

</details>

<details>
<summary>TIDA-010966 · SRDAB</summary>

![TIDA-010966 · SRDAB 仿真波形](DC/assets/ti_reference_waveforms/tida_010966_srdab.png)

</details>

<details>
<summary>TIDM-02022 · MULTIPHASE BUCK</summary>

![TIDM-02022 · MULTIPHASE BUCK 仿真波形](DC/assets/ti_reference_waveforms/tidm_02022_multiphase_buck.png)

</details>

<details>
<summary>TIDM-HV-1PH-DCAC · LCL</summary>

![TIDM-HV-1PH-DCAC · LCL 仿真波形](DC/assets/ti_reference_waveforms/tidm_hv_1ph_dcac_lcl.png)

</details>

</details>

### 四条核心工程准则

1. **AI-First 文本契约、因果诊断与防篡改护栏**：用 [`sim_spec.schema.json`](user_config/sim_spec.schema.json)（`sim_spec.v1`）声明多工况、硬件锁定参数（`locked_hardware`）和硬/软验收红线；每次仿真同时输出 `.wfs` 波形与紧凑的 `diagnosis.v1`（`< 4 KB`，直接定位过流/跳闸/饱和事件链、断言裕度和求解器信任度）；[`sim-ys-mcp`](mcp/sim_ys_mcp/README.md) 通过 8 个工具与 `BudgetGuard` 强制拦截非法改参并在预算耗尽时自动回滚至最佳快照。
2. **硬件高保真 DSP 闭环与 C2000 F28004x 主机侧 SIL**：每个开关周期按真实芯片时序推进——`PWM/PFM/PS SOC -> ADC S+H/延时 -> ADCINT ISR (默认 5 µs) -> ZERO 装载 -> 互补 RED/FED 死区 -> PWL/MNA 功率级` 与 `DAC + 斜坡 -> COMP(LEB + 35 ns) -> XBAR CBC/OST`；结合零 `malloc` 事件环（[`dsp_event_trace.h`](peripherals/dsp_event_trace.h)）、故障注入（[`dsp_fault_inject.h`](peripherals/dsp_fault_inject.h)）与 [F28004x DriverLib/寄存器影子桥](mcu_adapters/c2000_f28004x/README.md)，让 C2000 控制 ISR 代码零误差在主机闭环回放。
3. **精确离散 $H(z)$ 语义与 Open-Core 架构隔离**：脱敏内核库 `libsim_ys_core` 仅导出 `102` 个 `sim_ys_*` / `wfs_writer_*` 句柄 ABI，提供 `TR-BDF2`、稀疏 LU `MNA-DAE`、`POP` 周期稳态、`.ckpt` 快照及能量/Zeno V&V 审计；外设、ABM/逻辑、控制库、F28004x 适配、MCP 与 Scope 全部开源；`SimDiscreteTf` 与自动整定导出的 `float32_t` C99 头文件严守 `fs_hz == f_sw_hz`。
4. **软件指标与硬件签核严格分层**：编译通过、零直通、零 ISR 过载、双容差收敛（`--verify-convergence`）、Bode 相位/增益裕度及 MCP PASS 报告仅构成**软件与集总模型证据**，绝不替代真实功率板高压隔离、温升、寄生振荡与示波器实测签核。

---

## 1. AI-First 端到端闭环架构与实测效果

```mermaid
flowchart TD
    A["sim_spec.v1 契约<br/>(工况矩阵 + locked_hardware + 验收断言)"] --> B["sim-ys-mcp (8 原语 + BudgetGuard)<br/>tools/run_matrix.py 并发调度"]
    C["用户 C99 控制律 / F28004x SIL<br/>02_user_controller.h / DriverLib Shim"] --> D["DSP 外设层 (peripherals/)<br/>EventTrace + FaultInject + Virtual FRA Probe"]
    E["声明式 MNA 网表 / 03_user_plant.c<br/>Buck / Boost / LLC / DAB + ABM"] --> F["Open-Core 内核 libsim_ys_core (102 ABI)<br/>TR-BDF2 / POP 稳态 / Sparse LU / .ckpt / 能量+Zeno V&V"]
    B --> D
    D --> F
    F --> G["diagnosis.v1 (&lt;4 KB 因果诊断)<br/>+ 单文件 .wfs + 240 点 Virtual FRA"]
    G --> H{"AI 自动整定与双容差复验<br/>(--auto-design 3P3Z & --verify-convergence)"}
    H -->|失败| B
    H -->|PASS| I["compare_bench.py 台架对标 + sim_pack_review HTML<br/>统一桌面 Scope (A/B 光标 / FFT / THD / CSV 叠加)"]
```

### 实测示例：`48 V → 12 V` 同步 Buck 电压模式（`100 kHz`，`5 µs` ISR，`50 ns` 死区，`4 Ω → 2 Ω` 负载阶跃）

使用内置完整工程 [`user_config/projects/demo_buck_48v12v/`](user_config/projects/demo_buck_48v12v) 与 [`tools/ai_tuning_demo.py`](tools/ai_tuning_demo.py)，可自动完成“参数体检 → 基线 `2P2Z` 暴露低相位裕度与异常事件 → 240 点 Virtual FRA + `3P3Z` 自主整定 → 开关级多工况复验与签核 HTML”：

| 工况 | 稳态 `Vout` 均值 / 纹波 `p2p` | 启动 `Vout` 峰值 / `IL_peak` | 穿越频率 `Fc` | 相位裕度 `PM` | 增益裕度 `GM` | `Ms / Mt` | 扫频耗时（14 核）与安全校核 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **开环** (`open-loop`) | `11.913 V` / `107.7 mV` | `12.01 V` / `9.669 A` | — | — | — | — | `shoot_through=0`, `overruns=0`, `ost=0` |
| **基线 `2P2Z` 闭环** | `11.994 V` / `102.8 mV` | `12.32 V` / `9.895 A` | `3431.11 Hz` | `38.51°` | `16.67 dB` | `1.736 / 1.529` | `REVIEW_PM`；**240 点**（`90.08 pts/dec`）`5.677 s`，`0` 告警 |
| **自动整定 `3P3Z` 闭环** | `11.994 V` / `102.7 mV` | `12.16 V` / `9.119 A` | **`5002.89 Hz`** | **`54.93°`** | **`7.31 dB`** | `1.802 / 1.280` | **`PASS`**；**240 点** `5.598 s`，`shoot_through=0`, `overruns=0`, `ost=0` |

![Buck VMC 开环、基线 2P2Z 与自动整定 3P3Z 时域对比波形（含 50 ns 死区放大）](DC/assets/buck_vmc_waveforms.png)

![Buck VMC 原生 Virtual FRA 240 点整定前后 Bode 对比图](DC/assets/buck_vmc_bode.png)

---

## 2. 核心能力矩阵（`v0.3.2`）

| 模块 | 关键能力 | 对应目录 / 入口 |
| :--- | :--- | :--- |
| **AI-First 契约与因果诊断 (`Physics Eye`)** | `sim_spec.v1` 规格校验（`locked_hardware` + 软硬断言）、`run_matrix.py` 并发工况矩阵、`diagnose_run.py` + `physics_eye.py` 输出 `< 4 KB` `diagnosis.v1`（物理事件链、双容差 `--verify-convergence`）与 `DspEventTrace` | [`user_config/sim_spec.schema.json`](user_config/sim_spec.schema.json)、[`tools/schemas/diagnosis.schema.json`](tools/schemas/diagnosis.schema.json)、[`tools/physics_eye.py`](tools/physics_eye.py)、[`tools/run_matrix.py`](tools/run_matrix.py)、[`peripherals/dsp_event_trace.h`](peripherals/dsp_event_trace.h) |
| **原生 MCP Server、防呆体检与护栏** | 8 个 stdio JSON-RPC 原语：`sim_validate`、`sim_run`、`sim_run_matrix`、`sim_fra`、`sim_inspect_window`、`sim_compare`、`sim_pack_review`、`sim_compare_bench`；`physical_preflight` + 自愈式防呆报错 + `BudgetGuard` / `Doom-Loop Guard` | [`mcp/sim_ys_mcp/`](mcp/sim_ys_mcp/README.md)、[`tools/ai_tuning_demo.py`](tools/ai_tuning_demo.py) |
| **去 IDE 化 AI 验收伴侣与增强 Scope** | 零配置轻量级人类签核端（自动识别网表/工程、拓扑预览 + 一键调起 Scope）；Scope 支持双光标（`Δt, 1/Δt, Δy`）、RMS/AVG/P2P/THD/FFT、实测 CSV 叠加及异常时间窗跳转 | [`tools/open_companion.py`](tools/open_companion.py)、[`tools/compare_bench.py`](tools/compare_bench.py)、`scope/`、[`tools/open_scope.py`](tools/open_scope.py) |
| **C2000 F28004x SIL 与故障注入** | 主机侧无修改回放 F28004x ePWM/ADC/CMPSS/XBAR DriverLib 与位域影子寄存器（与原生 DSP 零误差）；支持注入 ISR 抖动、ADC 卡死与 PWM 丢脉冲 | [`mcu_adapters/c2000_f28004x/`](mcu_adapters/c2000_f28004x/README.md)、[`examples/f28004x_buck_sil/`](examples/f28004x_buck_sil/)、[`peripherals/dsp_fault_inject.h`](peripherals/dsp_fault_inject.h) |
| **声明式多拓扑 MNA 与 SVG** | 无需手写 ODE：通过 `bin/mna_netlist_runner` 直接运行声明式 Buck / Boost / LLC / DAB 网表并生成可读拓扑 SVG（同时兼容 `--netlist` 与位置参数） | [`peripherals/dsp_circuit_bridge.h`](peripherals/dsp_circuit_bridge.h)、[`tools/render_mna_svg.py`](tools/render_mna_svg.py)、[`configs/`](configs/)、[`topologies/`](topologies/) |
| **Open-Core 数值求解内核** | `102` 个公开 `sim_ys_*`/`wfs_writer_*` ABI（`sim_ys_version_string() == "0.3.2"`）：刚性变步长 `TR-BDF2`、稀疏 LU `MNA-DAE`、**POP** 周期稳态、`.ckpt` 快照、能量/Zeno V&V 及 Windows UTF-8 `.wfs` 原子覆盖写入（`MoveFileExW`） | `lib/`、`include/sim_ys/`、`python/sim_ys/` |
| **芯片无关 DSP 外设层** | 兼容 TI C2000 / STM32G474 语义：`PWM` / `PFM` / `Phase-Shift`、`ZERO` 装载、`RED/FED` 死区、`16` 通道 ADC SOC/EOC、`DAC+斜坡`、`COMP+LEB`、`XBAR CBC/OST` 与 `DspWarmCheckpoint` | [`peripherals/`](peripherals/dsp_subsystem.h)、[`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) |
| **240 点 Virtual FRA 与精确 $H(z)$** | C99 `3x3` 正交解调探头、饱和缩幅、相位解缠绕、`Fc/PM/GM/Ms/Mt`、控制器反嵌与 `3P3Z` 等单文件 `float32_t` C99 生成；精确 `SimDiscreteTf` | [`tools/fra_sweep.py`](tools/fra_sweep.py)、`control/`、`power_control_tools/` |
| **台架 CSV 对标与升级版 Scope** | `compare_bench.py` 时/频域台架实测对比与偏差统计；Scope 支持双光标（`Δt, 1/Δt, Δy`）、RMS/AVG/P2P/THD/FFT、实测 CSV 叠加及异常时间窗跳转 | [`tools/compare_bench.py`](tools/compare_bench.py)、`scope/`、[`tools/open_scope.py`](tools/open_scope.py) |
| **连续 ABM / 逻辑与参考案例** | 运放/OTA/滞回比较器/ZCD/`TABLE/FREQ` 卷积、数字逻辑器件、Step-by-Step 模板、UCC28180 PFC 与 B2 插件 (`--ctrl-plugin`) | [`devices/`](devices/abm/abm_blocks.c)、[`DC/ANALOG_ABM.md`](DC/ANALOG_ABM.md)、[`user_config/projects/ucc28180_082511/`](user_config/projects/ucc28180_082511) |

---

## 3. Open-Core 架构、平台支持与授权说明

| 目标平台 | 当前支持状态 | 获取与运行方式 |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | **克隆即可直接运行** | 仓库已内置脱敏 `lib/libsim_ys_core.dylib`、`lib/libsim_ys_abm.a` 与 `bin/*`（含 `mna_netlist_runner`） |
| **Windows 11 x64 (`x86_64`)** | **克隆即可直接运行（同步提供 Release 包）** | 仓库已随仓内置 MSVC 编译的 `lib/sim_ys_core.dll`、`lib/sim_ys_core.lib`、`lib/sim_ys_abm.lib` 与 `bin/*.exe`（亦可在 [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases) 下载对应压缩包） |

> **授权边界（[LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md)）**：
> - 个人学习、高校科研及非商业技术评估可免费使用；
> - **任何商业使用或二次商业分发前，必须事先通知作者（见文末联系方式）并获得书面授权**；
> - 严禁对 `sim_ys_core` 动态库进行逆向工程、反编译或绕过 ABI 边界。

---

## 4. 环境安装与初始化（Setup）

完整图文说明与常见报错排查见 [**安装配置指南 (`DC/SETUP_GUIDE.md`)**](DC/SETUP_GUIDE.md)。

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

## 5. 快速上手：从 AI-First 闭环到桌面签核

### 5.1 路线 A：AI-First `sim_spec` 回归矩阵、`sim-ys-mcp` 与 Buck 自动调参（推荐起点）

```sh
# 1) 校验 demo_buck_48v12v 与 ucc28180_082511 的 sim_spec.v1 验收契约
.venv/bin/python tools/validate_sim_spec.py user_config/projects/demo_buck_48v12v/sim_spec.json
.venv/bin/python tools/validate_sim_spec.py user_config/projects/ucc28180_082511/sim_spec.json

# 2) 运行多工况并发回归矩阵，生成紧凑因果诊断 diagnosis.json（支持 --verify-convergence 双容差复验）
PYTHONPATH=.:scope .venv/bin/python tools/run_matrix.py   --spec user_config/projects/demo_buck_48v12v/sim_spec.json   --verify-convergence

# 3) 端到端体验 MCP 自主整定（从基线 2P2Z 到全工况 PASS 的 3P3Z 并生成离线签核 HTML）
PYTHONPATH=.:scope .venv/bin/python tools/ai_tuning_demo.py

# 4) 启动本地 stdio MCP Server 接入 Claude Code / Codex / Cursor / Antigravity（详见 mcp/sim_ys_mcp/README.md）
PYTHONPATH=. .venv/bin/python -m mcp.sim_ys_mcp.server
```

### 5.2 路线 B：声明式 MNA 多拓扑网表（Boost / LLC / DAB）与拓扑 SVG 回显

```sh
# 1) 零手写 C 方程直接运行 Boost / LLC / DAB 声明式网表（Windows 请替换为 .\bin\mna_netlist_runner.exe）
./bin/mna_netlist_runner --netlist configs/boost_mna_netlist.json --wfs-out boost_mna.wfs
./bin/mna_netlist_runner --netlist configs/llc_mna_netlist.json   --wfs-out llc_mna.wfs
./bin/mna_netlist_runner --netlist configs/dab_mna_netlist.json   --wfs-out dab_mna.wfs

# 2) 生成电路网表可视化 SVG（配合 Scope 查看节点波形）
.venv/bin/python tools/render_mna_svg.py --netlist configs/boost_mna_netlist.json --out boost_topology.svg
.venv/bin/python tools/open_scope.py boost_mna.wfs
```

### 5.3 路线 C：C2000 F28004x 主机侧 SIL 回放与故障注入

```sh
# 1) 参考 mcu_adapters/c2000_f28004x/README.md 与 examples/f28004x_buck_sil/，
#    在主机编译回放未改动的 F28004x DriverLib / 寄存器影子控制 ISR（对比原生 DSP 零误差）；
# 2) 使用 peripherals/dsp_fault_inject.h 在仿真中注入 ISR 延时抖动、ADC 卡死与 PWM 丢脉冲，
#    并用 tools/analyze_wfs.py 或 Scope 核对 DspEventTrace 事件捕获。
```

### 5.4 路线 D：零修改跑通预编译参考模型、`user_config/`、240 点 FRA 与台架 CSV 对标

```sh
# 1) 预编译 Buck VMC / UCC28180 PFC / MNA / ABM 演示与无头定量验收
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs
./bin/ucc28180_pfc ucc_demo.wfs 0.01 50
./bin/buck_mna_demo --netlist configs/buck_mna_netlist.json --wfs-out mna_demo.wfs
.venv/bin/python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 2) 使用 user_config/ 模板接入个人 C99 控制律 + 240 点 Virtual FRA 自动整定 3P3Z
.venv/bin/python user_config/projects/demo_buck_48v12v/04_run_sim.py --mode closed-loop --fra --open-scope

# 3) 时域/Bode 台架实测 CSV 对标与 Scope 交互式签核（双光标、FFT/THD、实测叠加）
.venv/bin/python tools/compare_bench.py --help
.venv/bin/python tools/open_scope.py demo_cl.wfs
```

### 5.5 路线 E：B2 外部控制插件 (`--ctrl-plugin`) 与全量 CMake 构建

```sh
# 仅编译控制插件共享库，直接挂载到预编译仿真器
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
├── mcp/sim_ys_mcp/           # 8 原语本地 stdio MCP Server、locked_hardware 防护与 BudgetGuard
├── user_config/              # sim_spec.schema.json、Step-by-Step 模板、demo_buck_48v12v & ucc28180_082511
├── mcu_adapters/             # C2000 F28004x DriverLib 与寄存器影子桥 SIL 适配器
├── include/sim_ys/           # Open-Core 公开 C ABI 头文件（102 符号稳定契约）
├── peripherals/              # 芯片无关 DSP 外设层（PWM/PFM/PS/ADC/DAC/COMP/XBAR/FRA/EventTrace/FaultInject/CircuitBridge）
├── devices/                  # C99 功率器件（MOSFET/二极管）、模拟比较器/ZCD/ABM 与数字逻辑原语
├── control/                  # C99 滤波器、补偿器（精确 H(z) SimDiscreteTf）、Clarke/Park/PLL
├── power_control_tools/      # 控制器综合、相位解缠绕、Fc/PM/GM/Ms/Mt、反嵌与自动整定引擎
├── topologies/               # Buck VMC / Buck PCMC / LLC 半桥及 Boost/LLC/DAB MNA 规格入口
├── scope/                    # PySide6 + PyQtGraph 示波器（波形/Bode/双光标/FFT/THD/CSV 叠加/异常窗跳转）
├── python/sim_ys/            # Python ctypes 封装与轻量 API
├── tools/                    # run_matrix / diagnose_run / validate_sim_spec / fra_sweep / compare_bench / render_mna_svg / ai_tuning_demo / open_scope
├── examples/ & configs/      # F28004x Buck SIL、mna_netlist_runner、B2 插件、Boost/LLC/DAB MNA 网表与 ABM 示例
├── DC/                       # 安装指南、ABM/逻辑手册、UCC28180 手册、AI 工作流手册与实测附图
├── lib/ & bin/               # 脱敏 sim_ys_core 双平台库（macOS arm64 + Win11 x64）与预编译运行器
├── setup_env.sh / .ps1       # macOS 与 Windows 一键 Python 环境初始化脚本
└── CMakeLists.txt            # 开源外壳统一构建脚本
```

---

## 7. 文档索引

- [TI 公开设计参考仿真与运行命令](DC/TI_REFERENCE_DEMOS.md)
- [MCP 客户端配置与 8 工具参考 (`mcp/sim_ys_mcp/README.md`)](mcp/sim_ys_mcp/README.md)
- [C2000 F28004x SIL 适配器手册 (`mcu_adapters/c2000_f28004x/README.md`)](mcu_adapters/c2000_f28004x/README.md)
- [`sim_spec.v1` JSON Schema](user_config/sim_spec.schema.json) · [`diagnosis.v1` JSON Schema](tools/schemas/diagnosis.schema.json)
- [安装配置与排障指南 (`DC/SETUP_GUIDE.md`)](DC/SETUP_GUIDE.md) · [Step 1–4 参数字典与 SDK 手册 (`DC/USER_CONFIG_MANUAL.md`)](DC/USER_CONFIG_MANUAL.md)
- [模拟电路分步建模指南 (`DC/ANALOG_AGENT_STEP_BY_STEP.md`)](DC/ANALOG_AGENT_STEP_BY_STEP.md) · [ABM (`DC/ANALOG_ABM.md`)](DC/ANALOG_ABM.md) · [数字逻辑 (`DC/LOGIC_DEVICES.md`)](DC/LOGIC_DEVICES.md) · [模拟器件接口 (`DC/ANALOG_DEVICE_INTERFACES.md`)](DC/ANALOG_DEVICE_INTERFACES.md) · [ABM 信号块 (`DC/ABM_SIGNAL_INTERFACES.md`)](DC/ABM_SIGNAL_INTERFACES.md)
- [SIMPLIS 网表到可修改 C 模型：UCC28180 PFC (`DC/SIMPLIS_TO_C_UCC28180.md`)](DC/SIMPLIS_TO_C_UCC28180.md)
- [AI Agent 外设建模、C2000/STM32 映射与排障手册 (`DC/AGENT_WORKFLOW_GUIDE.md`)](DC/AGENT_WORKFLOW_GUIDE.md) · [Agent 操作规范 (`AGENTS.md`)](AGENTS.md)
- [`user_config/` 使用说明](user_config/README.md) · [`01_sim_config.schema.json`](user_config/01_sim_config.schema.json) · [AI 接入提示词模板](user_config/AGENT_PROMPT_TEMPLATE.md)
- [开源外壳协议 (`LICENSE`)](LICENSE) · [闭源计算内核许可协议 (`CORE_BINARY_LICENSE.md`)](CORE_BINARY_LICENSE.md)

---

## 8. 验证范围与工程边界

- [x] `v0.3.2` 热修复更新：修复 Windows 11 + Python 3.12 下 Scope GUI 打开 `.wfs` 时因 `os.stat` 与 `os.fstat` 文件身份字段差异误报 `无法读取归档数组 arrays/time-0.npy: 结果文件已更新，请重新打开` 的问题（`scope/waveform_scope/archive.py`），并强化 Gate 4D/4F 实测 `load_capture` 数组加载验证。
- [x] `v0.3.1` 维护更新：修复 Windows MSVC `.wfs` 二次覆盖失败（内核改用 UTF-8 转宽字符 + `MoveFileExW` 原子替换）、对齐 `sim_ys_version_string() == "0.3.1"`、补齐 `buck_pcmc_demo --help`、修复 `render_mna_svg.py` CLI 与 SVG 文本渲染，并引入 `Physics Eye`、MCP `physical_preflight`/`Doom-Loop Guard` 与去 IDE `open_companion.py`。

- **当前已验证项**：
  - Open-Core 四项安全与一致性门禁在 macOS arm64 与 Windows 11 x64（MSVC）双平台 CI 通过（`102` 导出符号白名单、二进制零敏感路径、源码零泄漏、隔离黑盒消费者含 `sim_spec`/`MCP`/`mna_netlist_runner` 全通）；
  - 开发基线全量 `113` 项 C99 与 Python 测试基准通过（含 `TR-BDF2`/能量+Zeno V&V、`POP` 周期稳态与稀疏 LU、Boost/LLC/DAB MNA 网表、F28004x SIL 适配器、故障注入、240 点 Virtual FRA、MCP 自主整定、台架对比与 Scope）；
- **未宣称项（明确边界）**：
  - 仿真模型假设声明的集总参数（或显式给定的 `Coss`/`Ron`/ESR），**软件与模型测试通过不替代真实功率板的高压隔离、驱动寄生振荡、热设计、EMI/EMC 或示波器实测签核**；
  - `user_config/template_step_by_step/` 默认模板对应同步 Buck；其他拓扑可通过 [声明式 MNA 网表](configs/boost_mna_netlist.json) 或在 `03_user_plant.c` 中显式编写状态方程并独立验证。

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

> 反馈 Bug 或建议时，请尽量附上操作系统、Python 版本、使用的拓扑/配置文件（`01_sim_config.json` 或 `sim_spec.json`）、预期结果、实际报错输出及示波器截图。涉及**商业授权与定制合作**请通过 Email 或微信直接联系作者。

---

## 10. 许可协议

- 开源外壳代码遵循 [`LICENSE`](LICENSE)；
- 预编译计算内核 `sim_ys_core` 遵循 [`CORE_BINARY_LICENSE.md`](CORE_BINARY_LICENSE.md)。
