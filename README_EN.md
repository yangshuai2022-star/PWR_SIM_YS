<div align="center">

# PWR_SIM_YS

**AI-native power electronics development and verification**

Let your coding assistant run C control code, test operating conditions and trace failures to waveforms before board bring-up.

[![Release](https://img.shields.io/badge/Release-v0.5.0-00b894?style=flat-square)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
[![Gitee Mirror](https://img.shields.io/badge/Gitee-China%20Mirror-c71d23?style=flat-square)](https://gitee.com/maileyang/PWR_SIM_YS)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](DC/SETUP_GUIDE.md)
[![Platform](https://img.shields.io/badge/Platform-macOS%20arm64%20%7C%20Windows%2011%20x64-1e293b?style=flat-square)](#platforms--licensing)
[![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-f59e0b?style=flat-square)](LICENSE)

[简体中文](README.md) · **English** · [Setup Guide](DC/SETUP_GUIDE.md) · [Reference Demos (15)](DC/TI_REFERENCE_DEMOS.md) · [AI Agent Guide](AGENTS.md)

</div>

---

## Give this to your coding assistant

> Clone https://github.com/yangshuai2022-star/PWR_SIM_YS into a new directory. Follow AGENTS.md section 0 for headless setup and preflight. Run the prebuilt 48 V to 12 V Buck load step locally. Report minimum Vout at 5–7 ms, mean and peak-to-peak ripple at 7–8 ms, overlapping gate sample count, waveform path and replay commands. If blocked, give the failing step and error. Do not invent results or change client settings.

Use Codex, Claude Code or Cursor with local terminal access. The first run needs no C compiler or MCP registration. SIM_YS runs locally. Check the assistant's data settings before sharing any proprietary files.

## Can one line of C turn a 12 V supply into a 9.19 V supply?

![Baseline and restored Buck traces overlap. A 20 percent duty cap drops the simulated output to 9.188 V.](DC/assets/buck_duty_limit.svg)

We injected a 20% duty cap in a copy of the example. The input, plant and 11.8–12.2 V steady-state criterion stayed fixed for all three runs.

| C controller | Steady duty | Mean at 7–8 ms | Verdict | Solver trust |
| --- | ---: | ---: | --- | --- |
| Baseline | 25.97% | 11.993 V | PASS | OK |
| Injected limit | 20.00% | 9.188 V | FAIL_SPEC | DEGRADED |
| Limit removed | 25.97% | 11.993 V | PASS | OK |

An ideal Buck needs about 12 / 48 = 25% duty. The fault trace shows `duty_cmd` pinned at 20%. The convergence check passed, but the fault run still reported degraded solver trust. Treat 9.188 V as an observation from that run. If undervoltage persists after restoring the code, revisit the diagnosis.

## Three experiments to replay

| Question | Observation | Reproduce |
| --- | --- | --- |
| How far does Vout dip? | 4 Ω to 2 Ω at 5 ms. Minimum 11.422 V, steady ripple 102.6 mVpp. | [Prebuilt Buck](DC/SETUP_GUIDE.md#step) |
| Can a regression test catch a C change? | Inject a duty cap, check the failed assertion, restore and rerun. | [Fault injection, C compiler required](DC/SETUP_GUIDE.md#fault) |
| What does tuning cost? | An independent 240-point sweep shows higher phase margin and lower gain margin. | [FRA and transient replay](DC/SETUP_GUIDE.md#fra) |

These baseline records come from the same regression suite carried forward into v0.5.0. The prebuilt example and editable C project use different controllers. Public binaries target the two platforms below. These observations do not establish hardware readiness.

<details>
<summary><strong>Run manually without an assistant</strong></summary>

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS
```

Review the setup script first. Choose your platform and use a new filename if `step.wfs` already exists.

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

[Setup and troubleshooting (Chinese)](DC/SETUP_GUIDE.md) · [MCP](DC/SETUP_GUIDE.md#mcp) · [Report a first-run issue using redacted public demo data only](https://github.com/yangshuai2022-star/PWR_SIM_YS/issues/new?title=%5BFirst%20run%5D%20&body=OS%20%2F%20CPU%20%2F%20Python%3A%20%0AGit%20SHA%20or%20package%3A%20%0AAgent%20%2B%20CLI%20or%20MCP%3A%20%0ALast%20successful%20step%3A%20%0AFirst%20failed%20command%20and%20error%20%28redacted%29%3A%20%0ARetry%20result%20%2F%20elapsed%20time%3A%20%0A%0A%E8%AF%B7%E4%BB%85%E7%94%A8%E5%85%AC%E5%BC%80%E7%A4%BA%E4%BE%8B%E5%A4%8D%E7%8E%B0%EF%BC%8C%E5%88%A0%E9%99%A4%E7%A7%81%E6%9C%89%E8%B7%AF%E5%BE%84%E3%80%81%E5%AF%86%E9%92%A5%E5%92%8C%E5%AE%A2%E6%88%B7%E6%95%B0%E6%8D%AE%E3%80%82%20Public%20demo%20only.%20Remove%20secrets%20and%20private%20data.)

## What's New in `v0.5.0`

| Area | `v0.5.0` Highlights | Entry / Shortcut |
| :--- | :--- | :--- |
| **AI-Native Low-Context Protocol** | Unified CLI & MCP `run:<id>` / `run:latest` / `run:prev` handles and SI-unit sanity guardrails; progressive **L0 `brief` (≤3.5 KB) → L1 `inspect` (≤4 KB + headless 4-panel PNG card) → L2 `slice` (≤6 KB peak-preserving) → `diff` (≤3 KB)**; lean MCP **`--profile core` (11 tools)** | `sim-ys run --agent` / `SIM_YS_MCP_PROFILE=core` |
| **C99 Core Speedup & Crime Scene** | Good Broyden quasi-Newton POP shooting, PWL `J_mode` caching (**3.7×** speedup on 150-cycle Buck), CSR Sparse LU row scaling; emits `*.wfs.crime_scene.json` (hot node, residual, chatter, step collapse) on `SIM_STEP_FAILED` | `libsim_ys_core` / `sim-ys brief <crime_scene>` |
| **Scope Pyramid & Power Views** | Lazy multi-level **Min/Max pyramid** (**167×** zoom speedup on 10M samples); **X-Y Trajectory & SOA**, **Cycle Overlay / Persistence**, **Cycle-by-Cycle Trends** (push-to-scope `trend.*` channels); `--roi <id> --cursors` deep-link focus with **auto-popup dialogs OFF by default** | `sim-ys scope run:latest --roi <id> --cursors` |
| **4 GiB RAM-First WFS & Pro UX** | Buffers up to **4 GiB RAM** (`SIM_YS_MEM_BUDGET_MB`) spilling automatically to temp storage; declarative `scope_config.json`, amber Zoom bar (`F9`), Zen Mode (`F11`), Pane Maximize (`Z`), `Y1/Y2` cursors (`H`), HUD (`F7`), Math (`Ctrl+M`), and one-click installers | `setup_env.sh` / `setup_env.ps1` |

---

## End-to-End Architecture

```mermaid
flowchart LR
    A["sim_spec.v1 Contract<br/>Scenarios + Hardware Locks"] --> B["C99 Control / C2000 SIL<br/>peripherals/ DSP Layer"]
    B --> C["libsim_ys_core (C99)<br/>TR-BDF2 · PWL J_mode · Broyden POP"]
    C --> D["4 GiB RAM-First .wfs<br/>+ crime_scene.json"]
    D --> E["L0/L1/L2 Progressive Protocol<br/>brief · inspect · slice · diff"]
    D --> F["Scope Pro<br/>Pyramid · X-Y/Overlay/Trends · 3D Mag"]
    E --> F
```

---

## Simulation results and reference designs

### 1. 48 V → 12 V Sync Buck + 240-Point Virtual FRA Auto-Tuning

| Controller | Min Vout, 5–7 ms | Peak IL, 0–8 ms | Crossover | Phase margin | Gain margin | Sweep status |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2P2Z | 11.422 V | 9.894 A | 3.431 kHz | 38.51° | 18.55 dB | REVIEW_PM |
| 3P3Z | 11.622 V | 9.119 A | 5.006 kHz | 55.08° | 7.90 dB | PASS |

Tuning reduced the voltage dip by 0.200 V and cost 10.65 dB of gain margin. Check the new sweep against your project limits. The screenshots below illustrate earlier runs.

![Buck VMC Open-Loop vs Baseline 2P2Z vs Auto-Tuned 3P3Z Waveforms](DC/assets/buck_vmc_waveforms.png)

![Buck VMC Native 240-Point Virtual FRA Bode Comparison](DC/assets/buck_vmc_bode.png)

---

### 2. 15 reference designs with 28 preset scenarios

Activate the virtual environment first. Native demos may require CMake and a C compiler.

Covering **Buck VMC/PCMC, 4-Phase Coupled Buck, PSFB, LLC, CLLLC, DAB (SPS/EPS), Series-Resonant DAB, 2-Stage OBC, Vienna, T-Type 3-Level, ANPC, Single-Phase LCL Grid Inverter, Solar MPPT, and Bidirectional Battery Formation**. [Full Demo Catalog](DC/TI_REFERENCE_DEMOS.md)

```sh
sim-ys demo list
sim-ys demo run tidm_02022_multiphase_buck --scenario load_step
sim-ys demo verify
```

![Simulated four-phase Buck load step and inductor currents](DC/assets/ti_four_phase_buck_load_step.png)

<details>
<summary>Browse waveforms for all 15 demos</summary>

<details>
<summary>TIDM-DC-DC-BUCK · VMC</summary>

![TIDM-DC-DC-BUCK · VMC simulation waveforms](DC/assets/ti_reference_waveforms/tidm_dc_dc_buck_vmc.png)

</details>

<details>
<summary>TIDM-DC-DC-BUCK · PCMC</summary>

![TIDM-DC-DC-BUCK · PCMC simulation waveforms](DC/assets/ti_reference_waveforms/tidm_dc_dc_buck_pcmc.png)

</details>

<details>
<summary>TIDA-010054 · DAB</summary>

![TIDA-010054 · DAB simulation waveforms](DC/assets/ti_reference_waveforms/tida_010054_dab.png)

</details>

<details>
<summary>TIDA-010062 · LLC</summary>

![TIDA-010062 · LLC simulation waveforms](DC/assets/ti_reference_waveforms/tida_010062_llc.png)

</details>

<details>
<summary>TIDM-SOLAR-DCDC · MPPT</summary>

![TIDM-SOLAR-DCDC · MPPT simulation waveforms](DC/assets/ti_reference_waveforms/tidm_solar_dcdc_mppt.png)

</details>

<details>
<summary>TIDA-010257 · VIENNA</summary>

![TIDA-010257 · VIENNA simulation waveforms](DC/assets/ti_reference_waveforms/tida_010257_vienna.png)

</details>

<details>
<summary>TIDM-02000 · PSFB</summary>

![TIDM-02000 · PSFB simulation waveforms](DC/assets/ti_reference_waveforms/tidm_02000_psfb.png)

</details>

<details>
<summary>TIDA-010086 · BATTERY</summary>

![TIDA-010086 · BATTERY simulation waveforms](DC/assets/ti_reference_waveforms/tida_010086_battery.png)

</details>

<details>
<summary>TIDM-02002 · CLLLC</summary>

![TIDM-02002 · CLLLC simulation waveforms](DC/assets/ti_reference_waveforms/tidm_02002_clllc.png)

</details>

<details>
<summary>TIDM-02013 · OBC</summary>

![TIDM-02013 · OBC simulation waveforms](DC/assets/ti_reference_waveforms/tidm_02013_obc.png)

</details>

<details>
<summary>TIDA-01606 · TNPC</summary>

![TIDA-01606 · TNPC simulation waveforms](DC/assets/ti_reference_waveforms/tida_01606_tnpc.png)

</details>

<details>
<summary>TIDA-010210 · ANPC</summary>

![TIDA-010210 · ANPC simulation waveforms](DC/assets/ti_reference_waveforms/tida_010210_anpc.png)

</details>

<details>
<summary>TIDA-010966 · SRDAB</summary>

![TIDA-010966 · SRDAB simulation waveforms](DC/assets/ti_reference_waveforms/tida_010966_srdab.png)

</details>

<details>
<summary>TIDM-02022 · MULTIPHASE BUCK</summary>

![TIDM-02022 · MULTIPHASE BUCK simulation waveforms](DC/assets/ti_reference_waveforms/tidm_02022_multiphase_buck.png)

</details>

<details>
<summary>TIDM-HV-1PH-DCAC · LCL</summary>

![TIDM-HV-1PH-DCAC · LCL simulation waveforms](DC/assets/ti_reference_waveforms/tidm_hv_1ph_dcac_lcl.png)

</details>

</details>

> **Note**: Reference demos model public TI topologies and specs independently on top of SIM_YS's open C99 control library ([`control/`](control/)) and DSP peripheral layer ([`peripherals/`](peripherals/)); they do not compile TI DigitalPower SDK firmware sources.

---

### 3. Integrated 3D Magnetic Co-Simulation (Buck / PFC / 800 W LLC)

| Case | Core / Mesh / Winding | 3D Inductance & Coupling | Loss Results |
| :--- | :--- | :--- | :--- |
| **Buck Inductor** (`100 kHz`) | `PQ 35/35` · `128³` · 2×2.49 mm gap | `L_target 180 µH` → **`177.59 µH`** | `P_core 0.115 W` · `P_cu 2.22 W` |
| **PFC Inductor** (`50 Hz + 56 kHz`) | `E 65/32/27` · `80³` · 2×2.05 mm gap | `L_target 330 µH` → **`340.39 µH`** | `P_core 0.055 W` · `P_cu 9.64 W` |
| **800 W LLC Concentric `P-S`** | `PQ 40/40` · `80³` · `16:1` | `Lm 107.2 µH` · `L_lk 3.884 µH` · `k 0.9815` | `H_max 4.60 kA/m` · Total `4.39 W` |
| **800 W LLC Interleaved `P-S-P`** | `PQ 40/40` · `80³` · Pri Litz + Sec 4×foil | `Lm 108.2 µH` · **`L_lk 1.092 µH (-71.9%)`** · **`k 0.9949`** | **`H_max 2.32 kA/m (-49.6%)`** · Total **`4.08 W`** |

![800W LLC Transformer PQ 40/40 Concentric vs Interleaved 3D Field and Loss Comparison](DC/assets/llc_transformer_3d_proof.png)

---

## Platforms & Licensing

| Platform | Status | How to Run |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | Ready out of the box | Bundled sanitized `lib/libsim_ys_core.dylib`, `lib/libsim_ys_abm.a`, and `bin/*` (also in Releases) |
| **Windows 11 x64** | Supported | Clone the full repository and run `.\setup_env.ps1 -Headless`. Keep `bin/` and `lib/` at the same revision. |

- **Open-Source Shell**: `peripherals/`, `devices/`, `control/`, `power_control_tools/`, `scope/`, `tools/`, `mcp/`, `mcu_adapters/`, and `topologies/` are fully open source.
- **Licensing ([LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md))**: Free for personal learning, academic research, teaching, and internal enterprise evaluation/PoC/benchmarking. Commercial product delivery, production toolchains, or redistribution require prior written authorization. Reverse engineering of `sim_ys_core` is strictly prohibited.
- **Engineering Boundary**: Simulation and virtual FRA results provide software/model evidence only and never replace physical bench measurements, thermal/EMI testing, or high-voltage isolation sign-off.
- **Author & Contact**: **Yang Shuai (杨帅)** · Companion toolbox: [power-design-toolkit](https://github.com/yangshuai2022-star/power-design-toolkit) · Email `maileyang@qq.com` · WeChat `maileyang`
