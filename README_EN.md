# PWR_SIM_YS

[简体中文](README.md) | **English**

> **Platform update (2026-12-12)** This update includes the macOS Apple Silicon solver and executables, along with cross-platform source changes. The bundled Windows x64 DLL, LIB and EXE files remain at `4dccadd`. For reproducible Windows runs, use the [complete earlier snapshot](https://github.com/yangshuai2022-star/PWR_SIM_YS/tree/4dccadd) to keep tools and binaries in sync.

> **AI-First Switching Power Supply & Digital Control Verification Engine (AI-First CAE · Release `v0.3.2`)**

Unlike commercial GUI simulators built for human mouse clicks (PLECS / SIMPLIS / LTspice / Simulink), **PWR_SIM_YS** is engineered from the ground up as an **AI-Agent-native CAE kernel**: **text-contract driven (`sim_spec.v1`) + pure-C99 millisecond headless execution + causal structured `diagnosis.v1` JSON (`< 4 KB`) + 8-tool local `sim-ys-mcp` server + hardware-faithful DSP & bounded C2000 SIL adapters**. Engineers lock the topology, hardware bounds, and acceptance redlines; AI iterates on C99 control laws, runs concurrent scenario matrices and 240-pt Virtual FRA, diagnoses root causes, and delivers signed HTML + `.wfs` evidence for human Workbench/Scope sign-off.

![Python](https://img.shields.io/badge/Python-%3E%3D3.10-blue)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon%20arm64-black)
![Windows](https://img.shields.io/badge/Windows%2011-x64%20(Ready)-0078D6)
[![GitHub Release](https://img.shields.io/github/v/release/yangshuai2022-star/PWR_SIM_YS)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-orange)

TR-BDF2 Stiff ODE · POP Steady-State · Sparse LU · MNA-DAE Netlists · Energy & Zeno V&V · Continuous ABM & Logic · DSP EventTrace & Fault Injection · C2000 F28004x/F280039C SIL · 240-pt Virtual FRA · Exact H(z) & C99 · 8-Tool `sim-ys-mcp` · Unified `sim-ys` CLI · 3D Magnetics (OpenMagnetics/MAS · 128³ · Dual-3D Scope) · macOS arm64 + Windows 11 x64

**PWR_SIM_YS** is the Open-Core switching-level digital-control co-simulation workspace developed by **Yang Shuai (杨帅)**, author of [**power-design-toolkit**](https://github.com/yangshuai2022-star/power-design-toolkit).

---

## Runnable Reference Simulations

The public repository includes **15 demos and 28 preset scenarios** covering synchronous and coupled multiphase Buck, LLC and CLLLC, DAB with SPS and EPS, series-resonant DAB, phase-shift full bridge, two-stage OBC, Vienna, T-type and ANPC converters, an LCL grid inverter, solar MPPT, and bidirectional battery formation. Switching demos build a local runner against the public `sim_ys_core` ABI. Each run saves a fresh WFS and a `report.json` with measured metrics and acceptance checks. [Demo catalog and requirements](DC/TI_REFERENCE_DEMOS.md)

The SIM_YS C99 shell provides PI/PIF, PR, discrete compensators, digital filters, and PLLs. Models connect PWM/PFM/phase shift, ADC sampling, controller updates, and PWM loading to the power stage. Each demo links to its TI design and documents which specifications and control ideas it uses, alongside the assumptions made in its independent implementation (**not** direct compilation of TI DigitalPower SDK firmware). [SIM_YS control library](control/) · [DSP peripherals](peripherals/) · [TI DigitalPower SDK](https://www.ti.com/tool/C2000WARE-DIGITALPOWER-SDK) · [TI C2000 Digital Control Library](https://www.ti.com/tool/C2000-DIGITAL-CONTROL-LIBRARY)

```sh
sim-ys demo list
sim-ys demo run tidm_02022_multiphase_buck --scenario load_step
sim-ys demo verify
```

The plot shows the four-phase Buck load-step run and the interleaved inductor currents. The final voltage averaged 12.024 V, and the phase-current averages differed by at most 0.56 A. [Four-phase Buck model and checks](DC/ti_digitalpower_sdk/tidm_02022_multiphase_buck_demo.md)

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

---

## 3D Magnetic Co-Simulation (Buck / PFC / Two-Winding LLC)

After generating a circuit `.wfs` capture, evaluate full-scale 3D core flux, inductance matrices, partitioned core loss, and AC winding loss directly inside `PWR_SIM_YS` CLI or `sim-ys scope` (`MagneticDock`) without switching tools:

- **OpenMagnetics/MAS Standard Catalog + STEP**: Real-dimension voxel modeling across 7 core families (`PQ`, `EE`, `ETD`, `RM`, `EC`, `ER`, `P`, toroids, plus external `.step` solids), commercial materials, and Litz/foil conductors;
- **Matrix-Free 3D Solver & Loss Engine**: Zero-aliasing `2n-FFT` + finite-volume solver up to `128³` with 1–4 sub-voxel distributed air gaps; partitioned **3D-iGSE core loss** (including 36-phase 50 Hz full-line-cycle PFC integration), **Litz gap-proximity loss**, **Dowell foil AC loss**, and coupled **two-winding transformer inductance matrices**;
- **Live Scope Sync & Dual-3D A/B Compare**: `A/B` cursors drive 3D field playback (`|B|`, `B_z`, `Pv`, `ΔB`, `|H|`, `|J|`), interactive voxel probing, frozen baseline Dual-3D A/B comparison, and standalone interactive HTML report export.

| Verified Case | Core / Mesh / Winding | 3D Inductance & Coupling | 3D Core & AC Winding Loss / Key Finding |
| --- | --- | --- | --- |
| **Buck Inductor** (`400V→200V, 100kHz`) | `PQ 35/35` · `128³` · 54T · 2×2.49 mm gap | `L_target = 180.0 µH` → **`L_3D = 177.59 µH`** | `P_core = 0.115 W` (3D-iGSE) · `P_cu = 2.22 W` (Litz + 3D gap proximity) |
| **PFC Boost Inductor** (`50 Hz + 56.1 kHz`) | `E 65/32/27` · `80³` · 40T · 2×2.05 mm gap | `L_target = 330.0 µH` → **`L_3D = 340.39 µH`** | 50 Hz line-cycle `P_core = 0.055 W` · `P_cu = 9.64 W` · `B_pk_est = 409 mT` (`99.7% B_sat` warning) |
| **800W LLC Concentric `P-S`** (`385V→12V, 139.4kHz`) | `PQ 40/40` · `80³` · `16:1` · 1×0.60 mm gap | `Lm = 107.19 µH` · `L_lk = 3.884 µH` · `k = 0.9815` (`recip = 0.0`) | Slot `H_max = 4.60 kA/m` · `P_core = 2.12 W` · `P_cu = 2.27 W` (`Pri 1.02 + Sec 1.26`) · Total `4.39 W` |
| **800W LLC Interleaved `P-S-P`** (`3C95 @ 100°C`) | `PQ 40/40` · `80³` · `16:1` · Pri Litz + Sec 4×foil | `Lm = 108.16 µH` · **`L_lk = 1.092 µH` (`-71.9%`)** · **`k = 0.9949`** (`recip = 0.0`) | Slot `H_max` **`2.32 kA/m` (`-49.6%`)** · `P_core = 2.27 W` · **`P_cu = 1.81 W` (`-20.3%`, `Pri 0.83 + Sec 0.98`)** · Total **`4.08 W`** |

![800W LLC Transformer PQ 40/40 Concentric vs Interleaved 3D Field and Loss Comparison](DC/assets/llc_transformer_3d_proof.png)

Start with Buck only, without the extra inputs required by PFC and LLC:

```sh
# Linux/macOS; on Windows use the appropriate Python path
.venv/bin/python -m pip install numpy scipy plotly
.venv/bin/python tools/run_magnetic_demo_cases.py --case buck --grid-n 80 \
  --buck-wfs /path/to/buck_pcmc_demo.wfs --buck-wfs-sha256 "$WFS_SHA256"
```

Supply the WFS separately. Use the project's native `buck_pcmc_demo --wfs-out <path>` and record the platform, revision, parameters and file SHA-256. Use `sha256sum` on Linux, `shasum -a 256` on macOS or PowerShell `Get-FileHash -Algorithm SHA256` on Windows. Replay does not need the electrical solver core. The Buck field, binding and HTML go into `build/buck_magnetic_case/`. A changed input, grid or design invalidates the previous result.

Without the WFS arguments, the runner uses `build/buck_pcmc_demo.wfs` if available, or tries a native executable. The public source archive does not supply `lib/libsim_ys_core.so` for Linux. Without a compatible core, replay a WFS instead of using the macOS executable on Linux. The complete Buck/PFC/LLC demo still requires the corresponding executables or WFS inputs, an LLC netlist, and Matplotlib.

If Scope is installed, open the same WFS and choose **Waveform Measurements → New Magnetic Analysis** to inspect interactively. HTML generation does not qualify the native Scope workflow.

> **Engineering Boundary**: The current 3D solver assumes a **linear isotropic permeability magnetostatic reference field**, making it highly effective for topology/winding ranking, fringing visualization, and quantitative loss trends; final saturation margin, measured leakage inductance, and thermal rise still require physical wound prototypes, LCR meter measurements, and bench thermal sign-off.

---

### Four Engineering Rules

1. **AI-First contracts, causal feedback & guardrails.** Declare operating scenarios, `locked_hardware` parameters, and hard/soft acceptance bounds in [`sim_spec.schema.json`](user_config/sim_spec.schema.json) (`sim_spec.v1`). Every run emits `.wfs` waveforms plus a compact `diagnosis.v1` report (`< 4 KB`, surfacing ordered trip/clamp events, assertion margins, solver trust, and `sim-ys diagnose --explain-failure` hot-node convergence hints). [`sim-ys-mcp`](mcp/sim_ys_mcp/README.md) exposes 8 guarded tools with `BudgetGuard` rollback on budget exhaustion.
2. **Hardware-faithful DSP timing & bounded C2000 host SIL.** Switching cycles follow physical controller-hardware staging (`PWM/PFM/PS SOC -> ADC S+H & delay -> ADCINT ISR (5 µs default) -> ZERO shadow load -> complementary RED/FED deadband -> PWL/MNA stage` plus `DAC + ramp -> COMP(LEB + 35 ns) -> XBAR CBC/OST`). [`mcu_adapters/`](DC/MCU_PERIPHERAL_SIL.md) provides host-only adapters for declared subsets of **C2000 F28004x and F280039C** (run `sim-ys preflight --device f280049c` first; arbitrary vendor SDK/HAL register headers are not compiled directly).
3. **Exact discrete $H(z)$ semantics & Open-Core isolation.** The sanitized binary kernel `libsim_ys_core` exports `102` opaque `sim_ys_*` / `wfs_writer_*` symbols covering `TR-BDF2`, sparse-LU `MNA-DAE`, `POP` periodic steady state, `.ckpt` snapshots, and energy/Zeno V&V checks (reproducible via `sim-ys vv`, see [V&V Benchmark](DC/VV_BENCHMARK.md)); peripherals, ABM/logic, control algorithms, MCU adapters, MCP, and Scope are open source.
4. **Software metrics and hardware sign-off remain distinct.** Passing builds, zero shoot-through, zero ISR overruns, dual-tolerance convergence (`--verify-convergence`), simulated Bode margins, and MCP PASS reports are **software/model-level evidence only**, never a substitute for bench measurements, thermal/EMI verification, or high-voltage isolation sign-off.

---

## 1. AI-First Architecture & Measured Showcase

```mermaid
flowchart TD
    A["sim_spec.v1 Contract<br/>(Scenarios + locked_hardware + Assertions)"] --> B["sim-ys-mcp (8 Tools + BudgetGuard)<br/>sim-ys run / tools/run_matrix.py"]
    C["User C99 Control / Bounded C2000 SIL<br/>02_user_controller.h / --ctrl-plugin"] --> D["DSP Peripheral Layer (peripherals/)<br/>EventTrace + FaultInject + Virtual FRA Probe"]
    E["Declarative MNA Netlists / 03_user_plant.c<br/>template_mna / Boost / LLC / DAB + ABM"] --> F["Open-Core Kernel libsim_ys_core<br/>TR-BDF2 / POP / Sparse LU / .ckpt / Energy+Zeno V&V"]
    B --> D
    D --> F
    F --> G["diagnosis.v1 (&lt;4 KB Causal Report)<br/>+ Single-File .wfs + 240-pt Virtual FRA"]
    G --> H{"AI Auto-Tuning & Dual-Tolerance Replay<br/>(--auto-design 3P3Z & --verify-convergence)"}
    H -->|FAIL| B
    H -->|PASS| I["compare_bench.py + Offline Sign-Off HTML<br/>Unified Workbench (sim-ys workbench) & Scope (sim-ys scope)"]
```

### Measured Example: `48 V -> 12 V` Synchronous Buck VMC (`100 kHz`, `5 µs` ISR, `50 ns` Deadband, `4 Ω -> 2 Ω` Load Step)

Verified end-to-end with [`user_config/projects/demo_buck_48v12v/`](user_config/projects/demo_buck_48v12v) and [`tools/ai_tuning_demo.py`](tools/ai_tuning_demo.py) across baseline `2P2Z` failure diagnosis, 240-pt Virtual FRA, autonomous `3P3Z` synthesis, multi-scenario switching re-verification, and offline HTML review:

| Case | Steady `Vout` Mean / Ripple `p2p` | Startup Peak `Vout` / `IL_peak` | Crossover `Fc` | Phase Margin `PM` | Gain Margin `GM` | `Ms / Mt` | FRA Runtime (14 cores) & Checks |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Open-Loop** (`open-loop`) | `11.913 V` / `107.7 mV` | `12.01 V` / `9.669 A` | — | — | — | — | `shoot_through=0`, `overruns=0`, `ost=0` |
| **Baseline `2P2Z` Closed-Loop** | `11.994 V` / `102.8 mV` | `12.32 V` / `9.895 A` | `3431.11 Hz` | `38.51°` | `16.67 dB` | `1.736 / 1.529` | `REVIEW_PM`; **240 pts** (`90.08 pts/dec`) in `5.677 s`, `0` warnings |
| **Auto-Tuned `3P3Z` Closed-Loop** | `11.994 V` / `102.7 mV` | `12.16 V` / `9.119 A` | **`5002.89 Hz`** | **`54.93°`** | **`7.31 dB`** | `1.802 / 1.280` | **`PASS`**; **240 pts** in `5.598 s`, `shoot_through=0`, `overruns=0`, `ost=0` |

![Buck VMC Open-Loop vs Baseline 2P2Z vs Auto-Tuned 3P3Z Time-Domain Waveforms with 50 ns Deadband Zoom](DC/assets/buck_vmc_waveforms.png)

![Buck VMC Native 240-Point Virtual FRA Bode Comparison Before vs After Auto-Design](DC/assets/buck_vmc_bode.png)

---

## 2. Capability Matrix (`v0.3.2`)

| Module | Capabilities | Location / Entry Point |
| :--- | :--- | :--- |
| **AI-First Contracts & Causal `Physics Eye`** | `sim_spec.v1` schema checks (`locked_hardware`, hard/soft assertions), `run_matrix.py` concurrent scenario runner (supporting `user_config`, `mna_demo`, `ucc28180_c`), `diagnose_run.py` + `physics_eye.py` `< 4 KB` `diagnosis.v1` JSON, `--verify-convergence`, and `DspEventTrace` | [`user_config/sim_spec.schema.json`](user_config/sim_spec.schema.json), [`tools/schemas/diagnosis.schema.json`](tools/schemas/diagnosis.schema.json), [`tools/physics_eye.py`](tools/physics_eye.py), [`tools/run_matrix.py`](tools/run_matrix.py), [`peripherals/dsp_event_trace.h`](peripherals/dsp_event_trace.h) |
| **Native MCP Server, Preflight & Guardrails** | 8 stdio JSON-RPC tools (`sim_validate`, `sim_run`, `sim_run_matrix`, `sim_fra`, `sim_inspect_window`, `sim_compare`, `sim_pack_review`, `sim_compare_bench`), `physical_preflight`, Poka-Yoke diagnostics & `BudgetGuard` / `Doom-Loop Guard` | [`mcp/sim_ys_mcp/`](mcp/sim_ys_mcp/README.md), [`tools/ai_tuning_demo.py`](tools/ai_tuning_demo.py) |
| **Unified Workbench & Scope (with Companion Mode)** | Converged desktop entrypoints: `sim-ys workbench` (modeling/review/TI demos) + `sim-ys scope` (A/B cursors `Δt, 1/Δt, Δy`, RMS/AVG/P2P/THD/FFT, bench CSV overlay & `--companion` live sign-off view) | [`tools/open_workbench.py`](tools/open_workbench.py), [`tools/open_scope.py`](tools/open_scope.py), [`tools/compare_bench.py`](tools/compare_bench.py), `scope/` |
| **3D Magnetics & Dual-3D Scope A/B** | OpenMagnetics/MAS 7-family cores + STEP; `128³` zero-aliasing `2n-FFT` + distributed gaps; partitioned 3D-iGSE core loss, 50 Hz PFC line integration, Litz/Dowell AC copper loss, two-winding coupling & Scope `MagneticDock` freeze A/B compare | [`tools/magnetic_grid.py`](tools/magnetic_grid.py), [`tools/magnetic_design.py`](tools/magnetic_design.py), [`tools/magnetic_loss.py`](tools/magnetic_loss.py), [`tools/run_magnetic_demo_cases.py`](tools/run_magnetic_demo_cases.py), [`scope/waveform_scope/magnetic_view.py`](scope/waveform_scope/magnetic_view.py) |
| **Bounded C2000 Host SIL & Fault Injection** | Host-side adapters for declared F28004x and F280039C peripheral subsets (verify coverage via `sim-ys preflight --device f280049c`); injectable ISR jitter, stuck ADC, and dropped PWM pulses | [`DC/MCU_PERIPHERAL_SIL.md`](DC/MCU_PERIPHERAL_SIL.md), [`mcu_adapters/c2000_f28004x/`](mcu_adapters/c2000_f28004x/README.md), [`peripherals/dsp_fault_inject.h`](peripherals/dsp_fault_inject.h) |
| **Zero-ODE Declarative MNA, SIL Plugins & SVG** | Edit circuits in JSON without writing C ODEs: `user_config/template_mna/` + `bin/mna_netlist_runner` (supports `--ctrl-plugin`, `voltage_pi`, `voltage_pfm_pi`, `voltage_ps_pi`) and declarative SVG schematic rendering | [`user_config/template_mna/`](user_config/template_mna/README.md), [`peripherals/dsp_circuit_bridge.h`](peripherals/dsp_circuit_bridge.h), [`tools/render_mna_svg.py`](tools/render_mna_svg.py) |
| **Open-Core Numerical Kernel & V&V Baseline** | `102` exported `sim_ys_*`/`wfs_writer_*` symbols (`sim_ys_version_string() == "0.3.2"`): stiff `TR-BDF2`, sparse-LU `MNA-DAE`, **POP** periodic steady-state, `.ckpt` snapshots, energy/Zeno V&V & reproducible `sim-ys vv` benchmarks | [`DC/VV_BENCHMARK.md`](DC/VV_BENCHMARK.md), `lib/`, `include/sim_ys/`, `python/sim_ys/` |
| **Chip-Agnostic DSP Peripherals** | TI C2000 / STM32G474 compatible `PWM` / `PFM` / `Phase-Shift`, `ZERO` shadow loads, `RED/FED` deadband, `16`-channel ADC SOC/EOC, `DAC + slope`, `COMP + LEB`, `XBAR CBC/OST`, `DspWarmCheckpoint` | [`peripherals/`](peripherals/dsp_subsystem.h), [`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) |
| **240-pt Virtual FRA & Exact $H(z)$** | Zero-`malloc` C99 `3x3` quadrature demodulator, auto back-off, phase unwrap, `Fc/PM/GM/Ms/Mt`, controller de-embedding & `3P3Z` C99 codegen; exact `SimDiscreteTf` | [`tools/fra_sweep.py`](tools/fra_sweep.py), `control/`, `power_control_tools/` |
| **Unified CLI, Config Migration & Convergence Diagnostics** | `pyproject.toml` installs `sim-ys` with zero `PYTHONPATH`; `sim-ys preflight` audits environment/tolerances/MCU SIL, `sim-ys migrate` converts legacy/MNA/demo configs to `sim_spec.v1`, `sim-ys diagnose --explain-failure` pinpoints hot nodes on solver failure | [`pyproject.toml`](pyproject.toml), [`tools/agent_preflight.py`](tools/agent_preflight.py), [`tools/migrate_config.py`](tools/migrate_config.py) |
| **Continuous ABM / Logic & Examples** | Op-amps, OTAs, hysteresis comparators, ZCDs, `TABLE/FREQ` convolution, digital logic primitives, Step-by-Step template, UCC28180 PFC, and B2 `--ctrl-plugin` | [`devices/`](devices/abm/abm_blocks.c), [`DC/ANALOG_ABM.md`](DC/ANALOG_ABM.md), [`user_config/projects/ucc28180_082511/`](user_config/projects/ucc28180_082511) |

---

## 3. Open-Core Architecture, Platforms & Licensing

| Platform | Status | How to Obtain & Run |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | **Clone & run out of the box** | Pre-built sanitized `lib/libsim_ys_core.dylib`, `lib/libsim_ys_abm.a`, and `bin/*` (including `mna_netlist_runner`) are bundled in the repo |
| **Windows 11 x64 (`x86_64`)** | **Clone & run out of the box (and Release zip)** | Pre-built MSVC `lib/sim_ys_core.dll`, `lib/sim_ys_core.lib`, `lib/sim_ys_abm.lib`, and `bin/*.exe` are bundled in the repo (also in [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases)) |

> **Licensing & Enterprise Evaluation ([LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md))**:
> - **Free (no prior approval required)**: personal study, academic research, university teaching, and **internal technical evaluation, feasibility prototyping (PoC), and accuracy benchmarking by enterprise engineers** (outside commercial product delivery or production toolchains);
> - **Commercial authorization**: commercial product development/delivery, production enterprise toolchains/CI, paid SaaS/consulting deliverables, or commercial redistribution require prior written authorization from the author;
> - **No reverse engineering**: reverse engineering, decompilation, or ABI bypassing of `sim_ys_core` is strictly prohibited.
>
> <details>
> <summary>Commercial Authorization & Enterprise Support Contact Template</summary>
>
> Send to `maileyang@qq.com` (or WeChat `maileyang`):
> - Organization / Team:
> - Target topologies & use case (e.g. Buck/LLC/DAB/PFC simulation, C2000 SIL, custom integration):
> - Seat count & deployment mode (workstation / internal CI):
> - Target timeline & summary:
>
> </details>

---

## 4. Environment Setup

See [**Setup & Troubleshooting Guide (`DC/SETUP_GUIDE.md`)**](DC/SETUP_GUIDE.md) for full details.

### macOS Apple Silicon (`arm64`)

Requires **Python >= 3.10** (note: macOS system `/usr/bin/python3` is 3.9 and lacks `PySide6`/`scipy`; install 3.12 via `brew install python@3.12` if needed):

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# Create .venv, install dependencies + editable sim-ys CLI, clear quarantine attributes, and run self-check
./setup_env.sh
```

<details>
<summary>Manual equivalent commands (without setup_env.sh)</summary>

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install --no-build-isolation --no-deps -e .
xattr -dr com.apple.quarantine lib bin
```

</details>

### Windows 11 x64

```powershell
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS
# Prebuilt sim_ys_core.dll / sim_ys_core.lib / sim_ys_abm.lib and bin/*.exe are bundled in the repo
# Initialize Python >= 3.10 environment and install sim-ys CLI
.\setup_env.ps1
```

---

## 5. Quick Start: From AI-First Loop to Scope Review

### 5.1 Route A: Preflight, V&V, AI-First `sim_spec` Matrix & MCP (Recommended Start)

```sh
# 1) Audit environment, core ABI, config tolerances, and run V&V benchmarks (no PYTHONPATH needed)
.venv/bin/sim-ys preflight --spec user_config/projects/demo_buck_48v12v/sim_spec.json
.venv/bin/sim-ys vv

# 2) Execute concurrent scenario matrices & emit compact diagnosis.v1 (with dual-tolerance check)
.venv/bin/sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --verify-convergence
.venv/bin/sim-ys run user_config/template_mna/sim_spec.json --verify-convergence

# 3) Run end-to-end autonomous MCP Buck VMC tuning demo -> tuned 3P3Z + HTML sign-off report
.venv/bin/python tools/ai_tuning_demo.py

# 4) Launch the local stdio MCP server for Claude Code / Codex / Cursor / Antigravity
.venv/bin/sim-ys mcp
```

### 5.2 Route B: Declarative MNA Topologies (Zero Custom ODEs) & SVG Preview

```sh
# 1) Run the starter template or Boost / LLC / DAB netlists without authoring C ODEs
.venv/bin/sim-ys run user_config/template_mna/netlist.json --wfs-out starter_buck_mna.wfs
.venv/bin/sim-ys run configs/boost_mna_netlist.json --wfs-out boost_mna.wfs
.venv/bin/sim-ys run configs/llc_mna_netlist.json   --wfs-out llc_mna.wfs
.venv/bin/sim-ys run configs/dab_mna_netlist.json   --wfs-out dab_mna.wfs

# 2) Render SVG schematic preview and open waveforms in Scope
.venv/bin/python tools/render_mna_svg.py --netlist configs/boost_mna_netlist.json --out boost_topology.svg
.venv/bin/sim-ys scope boost_mna.wfs
```

### 5.3 Route C: Bounded C2000 Host SIL Replay & Fault Injection

```sh
# 1) Check declared peripheral subset coverage first
.venv/bin/sim-ys preflight --device f280049c --require pwm_basic --require adc_basic
# 2) See DC/MCU_PERIPHERAL_SIL.md and examples/f28004x_buck_sil/ for bounded host replay,
#    or peripherals/dsp_fault_inject.h to inject ISR jitter, stuck ADC, or dropped PWM pulses.
```

### 5.4 Route D: Prebuilt Runners, Config Migration, Workbench & Scope

```sh
# 1) Run precompiled Buck VMC / UCC28180 PFC demos + headless check
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs
./bin/ucc28180_pfc ucc_demo.wfs 0.01 50
.venv/bin/sim-ys analyze --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 2) Convert legacy 01_sim_config.json / MNA netlist / demo.json into sim_spec.v1
.venv/bin/sim-ys migrate configs/boost_mna_netlist.json --out boost_spec.json

# 3) Launch Workbench or Scope (add --companion for live AI sign-off view)
.venv/bin/sim-ys workbench --open
.venv/bin/sim-ys scope --companion
```

### 5.5 Route E: B2 External Control Plugin (`--ctrl-plugin`) & CMake Full Rebuild

```sh
# Compile only your control shared library and attach it to buck_vmc_sim or mna_netlist_runner
cc -O3 -std=c99 -fvisibility=hidden -shared -Iinclude examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
./bin/mna_netlist_runner --netlist user_config/template_mna/netlist.json --ctrl-plugin ./sample_plugin.dylib --wfs-out plugin.wfs

# Or rebuild all open-shell binaries via CMake linking lib/sim_ys_core (macOS / Linux / Windows)
cmake -S . -B build_out -DCMAKE_BUILD_TYPE=Release
cmake --build build_out --parallel
```

---

## 6. Repository Layout

```text
PWR_SIM_YS/
├── pyproject.toml            # Python packaging & unified sim-ys CLI entrypoint
├── mcp/sim_ys_mcp/           # 8-tool local stdio MCP server, locked_hardware guard & BudgetGuard rollback
├── user_config/              # sim_spec.schema.json, template_mna/, template_step_by_step/, demo_buck_48v12v & ucc28180_082511
├── mcu_adapters/             # Bounded C2000 F28004x / F280039C host SIL adapters & coverage manifest
├── include/sim_ys/           # Public Open-Core C ABI headers (102 exported symbols)
├── peripherals/              # Chip-agnostic DSP peripherals (PWM/PFM/PS/ADC/DAC/COMP/XBAR/FRA/EventTrace/FaultInject/CircuitBridge)
├── devices/                  # C99 MOSFET/diode power primitives, analog comparators/ZCD/ABM & digital logic
├── control/                  # C99 filters, compensators (exact H(z) SimDiscreteTf), Clarke/Park/PLL
├── power_control_tools/      # Controller synthesis, phase unwrap, Fc/PM/GM/Ms/Mt, de-embedding & auto-design
├── topologies/               # Buck VMC / Buck PCMC / LLC half-bridge & Boost/LLC/DAB MNA specs
├── demo/ti_digitalpower_sdk/ # 15 runnable public reference demos & 28 preset scenarios
├── scope/                    # PySide6 + PyQtGraph + VTK Scope (time/Bode/cursors/FFT/CSV overlay/3D MagneticDock A/B/Companion)
├── python/sim_ys/            # Python ctypes bindings & unified sim-ys CLI
├── tools/                    # agent_preflight / vv_benchmark / run_matrix / diagnose_run / fra_sweep / magnetic_* / run_magnetic_demo_cases / open_scope
├── examples/ & configs/      # F28004x Buck SIL, mna_netlist_runner, B2 plugin, Boost/LLC/DAB MNA netlists & ABM examples
├── DC/                       # Setup guide, V&V baseline, ABM/logic manuals, UCC28180 manual & measured showcase assets
├── lib/ & bin/               # Sanitized sim_ys_core dual-platform binaries (macOS arm64 + Win11 x64)
├── setup_env.sh / .ps1       # One-click Python environment setup for macOS and Windows
└── CMakeLists.txt            # Open-shell CMake build configuration
```

---

## 7. Documentation

- To integrate existing firmware, give your Agent the local firmware directory, target project, and active build configuration. [Step 0 for existing firmware](DC/USER_CONFIG_MANUAL.md#step-0-从现有固件接入) · [Copyable Agent prompt](user_config/AGENT_PROMPT_TEMPLATE.md)
- [Reproducible V&V Accuracy & Runtime Baseline (`DC/VV_BENCHMARK.md`)](DC/VV_BENCHMARK.md)
- [Runnable TI reference simulations (`DC/TI_REFERENCE_DEMOS.md`)](DC/TI_REFERENCE_DEMOS.md)
- [Zero-ODE MNA Starter Template (`user_config/template_mna/README.md`)](user_config/template_mna/README.md)
- [MCP Server Setup & 8-Tool Reference (`mcp/sim_ys_mcp/README.md`)](mcp/sim_ys_mcp/README.md)
- [MCU Peripheral SIL Scope (`DC/MCU_PERIPHERAL_SIL.md`)](DC/MCU_PERIPHERAL_SIL.md) · [F28004x Adapter (`mcu_adapters/c2000_f28004x/README.md`)](mcu_adapters/c2000_f28004x/README.md)
- [`sim_spec.v1` JSON Schema](user_config/sim_spec.schema.json) · [`diagnosis.v1` JSON Schema](tools/schemas/diagnosis.schema.json)
- [Setup & Troubleshooting (`DC/SETUP_GUIDE.md`)](DC/SETUP_GUIDE.md) · [Step 1–4 Manual (`DC/USER_CONFIG_MANUAL.md`)](DC/USER_CONFIG_MANUAL.md)
- [Step-by-Step Analog Modeling (`DC/ANALOG_AGENT_STEP_BY_STEP.md`)](DC/ANALOG_AGENT_STEP_BY_STEP.md) · [ABM (`DC/ANALOG_ABM.md`)](DC/ANALOG_ABM.md) · [Logic (`DC/LOGIC_DEVICES.md`)](DC/LOGIC_DEVICES.md) · [Analog Interfaces (`DC/ANALOG_DEVICE_INTERFACES.md`)](DC/ANALOG_DEVICE_INTERFACES.md) · [ABM Signal Blocks (`DC/ABM_SIGNAL_INTERFACES.md`)](DC/ABM_SIGNAL_INTERFACES.md)
- [SIMPLIS Netlist to Modifiable C Circuit: UCC28180 PFC (`DC/SIMPLIS_TO_C_UCC28180.md`)](DC/SIMPLIS_TO_C_UCC28180.md)
- [AI Agent Decision Tree & Rules (`AGENTS.md`)](AGENTS.md) · [Peripheral Modeling Guide (`DC/AGENT_WORKFLOW_GUIDE.md`)](DC/AGENT_WORKFLOW_GUIDE.md)
- [Open-Shell License (`LICENSE`)](LICENSE) · [Core Binary License (`CORE_BINARY_LICENSE.md`)](CORE_BINARY_LICENSE.md)

---

## 8. Verification Scope & Engineering Boundaries

- **Verified**:
  - All 4 Open-Core security and isolation gates pass (102-symbol allowlist, sanitized binaries, zero core solver sources in archive, isolated consumer `pip install` + `sim-ys` CLI + `public_CMakeLists.txt` + all 28 public TI reference scenarios);
  - Reproducible V&V benchmark (`sim-ys vv`) verifies TR-BDF2 energy conservation (`0.0029%` RLC / `0.1015%` Buck), Buck VMC/PCMC regulation and 50 ns deadband, MNA Boost dual-tolerance drift (`0.03 mV`), LLC/DAB, and Virtual FRA;
  - All 44 magnetic regression tests (`test_magnetic_*.py`) pass alongside verified Buck (`PQ 35/35`), PFC (`E 65/32/27`), and 800W LLC (`PQ 40/40` concentric vs interleaved, zero reciprocity error) demo cases.
- **Explicit Boundaries**:
  - Models assume declared lumped circuit parameters (plus explicit `Coss`/`Ron`/ESR), and 3D magnetics use a **linear isotropic permeability magnetostatic reference field**; **simulation PASS does not certify physical PCB/magnetic prototype layout, LCR leakage, nonlinear saturation, thermal margins, EMI/EMC, or high-voltage isolation**;
  - Use `user_config/template_mna/` for zero-ODE JSON topologies and `user_config/template_step_by_step/` for custom C state-space models.

---

## 9. Author & Contact

**Author: 杨帅 (Yang Shuai)**

Power Electronics · Digital Power · Embedded Control · Control Algorithms

- **GitHub**: [`yangshuai2022-star`](https://github.com/yangshuai2022-star)
- **Companion Open-Source Project**: [`power-design-toolkit`](https://github.com/yangshuai2022-star/power-design-toolkit) (Power Stage Designer, LLC/PFC/DAB modeling, magnetics catalog & digital control toolbox)
- **Email**: `maileyang@qq.com`
- **WeChat**: `maileyang`
- **Technical Blog / WeChat Official Account**: **开关电源仿真与实用设计** (*Switching Power Supply Simulation & Practical Design*)

![WeChat Official Account & Contact QR Code](DC/assets/wechat_official_account.jpg)

> When filing issues or requesting support, include OS, Python version, topology/config (`sim_spec.json` or `01_sim_config.json`), expected vs actual behavior, and Scope screenshots. For **commercial licensing or custom integration**, please contact the author directly via Email or WeChat.

---

## 10. Licensing

- Open-shell source code: [`LICENSE`](LICENSE)
- Precompiled `sim_ys_core` binary kernel: [`CORE_BINARY_LICENSE.md`](CORE_BINARY_LICENSE.md)
