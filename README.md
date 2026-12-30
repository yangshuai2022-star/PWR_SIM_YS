<div align="center">

# PWR_SIM_YS

**AI 原生电力电子开发与验证平台**

上板前，让你的 AI 助手运行 C 控制代码、遍历工况，用波形和验收规则定位问题。

[![Release](https://img.shields.io/badge/Release-v0.5.0-00b894?style=flat-square)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
[![Gitee](https://img.shields.io/badge/Gitee-国内镜像同步-c71d23?style=flat-square)](https://gitee.com/maileyang/PWR_SIM_YS)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](DC/SETUP_GUIDE.md)
[![Platform](https://img.shields.io/badge/Platform-macOS%20arm64%20%7C%20Windows%2011%20x64-1e293b?style=flat-square)](#平台支持与授权)
[![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-f59e0b?style=flat-square)](LICENSE)

**简体中文** · [English](README_EN.md) · [安装指南](DC/SETUP_GUIDE.md) · [TI 参考案例 (15 Demos)](DC/TI_REFERENCE_DEMOS.md) · [AI Agent 规范](AGENTS.md)

</div>

---

## 把这句话交给你的 AI 助手

> 请从 https://github.com/yangshuai2022-star/PWR_SIM_YS 克隆到新目录，按 AGENTS.md 第 0 节在本机无界面安装并做预检，用预编译 Buck 跑 48 V 转 12 V 负载阶跃，给出 5–7 ms 最低输出电压、7–8 ms 平均电压和纹波、上下管同时导通采样数，以及波形路径和复现命令。若受阻，报告失败步骤和原始错误，不要编造结果或改我的客户端配置。

可交给具备本地终端权限的 Codex、Claude Code 或 Cursor。首跑免 C 编译器，无需先配置 MCP。SIM_YS 在本机运行，外部助手如何处理数据取决于客户端设置。先用公开示例，别把客户工程贴进对话。

## 一行限幅代码，能让 12 V 电源只输出 9.19 V 吗？

![Buck 仿真对照，基线和恢复后的波形重合，占空比限制到 20% 时稳态电压降至 9.188 V](DC/assets/buck_duty_limit.svg)

在示例副本中人为加入 20% 占空比上限。保持输入、功率级和 11.8–12.2 V 稳态验收范围不变，运行同一工况三次。

| C 控制器 | 稳态占空比 | 7–8 ms 均值 | 程序判定 | 求解器可信度 |
| --- | ---: | ---: | --- | --- |
| 原始版本 | 25.97% | 11.993 V | PASS | OK |
| 注入限幅 | 20.00% | 9.188 V | FAIL_SPEC | DEGRADED |
| 撤销限幅 | 25.97% | 11.993 V | PASS | OK |

理想 Buck 的占空比估算为 12 / 48 = 25%。波形显示故障组的 `duty_cmd` 卡在 20%。这次故障注入通过了收敛对照，但求解器仍提示降级，9.188 V 仅作本次仿真观察值。若解除限幅后仍欠压，就要重新检查因果判断。

## 三个可复现实验

| 想回答的问题 | 操作与观察 | 入口 |
| --- | --- | --- |
| 负载加倍会跌到多少？ | 5 ms 从 4 Ω 切到 2 Ω，输出最低 11.422 V，稳态纹波 102.6 mVpp | [预编译 Buck](DC/SETUP_GUIDE.md#step) |
| C 代码改错能被拦住吗？ | 固定验收条件，注入限幅，查看失败断言，再恢复重跑 | [控制器故障对照，需 C 编译器](DC/SETUP_GUIDE.md#fault) |
| 整定会牺牲什么？ | 独立重扫 240 点，相位裕度提高，增益裕度下降 | [扫频与时域复验](DC/SETUP_GUIDE.md#fra) |

以上为 v0.5.0（基线沿用 v0.4.0 同源回归）在本地的仿真记录。预编译示例与可编辑 C 工程使用不同控制器。公开预编译包面向下面两种平台，数值用于对照，不代表硬件验收。

<details>
<summary><strong>不用 AI，手动跑第一次仿真</strong></summary>

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS
```

确认来源和安装脚本可信，选择对应平台执行。若已有 `step.wfs`，请换新文件名。

**Windows 11 x64 · PowerShell**

```powershell
.\setup_env.ps1 -Headless
.\.venv\Scripts\sim-ys.exe preflight
.\bin\buck_vmc_sim.exe --mode closed-loop --wfs-out step.wfs
.\.venv\Scripts\sim-ys.exe analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.005 --t-stop 0.007 --json
.\.venv\Scripts\sim-ys.exe analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.007 --t-stop 0.008 --json
```

**macOS · Apple Silicon**

```sh
./setup_env.sh --headless
.venv/bin/sim-ys preflight
./bin/buck_vmc_sim --mode closed-loop --wfs-out step.wfs
.venv/bin/sim-ys analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.005 --t-stop 0.007 --json
.venv/bin/sim-ys analyze step.wfs --gate-pair pwm_h,pwm_l --channels vout_v,il_a --t-start 0.007 --t-stop 0.008 --json
```

</details>

[安装与排障](DC/SETUP_GUIDE.md) · [给 Agent 接入 MCP](DC/SETUP_GUIDE.md#mcp) · [反馈首跑问题（仅提交脱敏后的公开示例信息）](https://github.com/yangshuai2022-star/PWR_SIM_YS/issues/new?title=%5BFirst%20run%5D%20&body=OS%20%2F%20CPU%20%2F%20Python%3A%20%0AGit%20SHA%20or%20package%3A%20%0AAgent%20%2B%20CLI%20or%20MCP%3A%20%0ALast%20successful%20step%3A%20%0AFirst%20failed%20command%20and%20error%20%28redacted%29%3A%20%0ARetry%20result%20%2F%20elapsed%20time%3A%20%0A%0A%E8%AF%B7%E4%BB%85%E7%94%A8%E5%85%AC%E5%BC%80%E7%A4%BA%E4%BE%8B%E5%A4%8D%E7%8E%B0%EF%BC%8C%E5%88%A0%E9%99%A4%E7%A7%81%E6%9C%89%E8%B7%AF%E5%BE%84%E3%80%81%E5%AF%86%E9%92%A5%E5%92%8C%E5%AE%A2%E6%88%B7%E6%95%B0%E6%8D%AE%E3%80%82%20Public%20demo%20only.%20Remove%20secrets%20and%20private%20data.)

## `v0.5.0` 核心亮点

| 维度 | `v0.5.0` 能力升级 | 入口 / 快捷键 |
| :--- | :--- | :--- |
| **AI-Native 低上下文协议** | CLI 与 MCP 统一 `run:<id>` / `run:latest` / `run:prev` 句柄与 SI 量纲防呆；按 **L0 `brief` (≤3.5 KB) → L1 `inspect` (≤4 KB + 无头 4 联 PNG 卡片) → L2 `slice` (≤6 KB 保峰抽稀) → `diff` (≤3 KB)** 渐进披露；MCP 支持 **`--profile core`（11 个核心工具）** | `sim-ys run --agent` / `SIM_YS_MCP_PROFILE=core` |
| **C99 计算引擎提速 & 黑匣子** | Good Broyden 拟牛顿 POP 打靶、PWL `J_mode` 缓存（150 周期 Buck **3.7×** 提速）、CSR Sparse LU 行缩放；不收敛时自动写出 `*.wfs.crime_scene.json` 直击热节点与残差 | `libsim_ys_core` / `sim-ys brief <crime_scene>` |
| **示波器金字塔 & 功率专题视图** | 惰性多级 **Min/Max 金字塔**（10M 采样 **167×** 缩放加速）；新增 **X-Y 开关轨迹与 SOA**、**周期叠加 / 余辉视图**、**逐周期趋势提取**（支持 `trend.*` 虚拟通道）；支持 `--roi <id> --cursors` 深度跳转且**默认关闭分析弹窗自动弹出** | `sim-ys scope run:latest --roi <id> --cursors` |
| **WFS 内存优先 & Pro 交互** | 默认 **4 GiB RAM 缓冲**（`SIM_YS_MEM_BUDGET_MB`）超额自动溢盘、`scope_config.json` 声明式布局、亮橙色 Zoom 进度条（`F9`）、极简模式（`F11`）、窗格放大（`Z`）、水平游标 `Y1/Y2`（`H`）、HUD（`F7`）、数学通道（`Ctrl+M`）与一键安装器 | `setup_env.sh` / `setup_env.ps1` |

---

## 端到端闭环架构

```mermaid
flowchart LR
    A["sim_spec.v1 契约<br/>工况矩阵 + 硬件红线"] --> B["C99 控制律 / C2000 SIL<br/>peripherals/ DSP 外设层"]
    B --> C["libsim_ys_core (C99)<br/>TR-BDF2 · PWL J_mode · Broyden POP"]
    C --> D["4 GiB RAM-First .wfs<br/>+ crime_scene.json"]
    D --> E["L0/L1/L2 低上下文协议<br/>brief · inspect · slice · diff"]
    D --> F["Scope Pro 示波器<br/>Pyramid · X-Y/Overlay/Trends · 3D 磁件"]
    E --> F
```

---

## 仿真结果与更多案例

### 1. 48 V → 12 V 同步 Buck 闭环 + 240 点 Virtual FRA 自动整定

| 控制器 | 5–7 ms 最低电压 | 0–8 ms 电感峰值 | 穿越频率 | 相位裕度 | 增益裕度 | 扫频判定 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2P2Z | 11.422 V | 9.894 A | 3.431 kHz | 38.51° | 18.55 dB | REVIEW_PM |
| 3P3Z | 11.622 V | 9.119 A | 5.006 kHz | 55.08° | 7.90 dB | PASS |

整定后电压跌落减小了 0.200 V，增益裕度也减小了 10.65 dB。表中使用重新扫频的结果，是否采用要对照项目要求。下方为早期运行的界面示例。

![Buck VMC 开环、基线 2P2Z 与自动整定 3P3Z 时域对比波形](DC/assets/buck_vmc_waveforms.png)

![Buck VMC 原生 240 点 Virtual FRA 整定前后 Bode 对比](DC/assets/buck_vmc_bode.png)

---

### 2. 15 个参考电源案例（28 个预设工况）

进入虚拟环境后运行。原生案例可能需要 CMake 和 C 编译器。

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
| **Windows 11 x64** | 支持 | 完整克隆后运行 `.\setup_env.ps1 -Headless`。保持 `bin/` 与 `lib/` 版本一致。 |

- **开源外壳**：`peripherals/`、`devices/`、`control/`、`power_control_tools/`、`scope/`、`tools/`、`mcp/`、`mcu_adapters/`、`topologies/` 全部开源。
- **免费使用（[LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md)）**：个人学习、高校科研、开源教学，以及企业内部技术评估、PoC 与基准测试免费使用；商业产品交付、生产工具链或二次分发须事先获得书面授权；严禁对 `sim_ys_core` 二进制执行逆向工程。
- **工程边界**：软件仿真与虚拟扫频结果仅作为软件与集总模型证据，不替代真实功率板高压隔离、温升、EMI 与台架示波器实测签核。
- **作者与联系**：**杨帅（Yang Shuai）** · 开源设计工具箱 [power-design-toolkit](https://github.com/yangshuai2022-star/power-design-toolkit) · Email `maileyang@qq.com` · 微信 `maileyang`
