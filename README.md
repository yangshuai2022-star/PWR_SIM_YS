# PWR_SIM_YS · System SIL R21

**[下载 R21 线下分发包（ZIP，5.6 MiB）](https://github.com/yangshuai2022-star/PWR_SIM_YS/raw/main/releases/PWR_SIM_YS_R21_2158ae2_Offline.zip)**　[English](README_EN.md)

SHA-256　`23e81f130c2ca06f5976486c1b0d02aa4ac5bdfa76789030fcc91b6b4420e7e7`

**先完整解压，再双击 [DC/00_START_HERE.html](DC/00_START_HERE.html)。** 浏览器可离线阅读。安装方法、复制命令、预期结果和常见问题都在这里。

本包基于公开版本 `733a47c`，集成 `2158ae2` 的通用 System SIL、MCP 与 Scope Companion 更新。预编译内核为 v0.3.2。Windows x64 程序沿用 `4dccadd`。Mac 端已实跑，Windows 端仅静态核对。未随包附带 Python、依赖安装包或编译器。请保留完整目录并使用可编辑安装。

本包默认从 lib/ 加载核心，适配含空格的局部复核输出目录，并将 UCC28180 示例的统计数组改为等价的整体零初始化，以兼容 GCC 16 的严格编译检查。

| 想做的事 | 入口 |
| --- | --- |
| 不安装 Python，先运行 Buck 电压或峰值电流控制 | [预编译示例](DC/00_START_HERE.html#first) |
| 安装 Python 工具并查看开关波形 | [安装说明](DC/00_START_HERE.html#scope) |
| 验证启动、故障锁存、复归、工况探索和局部开关模型 | [一键系统演示](DC/00_START_HERE.html#sil) |
| 将已有 C 固件接入 Buck 或 PFC＋DAB 模型 | [接入步骤](DC/SYSTEM_SIL_AGENT_STEP_BY_STEP.md) · [Agent 提示词](DC/SYSTEM_SIL_AGENT_PROMPT.md) |
| 登记 MCP 工作区或自行设计搜索工况 | [接口说明](DC/SYSTEM_SIL_R19.md) · [R20 与 R21](DC/SYSTEM_SIL_R20_R21.md) |

完成依赖安装并将 `CC` 设为 GNU GCC 后，在虚拟环境中运行 `python tools/run_r21_demo.py`。打开终端最后打印的 `index.html`。负向用例故意移除了示例中的软件锁存，预期被检查检出。示例与本机模型的结果不能代替板级验证。

本版提供 8 个基础工具和 7 个系统工具。下面保留公开基础版的示例、图表与接口参考。原版实验数值仅供对照。包内没有单独的 Workbench 启动器，波形查看请使用 Scope。授权以 [LICENSE](LICENSE) 和 [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md) 为准。

## 本轮新增可运行的参考仿真

公开仓包含 **15 个 Demo、28 个预设工况**。模型和控制源码随仓库提供，开关案例通过公开 C ABI 链接现有的 `sim_ys_core`，在本机重新编译仿真运行器。每次运行生成新的 WFS 和 `report.json`，可在 Scope 查看波形，也可直接读取量化指标与验收项。[案例目录与运行要求](DC/TI_REFERENCE_DEMOS.md)

| 方向 | 公开案例 | 可核对的行为 |
| --- | --- | --- |
| DC/DC 控制 | Buck VMC / PCMC、四相耦合 Buck、移相全桥 | ADC 量化、比较器关断、死区、交错 PWM 和均流 |
| 隔离与双向 | LLC、DAB SPS / EPS、串联谐振 DAB、CLLLC、两级 OBC | PFM、移相、谐振电流、功率方向和母线阶跃 |
| PFC 和并网 | Vienna、T 型三电平、ANPC、单相 LCL 并网 | 中点恢复、电网电流、SOGI 锁相和 PR 跟踪 |
| 光伏与储能 | 增量电导 MPPT、双向电池化成 | 光照阶跃、恒流转恒压和反向功率 |

**SIM_YS 自研控制。** 开源外壳提供 C99 的 PI/PIF、PR、离散补偿器、数字滤波和锁相环。仿真用 DSP 外设模型把 `PWM/PFM/移相 → ADC → 控制更新 → PWM 装载 → 功率级` 连起来。案例说明给出控制周期和仿真参数，方便从控制函数跟到 WFS 信号。[C99 控制库](control/) · [DSP 外设](peripherals/) · [整定与 FRA](power_control_tools/)

**TI 公开技术资源。** 案例清单列出官方设计链接。模型参考公开拓扑、控制框图与规格，采用 SIM_YS 接口独立实现，**并非直接编译 TI DigitalPower SDK 源码**。各案例说明标出取自资料的参数和本例选取的仿真假设。[TI DigitalPower SDK](https://www.ti.com/tool/C2000WARE-DIGITALPOWER-SDK) · [TI C2000 Digital Control Library](https://www.ti.com/tool/C2000-DIGITAL-CONTROL-LIBRARY)

```sh
sim-ys demo list
sim-ys demo run tidm_02022_multiphase_buck --scenario load_step
sim-ys demo verify
```

下图为四相 Buck 本次跑出的负载阶跃和稳态电感电流。约 1.0 kW 到 1.67 kW 的负载变化后，末段输出均值为 12.024 V，各相平均电流最大相差 0.56 A。[四相 Buck 参数与验收](DC/ti_digitalpower_sdk/tidm_02022_multiphase_buck_demo.md)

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

---

## 三维磁件联合仿真（Buck / PFC / 双绕组 LLC）

跑完电路 `.wfs` 波形后，无需切换软件，直接在 `PWR_SIM_YS` 命令行或 `sim-ys scope` 示波器（`MagneticDock`）中完成实尺寸 3D 磁场、漏感矩阵、分区铁损与交流铜损评估：

- **OpenMagnetics/MAS 实尺寸标准库**：覆盖 `PQ`、`EE`、`ETD`、`RM`、`EC`、`ER`、`P` 及磁环七大家族实尺寸磁芯（并支持外部 `.step` 导入）、商业材料与利兹线/铜箔库；
- **无矩阵 3D 求解与损耗引擎**：采用零混叠 `2n-FFT` + 有限体积迭代（最高 `128³` 网格、1–4 段亚体素分布气隙），支持分区 **3D-iGSE 铁损**（含 PFC 50 Hz 36 相位整工频积分）、**利兹线邻近铜损**、**铜箔 Dowell 损耗**与**双绕组耦合场**；
- **Scope 波形-磁场联动与双 3D A/B 对比**：`A/B` 游标同步驱动 3D 磁密（`|B|` / `B_z` / `Pv` / `ΔB` / `|H|` / `|J|`）、体素点探针、冻结基线双 3D 对比及交互式 HTML 报告导出。

| 验证案例 | 磁芯 / 网格 / 绕法 | 3D 电感与耦合矩阵 | 3D 铁损 / 交流铜损 / 关键表现 |
| --- | --- | --- | --- |
| **Buck 电感** (`400V→200V, 100kHz`) | `PQ 35/35` · `128³` · 54 匝 · 2×2.49 mm 气隙 | `L_target = 180.0 µH` → **`L_3D = 177.59 µH`** | `P_core = 0.115 W` (3D-iGSE) · `P_cu = 2.22 W`（利兹线 + 3D 气隙邻近） |
| **PFC 升压电感** (`50 Hz + 56.1 kHz`) | `E 65/32/27` · `80³` · 40 匝 · 2×2.05 mm 气隙 | `L_target = 330.0 µH` → **`L_3D = 340.39 µH`** | 50 Hz 整工频 `P_core = 0.055 W` · `P_cu = 9.64 W` · `B_pk_est = 409 mT` (`99.7% B_sat` 预警) |
| **800W LLC 同心 `P-S`** (`385V→12V, 139.4kHz`) | `PQ 40/40` · `80³` · `16:1` · 1×0.60 mm 气隙 | `Lm = 107.19 µH` · `L_lk = 3.884 µH` · `k = 0.9815` (`recip = 0.0`) | 槽漏磁峰值 `H_max = 4.60 kA/m` · `P_core = 2.12 W` · `P_cu = 2.27 W` (`Pri 1.02 + Sec 1.26`) · 总损 `4.39 W` |
| **800W LLC 交错 `P-S-P`** (`3C95 @ 100°C`) | `PQ 40/40` · `80³` · `16:1` · 原边利兹 + 次级 4×铜箔 | `Lm = 108.16 µH` · **`L_lk = 1.092 µH` (`-71.9%`)** · **`k = 0.9949`** (`recip = 0.0`) | 槽漏磁峰值 **`2.32 kA/m` (`-49.6%`)** · `P_core = 2.27 W` · **`P_cu = 1.81 W` (`-20.3%`, `Pri 0.83 + Sec 0.98`)** · 总损 **`4.08 W`** |

![800W LLC 变压器 PQ 40/40 同心 vs 交错 3D 磁场与损耗对比](DC/assets/llc_transformer_3d_proof.png)

先单独复现 Buck，避免把 PFC / LLC 的额外输入和依赖带入首跑：

```sh
# Linux/macOS；Windows 使用对应的 Python 路径
.venv/bin/python -m pip install numpy scipy plotly
.venv/bin/python tools/run_magnetic_demo_cases.py --case buck --grid-n 80 \
  --buck-wfs /path/to/buck_pcmc_demo.wfs --buck-wfs-sha256 "$WFS_SHA256"
```

WFS 必须另行准备。用项目的原生 `buck_pcmc_demo --wfs-out <path>` 生成波形，记录运行平台、代码版本、参数和文件 SHA-256，再传给上述命令。Linux 可用 `sha256sum`，macOS 可用 `shasum -a 256`，Windows 可用 `Get-FileHash -Algorithm SHA256`。重放不需要安装电气求解核心。命令只生成 Buck 的场文件、绑定与 HTML，位于 `build/buck_magnetic_case/`；输入、网格或设计参数改变时不沿用旧结果。

省略 WFS 两个参数时，优先复用 `build/buck_pcmc_demo.wfs`，否则尝试本平台的原生可执行文件。公版源码包没有 Linux 的 `lib/libsim_ys_core.so`；若没有兼容核心，使用上面的 WFS 重放，不要把 macOS 的二进制复制到 Linux。完整 Buck / PFC / LLC 演示仍需各自的可执行文件或 WFS、LLC 网表及 Matplotlib。

如已安装 Scope，可打开同一份 WFS，在「波形测量 → 新建磁场分析」进入交互查看。HTML 的生成与原生 Scope 验收是两件事。

> **工程适用边界**：当前采用**线性各向同性磁导率静磁参考场**，高效服务于方案优选与损耗趋势定量对比；最终饱和裕度、实际漏感与温升仍须以真实绕制样机、LCR 电桥实测与台架温升实验作为签核依据。

---

### 四条核心工程准则

1. **AI-First 文本契约、因果诊断与防篡改护栏**：用 [`sim_spec.schema.json`](user_config/sim_spec.schema.json)（`sim_spec.v1`）声明多工况、硬件锁定参数（`locked_hardware`）和硬/软验收红线；每次仿真同时输出 `.wfs` 波形与紧凑的 `diagnosis.v1`（`< 4 KB`，直接定位过流/跳闸/饱和事件链、断言裕度和求解器信任度，支持 `sim-ys diagnose --explain-failure` 定位不收敛节点）；[`sim-ys-mcp`](mcp/sim_ys_mcp/README.md) 通过 8 个基础工具与 `BudgetGuard` 强制拦截非法改参并在预算耗尽时自动回滚。
2. **硬件高保真 DSP 闭环与受限 C2000 主机侧 SIL**：每个开关周期按真实芯片时序推进——`PWM/PFM/PS SOC -> ADC S+H/延时 -> ADCINT ISR (默认 5 µs) -> ZERO 装载 -> 互补 RED/FED 死区 -> PWL/MNA 功率级` 与 `DAC + 斜坡 -> COMP(LEB + 35 ns) -> XBAR CBC/OST`；[`mcu_adapters/`](DC/MCU_PERIPHERAL_SIL.md) 提供 C2000 F28004x 与 F280039C 已声明外设子集的主机适配层（先运行 `sim-ys preflight --device f280049c` 核查覆盖度，不支持直接编译任意未适配厂商 SDK/HAL 寄存器头文件）。
3. **精确离散 $H(z)$ 语义与 Open-Core 架构隔离**：脱敏内核库 `libsim_ys_core` 导出稳定 `sim_ys_*` / `wfs_writer_*` 句柄 ABI，提供 `TR-BDF2`、稀疏 LU `MNA-DAE`、`POP` 周期稳态、`.ckpt` 快照及能量/Zeno V&V 审计（可一键复现 `sim-ys vv`，见 [V&V 基线](DC/VV_BENCHMARK.md)）；外设、ABM/逻辑、控制库、MCU 适配、MCP 与 Scope 全部开源。
4. **软件指标与硬件签核严格分层**：编译通过、零直通、零 ISR 过载、双容差收敛（`--verify-convergence`）、Bode 相位/增益裕度及 MCP PASS 报告仅构成**软件与集总模型证据**，绝不替代真实功率板高压隔离、温升、寄生振荡与示波器实测签核。

---

## 1. AI-First 端到端闭环架构与实测效果

```mermaid
flowchart TD
    A["sim_spec.v1 契约<br/>(工况矩阵 + locked_hardware + 验收断言)"] --> B["sim-ys-mcp (15 个工具 + BudgetGuard)<br/>sim-ys run / tools/run_matrix.py"]
    C["用户 C99 控制律 / C2000 受限 SIL<br/>02_user_controller.h / --ctrl-plugin"] --> D["DSP 外设层 (peripherals/)<br/>EventTrace + FaultInject + Virtual FRA Probe"]
    E["声明式 MNA 网表 / 03_user_plant.c<br/>template_mna / Boost / LLC / DAB + ABM"] --> F["Open-Core 内核 libsim_ys_core<br/>TR-BDF2 / POP / Sparse LU / .ckpt / 能量+Zeno V&V"]
    B --> D
    D --> F
    F --> G["diagnosis.v1 (&lt;4 KB 因果诊断)<br/>+ 单文件 .wfs + 240 点 Virtual FRA"]
    G --> H{"AI 自动整定与双容差复验<br/>(--auto-design 3P3Z & --verify-convergence)"}
    H -->|失败| B
    H -->|PASS| I["compare_bench.py 台架对标 + 离线签核 HTML<br/>Scope (sim-ys scope)"]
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
| **原生 MCP Server、防呆体检与护栏** | 8 个基础 stdio JSON-RPC 原语：`sim_validate`、`sim_run`、`sim_run_matrix`、`sim_fra`、`sim_inspect_window`、`sim_compare`、`sim_pack_review`、`sim_compare_bench`；`physical_preflight` + 自愈式防呆报错 + `BudgetGuard` / `Doom-Loop Guard` | [`mcp/sim_ys_mcp/`](mcp/sim_ys_mcp/README.md)、[`tools/ai_tuning_demo.py`](tools/ai_tuning_demo.py) |
| **3D 磁件仿真与 Scope 双视图 A/B** | OpenMagnetics/MAS 七大家族磁芯 + STEP；`128³` 零混叠 `2n-FFT` + 分布气隙；3D-iGSE 分区铁损、PFC 50 Hz 36 相位积分、利兹线/铜箔 Dowell AC 铜损、双绕组耦合矩阵与 Scope `MagneticDock` 冻结 A/B 对比 | [`tools/magnetic_grid.py`](tools/magnetic_grid.py)、[`tools/magnetic_design.py`](tools/magnetic_design.py)、[`tools/magnetic_loss.py`](tools/magnetic_loss.py)、[`tools/run_magnetic_demo_cases.py`](tools/run_magnetic_demo_cases.py)、[`scope/waveform_scope/magnetic_view.py`](scope/waveform_scope/magnetic_view.py) |
| **C2000 受限主机侧 SIL 与故障注入** | `mcu_adapters/` 提供 F28004x 与 F280039C 已声明外设子集的主机适配层（先用 `sim-ys preflight --device f280049c` 核查范围）；支持注入 ISR 抖动、ADC 卡死与 PWM 丢脉冲 | [`DC/MCU_PERIPHERAL_SIL.md`](DC/MCU_PERIPHERAL_SIL.md)、[`mcu_adapters/c2000_f28004x/`](mcu_adapters/c2000_f28004x/README.md)、[`peripherals/dsp_fault_inject.h`](peripherals/dsp_fault_inject.h) |
| **零 ODE 声明式 MNA、SIL 插件与 SVG** | 无需手写 ODE：通过 `user_config/template_mna/` 与 `bin/mna_netlist_runner`（支持 `--ctrl-plugin` 挂 C 插件与 `voltage_ps_pi`）直接运行 Buck / Boost / LLC / DAB 网表并生成可读拓扑 SVG | [`user_config/template_mna/`](user_config/template_mna/README.md)、[`peripherals/dsp_circuit_bridge.h`](peripherals/dsp_circuit_bridge.h)、[`tools/render_mna_svg.py`](tools/render_mna_svg.py) |
| **Open-Core 数值求解内核与 V&V 基线** | `102` 个公开 `sim_ys_*`/`wfs_writer_*` ABI：刚性变步长 `TR-BDF2`、稀疏 LU `MNA-DAE`、`POP` 周期稳态、`.ckpt` 快照及可复现 `sim-ys vv` 精度/守恒基准 | [`DC/VV_BENCHMARK.md`](DC/VV_BENCHMARK.md)、`lib/`、`include/sim_ys/`、`python/sim_ys/` |
| **芯片无关 DSP 外设层** | 兼容 TI C2000 / STM32G474 语义：`PWM` / `PFM` / `Phase-Shift`、`ZERO` 装载、`RED/FED` 死区、`16` 通道 ADC SOC/EOC、`DAC+斜坡`、`COMP+LEB`、`XBAR CBC/OST` 与 `DspWarmCheckpoint` | [`peripherals/`](peripherals/dsp_subsystem.h)、[`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) |
| **240 点 Virtual FRA 与精确 $H(z)$** | C99 `3x3` 正交解调探头、饱和缩幅、相位解缠绕、`Fc/PM/GM/Ms/Mt`、控制器反嵌与 `3P3Z` 等单文件 `float32_t` C99 生成；精确 `SimDiscreteTf` | [`tools/fra_sweep.py`](tools/fra_sweep.py)、`control/`、`power_control_tools/` |
| **统一 CLI、配置迁移与收敛排障** | `pyproject.toml` 一键安装 `sim-ys`（无需 `PYTHONPATH`）；`sim-ys preflight` 环境/容差体检、`sim-ys migrate` 统一转 `sim_spec.v1`、`sim-ys diagnose --explain-failure` 定位不收敛热节点 | [`pyproject.toml`](pyproject.toml)、[`tools/agent_preflight.py`](tools/agent_preflight.py)、[`tools/migrate_config.py`](tools/migrate_config.py) |
| **连续 ABM / 逻辑与参考案例** | 运放/OTA/滞回比较器/ZCD/`TABLE/FREQ` 卷积、数字逻辑器件、Step-by-Step 模板、UCC28180 PFC 与 B2 插件 (`--ctrl-plugin`) | [`devices/`](devices/abm/abm_blocks.c)、[`DC/ANALOG_ABM.md`](DC/ANALOG_ABM.md)、[`user_config/projects/ucc28180_082511/`](user_config/projects/ucc28180_082511) |

---

## 5. 快速上手：从 AI-First 闭环到桌面签核

### 5.1 路线 A：一键体检、V&V 验证、AI-First `sim_spec` 回归矩阵与 MCP（推荐起点）

```sh
# 1) 一键体检环境、Core ABI、配置容差与验收契约（无需 PYTHONPATH）
.venv/bin/sim-ys preflight --spec user_config/projects/demo_buck_48v12v/sim_spec.json
.venv/bin/sim-ys vv

# 2) 运行多工况并发回归矩阵，生成紧凑因果诊断 diagnosis.json（支持 --verify-convergence 双容差复验）
.venv/bin/sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --verify-convergence
.venv/bin/sim-ys run user_config/template_mna/sim_spec.json --verify-convergence

# 3) 端到端体验 MCP 自主整定（从基线 2P2Z 到全工况 PASS 的 3P3Z 并生成离线签核 HTML）
.venv/bin/python tools/ai_tuning_demo.py

# 4) 启动本地 stdio MCP Server 接入 Claude Code / Codex / Cursor / Antigravity（详见 mcp/sim_ys_mcp/README.md）
.venv/bin/sim-ys mcp
```

### 5.2 路线 B：声明式 MNA 多拓扑网表（无需手写 ODE）与拓扑 SVG 回显

```sh
# 1) 零手写 C 方程直接运行模板与 Boost / LLC / DAB 声明式网表
.venv/bin/sim-ys run user_config/template_mna/netlist.json --wfs-out starter_buck_mna.wfs
.venv/bin/sim-ys run configs/boost_mna_netlist.json --wfs-out boost_mna.wfs
.venv/bin/sim-ys run configs/llc_mna_netlist.json   --wfs-out llc_mna.wfs
.venv/bin/sim-ys run configs/dab_mna_netlist.json   --wfs-out dab_mna.wfs

# 2) 生成电路网表可视化 SVG 并在 Scope 查看波形
.venv/bin/python tools/render_mna_svg.py --netlist configs/boost_mna_netlist.json --out boost_topology.svg
.venv/bin/sim-ys scope boost_mna.wfs
```

### 5.3 路线 C：C2000 受限主机侧 SIL 回放与故障注入

```sh
# 1) 先核查目标芯片在 mcu_adapters/ 中的声明覆盖范围
.venv/bin/sim-ys preflight --device f280049c --require pwm_basic --require adc_basic
# 2) 参考 DC/MCU_PERIPHERAL_SIL.md 与 examples/f28004x_buck_sil/ 进行主机侧回放，
#    或使用 peripherals/dsp_fault_inject.h 注入 ISR 延时抖动、ADC 卡死与 PWM 丢脉冲。
```

### 5.4 路线 D：预编译参考模型、240 点 FRA、配置迁移与台架 CSV 对标

```sh
# 1) 预编译 Buck VMC / UCC28180 PFC / MNA 演示与无头定量验收
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs
./bin/ucc28180_pfc ucc_demo.wfs 0.01 50
.venv/bin/sim-ys analyze --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 2) 将旧配置 / MNA 网表 / Demo 一键转换为统一 sim_spec.v1
.venv/bin/sim-ys migrate configs/boost_mna_netlist.json --out boost_spec.json

# 3) 打开 Scope（加 --companion 启动实时 AI 验收伴侣视图）
.venv/bin/sim-ys scope --companion
```

### 5.5 路线 E：B2 外部控制插件 (`--ctrl-plugin`) 与全量 CMake 构建

```sh
# 仅编译控制插件共享库，直接挂载到 buck_vmc_sim 或 mna_netlist_runner
cc -O3 -std=c99 -fvisibility=hidden -shared -Iinclude examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
./bin/mna_netlist_runner --netlist user_config/template_mna/netlist.json --ctrl-plugin ./sample_plugin.dylib --wfs-out plugin.wfs

# 或使用 CMake 链接 lib/sim_ys_core 重建所有开源外壳二进制（macOS / Linux / Windows 通用）
cmake -S . -B build_out -DCMAKE_BUILD_TYPE=Release
cmake --build build_out --parallel
```

---

## 6. 仓库目录结构

```text
PWR_SIM_YS/
├── pyproject.toml            # Python 打包定义与统一 CLI 入口 (sim-ys)
├── mcp/sim_ys_mcp/           # 15 个工具本地 stdio MCP Server、locked_hardware 防护与 BudgetGuard
├── user_config/              # sim_spec.schema.json、template_mna/、template_step_by_step/、demo_buck_48v12v & ucc28180_082511
├── mcu_adapters/             # C2000 F28004x / F280039C 受限主机侧 SIL 适配器与覆盖度清单
├── include/sim_ys/           # Open-Core 公开 C ABI 头文件（102 符号稳定契约）
├── peripherals/              # 芯片无关 DSP 外设层（PWM/PFM/PS/ADC/DAC/COMP/XBAR/FRA/EventTrace/FaultInject/CircuitBridge）
├── devices/                  # C99 功率器件（MOSFET/二极管）、模拟比较器/ZCD/ABM 与数字逻辑原语
├── control/                  # C99 滤波器、补偿器（精确 H(z) SimDiscreteTf）、Clarke/Park/PLL
├── power_control_tools/      # 控制器综合、相位解缠绕、Fc/PM/GM/Ms/Mt、反嵌与自动整定引擎
├── topologies/               # Buck VMC / Buck PCMC / LLC 半桥及 Boost/LLC/DAB MNA 规格入口
├── demo/ti_digitalpower_sdk/ # 15 个可运行公开参考仿真 Demo 与 28 个预设工况
├── scope/                    # PySide6 + PyQtGraph + VTK 示波器（波形/Bode/双光标/FFT/CSV 叠加/3D MagneticDock A/B/Companion）
├── python/sim_ys/            # Python ctypes 封装与统一 sim-ys CLI
├── tools/                    # agent_preflight / vv_benchmark / run_matrix / diagnose_run / fra_sweep / magnetic_* / run_magnetic_demo_cases / open_scope
├── examples/ & configs/      # F28004x Buck SIL、mna_netlist_runner、B2 插件、Boost/LLC/DAB MNA 网表与 ABM 示例
├── DC/                       # 安装指南、V&V 基线、ABM/逻辑手册、UCC28180 手册、AI 工作流手册与实测附图
├── lib/ & bin/               # 脱敏 sim_ys_core 双平台库（macOS arm64 + Win11 x64）与预编译运行器
├── setup_env.sh / .ps1       # macOS 与 Windows 一键 Python 环境初始化脚本
└── CMakeLists.txt            # 开源外壳统一构建脚本
```

---

## 7. 文档索引

- 接入已有固件时，先向 Agent 指定本机固件目录、目标工程和实际构建配置。[Step 0 固件接入](DC/USER_CONFIG_MANUAL.md#step-0-从现有固件接入) · [可复制的 Agent 提示词](user_config/AGENT_PROMPT_TEMPLATE.md)
- [数值精度与性能验证基线 (`DC/VV_BENCHMARK.md`)](DC/VV_BENCHMARK.md)
- [TI 公开设计参考仿真与运行命令 (`DC/TI_REFERENCE_DEMOS.md`)](DC/TI_REFERENCE_DEMOS.md)
- [零 ODE 声明式 MNA 入门模板 (`user_config/template_mna/README.md`)](user_config/template_mna/README.md)
- [MCP 客户端配置与 8 工具参考 (`mcp/sim_ys_mcp/README.md`)](mcp/sim_ys_mcp/README.md)
- [MCU 外设 SIL 范围与边界 (`DC/MCU_PERIPHERAL_SIL.md`)](DC/MCU_PERIPHERAL_SIL.md) · [F28004x 适配器 (`mcu_adapters/c2000_f28004x/README.md`)](mcu_adapters/c2000_f28004x/README.md)
- [`sim_spec.v1` JSON Schema](user_config/sim_spec.schema.json) · [`diagnosis.v1` JSON Schema](tools/schemas/diagnosis.schema.json)
- [安装配置与排障指南 (`DC/SETUP_GUIDE.md`)](DC/SETUP_GUIDE.md) · [Step 1–4 参数字典与 SDK 手册 (`DC/USER_CONFIG_MANUAL.md`)](DC/USER_CONFIG_MANUAL.md)
- [模拟电路分步建模指南 (`DC/ANALOG_AGENT_STEP_BY_STEP.md`)](DC/ANALOG_AGENT_STEP_BY_STEP.md) · [ABM (`DC/ANALOG_ABM.md`)](DC/ANALOG_ABM.md) · [数字逻辑 (`DC/LOGIC_DEVICES.md`)](DC/LOGIC_DEVICES.md) · [模拟器件接口 (`DC/ANALOG_DEVICE_INTERFACES.md`)](DC/ANALOG_DEVICE_INTERFACES.md) · [ABM 信号块 (`DC/ABM_SIGNAL_INTERFACES.md`)](DC/ABM_SIGNAL_INTERFACES.md)
- [SIMPLIS 网表到可修改 C 模型：UCC28180 PFC (`DC/SIMPLIS_TO_C_UCC28180.md`)](DC/SIMPLIS_TO_C_UCC28180.md)
- [AI Agent 决策树与操作规范 (`AGENTS.md`)](AGENTS.md) · [外设建模排障手册 (`DC/AGENT_WORKFLOW_GUIDE.md`)](DC/AGENT_WORKFLOW_GUIDE.md)
- [开源外壳协议 (`LICENSE`)](LICENSE) · [闭源计算内核许可协议 (`CORE_BINARY_LICENSE.md`)](CORE_BINARY_LICENSE.md)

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

> 反馈 Bug 或建议时，请尽量附上操作系统、Python 版本、使用的拓扑/配置文件（`sim_spec.json` 或 `01_sim_config.json`）、预期结果、实际报错输出及示波器截图。涉及**商业授权与定制合作**请通过 Email 或微信直接联系作者。

---

## 10. 许可协议

- 开源外壳代码遵循 [`LICENSE`](LICENSE)；
- 预编译计算内核 `sim_ys_core` 遵循 [`CORE_BINARY_LICENSE.md`](CORE_BINARY_LICENSE.md)。
