<div align="center">

# PWR_SIM_YS

**AI-First 开关电源毫秒级 C99 仿真引擎 · 硬件高保真 DSP 闭环 · 专业波形示波器 · 3D 磁件联合仿真**

[![Release](https://img.shields.io/badge/Release-v0.4.0-00b894?style=flat-square)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
[![Gitee](https://img.shields.io/badge/Gitee-国内镜像同步-c71d23?style=flat-square)](https://gitee.com/maileyang/PWR_SIM_YS)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](#30-秒极速上手)
[![Platform](https://img.shields.io/badge/Platform-macOS%20arm64%20%7C%20Windows%2011%20x64-1e293b?style=flat-square)](#平台支持与授权)
[![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-f59e0b?style=flat-square)](LICENSE)

**简体中文** · [English](README_EN.md) · [安装指南](DC/SETUP_GUIDE.md) · [TI 参考案例 (15 Demos)](DC/TI_REFERENCE_DEMOS.md) · [AI Agent 规范](AGENTS.md)

</div>

---

## 为什么是 PWR_SIM_YS？

传统 GUI 仿真器（PLECS / SIMPLIS / Simulink / LTspice）为鼠标拖拽而生；**PWR_SIM_YS** 专为 **“数字电源工程师 + AI Agent 联合迭代”** 而生：

- **纯 C99 毫秒级刚性内核**：变步长 `TR-BDF2` + 稀疏 LU `MNA-DAE` + 超致密时间事件引擎 + `POP` 周期稳态加速 + `.ckpt` 温重启；直接运行你的真实 C99 控制律。
- **芯片级 DSP 闭环时序**：精确还原 `PWM/PFM/移相 → ADC S+H/EOC → ISR 延时 (5 µs) → Shadow ZERO 装载 → RED/FED 死区 → DAC+斜坡/COMP+LEB/XBAR CBC·OST`，内置受限 C2000 F28004x/F280039C 主机侧 SIL 适配层。
- **新一代专业桌面示波器（`v0.4.0` 全新升级）**：
  - **4 GiB 内存优先 + 自动溢盘（类 Simulink 机制）**，临时会话关闭自动清内存与磁盘缓存，`Ctrl+S` 按需永久归档 `.wfs`；
  - **声明式 `scope_config.json` 协议** + `sim-ys-scope` CLI，外部仿真只改 JSON 即可定制页面、窗格、Y 轴锁定与数学通道，无需触碰示波器源码；
  - **高对比度亮橙色 Zoom 精细进度条**（支持 `Shift` 10 倍超精细微调、`F9` 隐藏）、**默认隐藏目录栏**（`F8`/`Ctrl+L` 呼出）、**极简看图模式（`F11`）**、**双击窗格全屏（`Z`）**、**单窗格 Y 轴锁定**、**水平游标 `Y1/Y2`（`H`）**、**悬浮测量角标 HUD（`F7`）**、**AST 安全数学运算通道（`Ctrl+M`：`vds * ids` / `moving_avg` / `rms_window`）**、**sin(x)/x 保真重建**与**中英双语菜单**。
- **一体化 3D 磁件联合仿真**：OpenMagnetics/MAS 七大家族实尺寸磁芯、`128³` 零混叠 `2n-FFT` 分布气隙求解、3D-iGSE 铁损与利兹/铜箔 AC 铜损，Scope 内双 3D A/B 冻结对比。
- **AI-First 闭环契约与零 API Key MCP 服务**：`sim_spec.v1` 硬件红线契约 + `< 4 KB` `diagnosis.v1` 因果诊断 + 引导式参数化拓扑编译（SVG + 参数确认卡）+ 只读 C 头文件参数导入/漂移核查 + 未改写 C 控制代码 `sil_abi` 自动封装 + 12 原语本地 `sim-ys-mcp` 服务（带 `BudgetGuard` 越界回滚与 Glass-Box 溯源报告）。

---

## 30 秒极速上手

```sh
# 1. 克隆仓库（国内推荐 Gitee 镜像，速度更快）
git clone https://gitee.com/maileyang/PWR_SIM_YS.git
# 或 GitHub：git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# 2. 一键安装 Python 环境（缺 Python 3.12 自动安装，创建 .venv，国内加 --cn / -CN 走清华源）
./setup_env.sh --cn          # macOS / Linux
# .\setup_env.ps1 -CN        # Windows 11 x64 (PowerShell)

# 3. 跑通第一个开关级闭环并打开示波器
.venv/bin/sim-ys preflight
.venv/bin/sim-ys demo run tidm_02022_multiphase_buck --scenario load_step
.venv/bin/sim-ys scope --companion
```

> **AI Agent 用户**：把本仓库交给 Claude Code / Codex / Cursor / Antigravity 后，Agent 会按 [AGENTS.md](AGENTS.md) 第 0 节自动执行 `./setup_env.sh` 与 `sim-ys preflight`，无需人工配环境。

---

## 3 分钟接入你的 AI 助手（零 API Key · 100% 纯本地 · 任意模型）

- **零 API Key · 零代码上传**：`PWR_SIM_YS` 永远不索要大模型 API Key，也不联网上传任何网表或固件源码。你用自己信任的 AI 客户端（Claude Code / Cursor / Codex / Antigravity）在本地通过 `sim-ys mcp` 驱动引擎，真实工程代码全部在你本机执行。
- **免装 C 编译器上手**：公开预编译版运行 MNA 模板或 15 个 TI 参考 Demo **不需要 C 编译器**（仅自定义 C 插件/SIL 编译时才需要 CMake + C99）。

```sh
# 1. 本地离线体检（验证 Python、依赖、内核 ABI 与 MCP stdio 握手）
.venv/bin/sim-ys mcp doctor

# 2. 生成 Claude Code / Cursor / Codex / Antigravity 的本机配置（Windows 用 .venv\Scripts\sim-ys.exe）
.venv/bin/sim-ys mcp config --client all

# 3. 安全预览（默认 dry-run）并合并写入客户端配置（示例：Cursor）
.venv/bin/sim-ys mcp install --client cursor
.venv/bin/sim-ys mcp install --client cursor --apply
```

配好后在 AI 助手中打开本目录并粘贴：

```text
请通过本地 sim-ys MCP 工具执行以下纯本地闭环验证（不要编造任何数值）：
1. 调用 sim_validate 检查 user_config/projects/demo_buck_48v12v；
2. 调用 sim_run 运行 nominal_load_step 工况；
3. 调用 sim_inspect_window 核查稳态区间（如 0.007~0.00705 s）的 vout_v、直通与死区时间；
4. 调用 sim_pack_review 生成离线 HTML 验收报告，并明确列出本次实际调用的文件路径、关键指标与求解器健康状态。
```

更多说明见 [`mcp/sim_ys_mcp/README.md`](mcp/sim_ys_mcp/README.md)。

---

## `v0.4.0` 核心亮点

| 维度 | `v0.4.0` 能力升级 | 入口 / 快捷键 |
| :--- | :--- | :--- |
| **WFS 内存优先引擎** | 默认 **4 GiB RAM 缓冲**（可通过 `SIM_YS_MEM_BUDGET_MB` 调整），超额自动流式溢盘至匿名临时文件；示波器临时会话关闭即清缓存与内存，`Ctrl+S` 按需保存 | `wfs_writer` / `--ephemeral` |
| **声明式示波器配置** | 通过 `--config <file.json>` 或同目录 `<stem>.scope.json` 自动定制页面、窗格、Y 轴锁定、数学通道、缩放窗与显示开关，隔离示波器内部源码 | `sim-ys-scope` / [scope_config.py](scope/waveform_scope/scope_config.py) |
| **示波器 Pro 级交互** | 亮橙色高亮 Zoom 进度条（`Shift` 10× 精调、`F9` 隐藏）、隐藏目录栏（`F8`/`Ctrl+L`）、极简模式（`F11`）、窗格放大（`Z`/双击）、单窗格 Y 锁、水平游标 `Y1/Y2`（`H`）、悬浮 HUD（`F7`）、数学通道（`Ctrl+M`）、中英双语菜单与快捷键卡（`?`/`F1`） | `sim-ys scope` |
| **一键跨平台环境安装** | `setup_env.sh` / `setup_env.ps1` 自动检测并安装 Python 3.12、支持 `--cn` / `-CN` 清华镜像、自动补齐 `setuptools/wheel` 与全栈自检 | [setup_env.sh](setup_env.sh) / [setup_env.ps1](setup_env.ps1) |

---

## 端到端闭环架构

```mermaid
flowchart LR
    A["sim_spec.v1 契约<br/>工况矩阵 + 硬件红线"] --> B["C99 控制律 / C2000 SIL<br/>peripherals/ DSP 外设层"]
    B --> C["libsim_ys_core (C99)<br/>TR-BDF2 · MNA-DAE · POP"]
    C --> D["4 GiB RAM-First .wfs<br/>+ &lt;4 KB diagnosis.v1"]
    D --> E["240 点 Virtual FRA<br/>自动 3P3Z 整定 &amp; 复验"]
    D --> F["Scope Pro 示波器<br/>Math · HUD · Y1/Y2 · 3D 磁件"]
    E --> F
```

---

## 实测效果一览

### 1. 48 V → 12 V 同步 Buck 闭环 + 240 点 Virtual FRA 自动整定

| 工况 | 稳态 `Vout` / 纹波 `p2p` | 穿越频率 `Fc` | 相位裕度 `PM` | 增益裕度 `GM` | 240 点扫频耗时 & 安全核验 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **基线 `2P2Z`** | `11.994 V` / `102.8 mV` | `3.43 kHz` | `38.51°` | `16.67 dB` | `5.68 s` · `REVIEW_PM` |
| **自动整定 `3P3Z`** | `11.994 V` / `102.7 mV` | **`5.00 kHz`** | **`54.93°`** | **`7.31 dB`** | **`5.60 s` · `PASS`**（零直通 / 零 ISR 过载） |

![Buck VMC 开环、基线 2P2Z 与自动整定 3P3Z 时域对比波形](DC/assets/buck_vmc_waveforms.png)

![Buck VMC 原生 240 点 Virtual FRA 整定前后 Bode 对比](DC/assets/buck_vmc_bode.png)

---

### 2. 15 个开箱可运行的参考电源仿真（28 个预设工况）

覆盖 **Buck VMC/PCMC、四相耦合 Buck、移相全桥、LLC、CLLLC、DAB (SPS/EPS)、串联谐振 DAB、两级 OBC、Vienna、T 型三电平、ANPC、单相 LCL 并网、光伏 MPPT、双向电池化成**。[完整案例目录](DC/TI_REFERENCE_DEMOS.md)

```sh
sim-ys demo list
sim-ys demo run tidm_02022_multiphase_buck --scenario load_step
sim-ys demo verify
```

![四相耦合 Buck 负载阶跃与交错电感电流](DC/assets/ti_four_phase_buck_load_step.png)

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

> **说明**：案例参考 TI 公开拓扑与规格，基于 SIM_YS 开源 C99 控制库（[`control/`](control/)）与 DSP 外设层（[`peripherals/`](peripherals/)）独立实现，并非直接编译 TI DigitalPower SDK 源码。

---

### 3. 一体化 3D 磁件联合仿真（Buck / PFC / 800 W LLC）

| 案例 | 磁芯 / 网格 / 绕法 | 3D 电感与耦合 | 损耗表现 |
| :--- | :--- | :--- | :--- |
| **Buck 电感** (`100 kHz`) | `PQ 35/35` · `128³` · 2×2.49 mm 气隙 | `L_target 180 µH` → **`177.59 µH`** | `P_core 0.115 W` · `P_cu 2.22 W` |
| **PFC 电感** (`50 Hz + 56 kHz`) | `E 65/32/27` · `80³` · 2×2.05 mm 气隙 | `L_target 330 µH` → **`340.39 µH`** | `P_core 0.055 W` · `P_cu 9.64 W` |
| **800 W LLC 同心 `P-S`** | `PQ 40/40` · `80³` · `16:1` | `Lm 107.2 µH` · `L_lk 3.884 µH` · `k 0.9815` | `H_max 4.60 kA/m` · 总损 `4.39 W` |
| **800 W LLC 交错 `P-S-P`** | `PQ 40/40` · `80³` · 原边利兹 + 次级 4×铜箔 | `Lm 108.2 µH` · **`L_lk 1.092 µH (-71.9%)`** · **`k 0.9949`** | **`H_max 2.32 kA/m (-49.6%)`** · 总损 **`4.08 W`** |

![800W LLC 变压器 PQ 40/40 同心 vs 交错 3D 磁场与损耗对比](DC/assets/llc_transformer_3d_proof.png)

---

## 平台支持与授权

| 平台 | 支持状态 | 获取方式 |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | 克隆即用 | 内置脱敏 `lib/libsim_ys_core.dylib`、`lib/libsim_ys_abm.a` 与 `bin/*`；亦可下载 Releases 离线包 |
| **Windows 11 x64 (`x86_64`)** | 支持 | 克隆后运行 `.\setup_env.ps1 -CN`，并从 [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases) 解压 `PWR_SIM_YS_windows_x64.zip` 覆盖 `lib/` 与 `bin/` |

- **开源外壳**：`peripherals/`、`devices/`、`control/`、`power_control_tools/`、`scope/`、`tools/`、`mcp/`、`mcu_adapters/`、`topologies/` 全部开源。
- **免费使用（[LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md)）**：个人学习、高校科研、开源教学，以及企业内部技术评估、PoC 与基准测试免费使用；商业产品交付、生产工具链或二次分发须事先获得书面授权；严禁对 `sim_ys_core` 二进制执行逆向工程。
- **工程边界**：软件仿真与虚拟扫频结果仅作为软件与集总模型证据，不替代真实功率板高压隔离、温升、EMI 与台架示波器实测签核。
- **作者与联系**：**杨帅（Yang Shuai）** · 开源设计工具箱 [power-design-toolkit](https://github.com/yangshuai2022-star/power-design-toolkit) · Email `maileyang@qq.com` · 微信 `maileyang`
