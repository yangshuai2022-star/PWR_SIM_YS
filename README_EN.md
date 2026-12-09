# PWR_SIM_YS

[简体中文](README.md) | **English**

> **AI-First Switching Power Supply & Digital Control Verification Engine (AI-First CAE · Release `v0.3.2`)**

Unlike commercial GUI simulators built for human mouse clicks (PLECS / SIMPLIS / LTspice / Simulink), **PWR_SIM_YS** is engineered from the ground up as an **AI-Agent-native CAE kernel**: **text-contract driven (`sim_spec.v1`) + pure-C99 millisecond headless execution + causal structured `diagnosis.v1` JSON (`< 4 KB`) + 8-tool local `sim-ys-mcp` server + hardware-faithful DSP & F28004x SIL adapters**. Engineers lock the topology, hardware bounds, and acceptance redlines; AI iterates on C99 control laws, runs concurrent scenario matrices and 240-pt Virtual FRA, diagnoses root causes, and delivers signed HTML + `.wfs` evidence for human Scope review.

![Python](https://img.shields.io/badge/Python-%3E%3D3.10-blue)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon%20arm64-black)
![Windows](https://img.shields.io/badge/Windows%2011-x64%20(Ready)-0078D6)
[![GitHub Release](https://img.shields.io/github/v/release/yangshuai2022-star/PWR_SIM_YS)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-orange)

TR-BDF2 Stiff ODE · POP Steady-State · Sparse LU · MNA-DAE Netlists · Energy & Zeno V&V · Continuous ABM & Logic · DSP EventTrace & Fault Injection · C2000 F28004x SIL · 240-pt Virtual FRA · Exact H(z) & C99 · 8-Tool `sim-ys-mcp` · macOS arm64 + Windows 11 x64

**PWR_SIM_YS** is the Open-Core switching-level digital-control co-simulation workspace developed by **Yang Shuai (杨帅)**, author of [**power-design-toolkit**](https://github.com/yangshuai2022-star/power-design-toolkit).

## Runnable reference simulations in this update

The public repository includes **15 demos and 28 preset scenarios** covering synchronous and coupled multiphase Buck, LLC and CLLLC, DAB with SPS and EPS, series-resonant DAB, phase-shift full bridge, two-stage OBC, Vienna, T-type and ANPC converters, an LCL grid inverter, solar MPPT and bidirectional battery formation. Switching demos build a local runner against the public `sim_ys_core` ABI. Each run saves a fresh WFS and a `report.json` with measured metrics and acceptance checks. [Demo catalog and requirements](DC/TI_REFERENCE_DEMOS.md)

The SIM_YS C99 shell provides PI/PIF, PR, discrete compensators, digital filters and PLLs. Models connect PWM/PFM/phase shift, ADC sampling, controller updates and PWM loading to the power stage. Each demo links to its TI design and documents which specifications and control ideas it uses, alongside the assumptions made in its independent implementation. [SIM_YS control library](control/) · [DSP peripherals](peripherals/) · [TI DigitalPower SDK](https://www.ti.com/tool/C2000WARE-DIGITALPOWER-SDK) · [TI C2000 Digital Control Library](https://www.ti.com/tool/C2000-DIGITAL-CONTROL-LIBRARY)

```sh
python -m tools.ti_reference_demo list
python -m tools.ti_reference_demo run tidm_02022_multiphase_buck --scenario load_step
python -m tools.ti_reference_demo verify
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

### Four Engineering Rules

1. **AI-First contracts, causal feedback & guardrails.** Declare operating scenarios, `locked_hardware` parameters, and hard/soft acceptance bounds in [`sim_spec.schema.json`](user_config/sim_spec.schema.json) (`sim_spec.v1`). Every run emits `.wfs` waveforms plus a compact `diagnosis.v1` report (`< 4 KB`, surfacing ordered trip/clamp events, assertion margins, and solver trust). [`sim-ys-mcp`](mcp/sim_ys_mcp/README.md) exposes 8 guarded tools with `BudgetGuard` rollback on budget exhaustion.
2. **Hardware-faithful DSP timing & C2000 F28004x host SIL.** Switching cycles follow physical controller-hardware staging (`PWM/PFM/PS SOC -> ADC S+H & delay -> ADCINT ISR (5 µs default) -> ZERO shadow load -> complementary RED/FED deadband -> PWL/MNA stage` plus `DAC + ramp -> COMP(LEB + 35 ns) -> XBAR CBC/OST`), paired with zero-`malloc` `DspEventTrace` ([`dsp_event_trace.h`](peripherals/dsp_event_trace.h)), fault injection ([`dsp_fault_inject.h`](peripherals/dsp_fault_inject.h)), and the [F28004x DriverLib/shadow-register adapter](mcu_adapters/c2000_f28004x/README.md).
3. **Exact discrete $H(z)$ semantics & Open-Core isolation.** The sanitized binary kernel `libsim_ys_core` exports `102` opaque `sim_ys_*` / `wfs_writer_*` symbols covering `TR-BDF2`, sparse-LU `MNA-DAE`, `POP` periodic steady state, `.ckpt` snapshots, and energy/Zeno V&V checks; peripherals, ABM/logic, control algorithms, F28004x SIL, MCP, and Scope are open source, enforcing `fs_hz == f_sw_hz`.
4. **Software metrics and hardware sign-off remain distinct.** Passing builds, zero shoot-through, zero ISR overruns, dual-tolerance convergence (`--verify-convergence`), simulated Bode margins, and MCP PASS reports are **software/model-level evidence only**, never a substitute for bench measurements, thermal/EMI verification, or high-voltage isolation sign-off.

---

## 1. AI-First Architecture & Measured Showcase

```mermaid
flowchart TD
    A["sim_spec.v1 Contract<br/>(Scenarios + locked_hardware + Assertions)"] --> B["sim-ys-mcp (8 Tools + BudgetGuard)<br/>tools/run_matrix.py Parallel Runner"]
    C["User C99 Control / F28004x SIL<br/>02_user_controller.h / DriverLib Shim"] --> D["DSP Peripheral Layer (peripherals/)<br/>EventTrace + FaultInject + Virtual FRA Probe"]
    E["Declarative MNA Netlists / 03_user_plant.c<br/>Buck / Boost / LLC / DAB + ABM"] --> F["Open-Core Kernel libsim_ys_core (102 ABI)<br/>TR-BDF2 / POP / Sparse LU / .ckpt / Energy+Zeno V&V"]
    B --> D
    D --> F
    F --> G["diagnosis.v1 (&lt;4 KB Causal Report)<br/>+ Single-File .wfs + 240-pt Virtual FRA"]
    G --> H{"AI Auto-Tuning & Dual-Tolerance Replay<br/>(--auto-design 3P3Z & --verify-convergence)"}
    H -->|FAIL| B
    H -->|PASS| I["compare_bench.py + sim_pack_review HTML<br/>Unified Desktop Scope (Cursors / FFT / THD / CSV Overlay)"]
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
| **AI-First Contracts & Causal `Physics Eye`** | `sim_spec.v1` schema checks (`locked_hardware`, hard/soft assertions), `run_matrix.py` concurrent scenario runner, `diagnose_run.py` + `physics_eye.py` `< 4 KB` `diagnosis.v1` JSON, `--verify-convergence`, and `DspEventTrace` | [`user_config/sim_spec.schema.json`](user_config/sim_spec.schema.json), [`tools/schemas/diagnosis.schema.json`](tools/schemas/diagnosis.schema.json), [`tools/physics_eye.py`](tools/physics_eye.py), [`tools/run_matrix.py`](tools/run_matrix.py), [`peripherals/dsp_event_trace.h`](peripherals/dsp_event_trace.h) |
| **Native MCP Server, Preflight & Guardrails** | 8 stdio JSON-RPC tools (`sim_validate`, `sim_run`, `sim_run_matrix`, `sim_fra`, `sim_inspect_window`, `sim_compare`, `sim_pack_review`, `sim_compare_bench`), `physical_preflight`, Poka-Yoke diagnostics & `BudgetGuard` / `Doom-Loop Guard` | [`mcp/sim_ys_mcp/`](mcp/sim_ys_mcp/README.md), [`tools/ai_tuning_demo.py`](tools/ai_tuning_demo.py) |
| **De-IDE AI Companion & Enhanced Scope UI** | Zero-config human sign-off companion (auto-discovers netlists/projects, topology SVG preview + Scope launcher); Scope adds A/B cursors (`Δt, 1/Δt, Δy`), RMS/AVG/P2P/THD/FFT, bench overlay & jump-to-anomaly window | [`tools/open_companion.py`](tools/open_companion.py), [`tools/compare_bench.py`](tools/compare_bench.py), `scope/`, [`tools/open_scope.py`](tools/open_scope.py) |
| **C2000 F28004x SIL & Fault Injection** | Host-side replay of unmodified F28004x ePWM/ADC/CMPSS/XBAR DriverLib & bit-field shadows (zero delta vs native DSP); injectable ISR jitter, stuck ADC, and dropped PWM pulses | [`mcu_adapters/c2000_f28004x/`](mcu_adapters/c2000_f28004x/README.md), [`examples/f28004x_buck_sil/`](examples/f28004x_buck_sil/), [`peripherals/dsp_fault_inject.h`](peripherals/dsp_fault_inject.h) |
| **Declarative MNA Topologies & SVG** | Zero-custom-ODE execution for Buck / Boost / LLC / DAB netlists via `bin/mna_netlist_runner` plus declarative SVG schematic rendering (accepting both `--netlist` and positional args) | [`peripherals/dsp_circuit_bridge.h`](peripherals/dsp_circuit_bridge.h), [`tools/render_mna_svg.py`](tools/render_mna_svg.py), [`configs/`](configs/), [`topologies/`](topologies/) |
| **Open-Core Numerical Kernel** | `102` exported `sim_ys_*`/`wfs_writer_*` symbols (`sim_ys_version_string() == "0.3.2"`): stiff `TR-BDF2`, sparse-LU `MNA-DAE`, **POP** periodic steady-state, `.ckpt` snapshots, energy/Zeno V&V & Windows UTF-8 `.wfs` atomic overwrite (`MoveFileExW`) | `lib/`, `include/sim_ys/`, `python/sim_ys/` |
| **Chip-Agnostic DSP Peripherals** | TI C2000 / STM32G474 compatible `PWM` / `PFM` / `Phase-Shift`, `ZERO` shadow loads, `RED/FED` deadband, `16`-channel ADC SOC/EOC, `DAC + slope`, `COMP + LEB`, `XBAR CBC/OST`, `DspWarmCheckpoint` | [`peripherals/`](peripherals/dsp_subsystem.h), [`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) |
| **240-pt Virtual FRA & Exact $H(z)$** | Zero-`malloc` C99 `3x3` quadrature demodulator, auto back-off, phase unwrap, `Fc/PM/GM/Ms/Mt`, controller de-embedding & `3P3Z` C99 codegen; exact `SimDiscreteTf` | [`tools/fra_sweep.py`](tools/fra_sweep.py), `control/`, `power_control_tools/` |
| **Bench CSV Comparison & Scope UI** | `compare_bench.py` time/Bode CSV alignment against lab data; Scope adds A/B cursors (`Δt, 1/Δt, Δy`), RMS/AVG/P2P/THD/FFT, bench overlay & jump-to-anomaly window | [`tools/compare_bench.py`](tools/compare_bench.py), `scope/`, [`tools/open_scope.py`](tools/open_scope.py) |
| **Continuous ABM / Logic & Examples** | Op-amps, OTAs, hysteresis comparators, ZCDs, `TABLE/FREQ` convolution, digital logic primitives, Step-by-Step template, UCC28180 PFC, and B2 `--ctrl-plugin` | [`devices/`](devices/abm/abm_blocks.c), [`DC/ANALOG_ABM.md`](DC/ANALOG_ABM.md), [`user_config/projects/ucc28180_082511/`](user_config/projects/ucc28180_082511) |

---

## 3. Open-Core Architecture, Platforms & Licensing

| Platform | Status | How to Obtain & Run |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | **Clone & run out of the box** | Pre-built sanitized `lib/libsim_ys_core.dylib`, `lib/libsim_ys_abm.a`, and `bin/*` (including `mna_netlist_runner`) are bundled in the repo |
| **Windows 11 x64 (`x86_64`)** | **Clone & run out of the box (and Release zip)** | Pre-built MSVC `lib/sim_ys_core.dll`, `lib/sim_ys_core.lib`, `lib/sim_ys_abm.lib`, and `bin/*.exe` are bundled in the repo (also in [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases)) |

> **Licensing ([LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md))**:
> - Free for personal learning, academic research, and non-commercial technical evaluation;
> - **Any commercial use or commercial redistribution requires prior written notification and authorization from the author** (see Contact below);
> - Reverse engineering, decompilation, or ABI bypassing of the `sim_ys_core` binary kernel is strictly prohibited.

---

## 4. Environment Setup

See [**Setup & Troubleshooting Guide (`DC/SETUP_GUIDE.md`)**](DC/SETUP_GUIDE.md) for full details.

### macOS Apple Silicon (`arm64`)

Requires **Python >= 3.10** (note: macOS system `/usr/bin/python3` is 3.9 and lacks `PySide6`/`scipy`; install 3.12 via `brew install python@3.12` if needed):

```sh
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
cd PWR_SIM_YS

# Create .venv, install numpy/scipy/PySide6/pyqtgraph, clear macOS quarantine attributes, and run smoke self-test
./setup_env.sh
```

<details>
<summary>Manual equivalent commands (without setup_env.sh)</summary>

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
# Prebuilt sim_ys_core.dll / sim_ys_core.lib / sim_ys_abm.lib and bin/*.exe are bundled in the repo (also available under Releases)
# Initialize Python >= 3.10 environment (install Visual Studio / Build Tools if compiling custom 03_user_plant.c)
.\setup_env.ps1
```

---

## 5. Quick Start: From AI-First Loop to Scope Review

### 5.1 Route A: AI-First `sim_spec` Matrix, `sim-ys-mcp` & Autonomous Buck Tuning

```sh
# 1) Validate sim_spec.v1 contracts for demo_buck_48v12v and ucc28180_082511
.venv/bin/python tools/validate_sim_spec.py user_config/projects/demo_buck_48v12v/sim_spec.json
.venv/bin/python tools/validate_sim_spec.py user_config/projects/ucc28180_082511/sim_spec.json

# 2) Execute the concurrent scenario matrix & emit compact diagnosis.v1 (with dual-tolerance check)
PYTHONPATH=.:scope .venv/bin/python tools/run_matrix.py   --spec user_config/projects/demo_buck_48v12v/sim_spec.json   --verify-convergence

# 3) Run the end-to-end autonomous MCP Buck VMC tuning demo -> tuned 3P3Z + HTML sign-off report
PYTHONPATH=.:scope .venv/bin/python tools/ai_tuning_demo.py

# 4) Launch the local stdio MCP server for Claude Code / Codex / Cursor / Antigravity (see mcp/sim_ys_mcp/README.md)
PYTHONPATH=. .venv/bin/python -m mcp.sim_ys_mcp.server
```

### 5.2 Route B: Declarative MNA Topologies (Boost / LLC / DAB) & SVG Topology Preview

```sh
# 1) Run Boost / LLC / DAB netlists without authoring custom C ODEs (use .\bin\mna_netlist_runner.exe on Windows)
./bin/mna_netlist_runner --netlist configs/boost_mna_netlist.json --wfs-out boost_mna.wfs
./bin/mna_netlist_runner --netlist configs/llc_mna_netlist.json   --wfs-out llc_mna.wfs
./bin/mna_netlist_runner --netlist configs/dab_mna_netlist.json   --wfs-out dab_mna.wfs

# 2) Render SVG schematic preview and open waveforms in Scope
.venv/bin/python tools/render_mna_svg.py --netlist configs/boost_mna_netlist.json --out boost_topology.svg
.venv/bin/python tools/open_scope.py boost_mna.wfs
```

### 5.3 Route C: C2000 F28004x Host SIL Replay & Fault Injection

```sh
# 1) Replay unmodified F28004x ePWM/ADC/CMPSS/XBAR DriverLib & bit-field ISRs on host:
#    see mcu_adapters/c2000_f28004x/README.md and examples/f28004x_buck_sil/
# 2) Inject ISR compute jitter, stuck ADC channels, or dropped PWM pulses via peripherals/dsp_fault_inject.h
#    and verify capture in DspEventTrace (.wfs) and Scope.
```

### 5.4 Route D: Prebuilt Runners, `user_config/`, 240-pt Virtual FRA & Bench CSV Alignment

```sh
# 1) Run precompiled Buck VMC / UCC28180 PFC / MNA / ABM demos + headless check
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs
./bin/ucc28180_pfc ucc_demo.wfs 0.01 50
./bin/buck_mna_demo --netlist configs/buck_mna_netlist.json --wfs-out mna_demo.wfs
.venv/bin/python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 2) Run the built-in Step-by-Step demo (validate -> compile -> closed-loop -> 240-pt FRA -> Scope)
.venv/bin/python user_config/projects/demo_buck_48v12v/04_run_sim.py --mode closed-loop --fra --open-scope

# 3) Compare against bench CSV data & inspect in Scope (A/B cursors, FFT/THD, CSV overlay)
.venv/bin/python tools/compare_bench.py --help
.venv/bin/python tools/open_scope.py demo_cl.wfs
```

### 5.5 Route E: B2 External Control Plugin (`--ctrl-plugin`) & CMake Full Rebuild

```sh
# Compile only your control shared library and attach it to a precompiled simulator binary
cc -O3 -std=c99 -fvisibility=hidden -shared -Iinclude examples/sil_plugin/sample_vmc_plugin.c -o sample_plugin.dylib
./bin/buck_vmc_sim --mode closed-loop --ctrl-plugin ./sample_plugin.dylib --wfs-out plugin.wfs

# Or rebuild all open-shell binaries via CMake linking lib/sim_ys_core (macOS / Linux / Windows)
cmake -S . -B build_out -DCMAKE_BUILD_TYPE=Release
cmake --build build_out --parallel
```

---

## 6. Repository Layout

```text
PWR_SIM_YS/
├── mcp/sim_ys_mcp/           # 8-tool local stdio MCP server, locked_hardware guard & BudgetGuard rollback
├── user_config/              # sim_spec.schema.json, Step-by-Step template, demo_buck_48v12v & ucc28180_082511
├── mcu_adapters/             # C2000 F28004x DriverLib & register-shadow SIL adapter
├── include/sim_ys/           # Public Open-Core C ABI headers (102 exported symbols)
├── peripherals/              # Chip-agnostic DSP peripherals (PWM/PFM/PS/ADC/DAC/COMP/XBAR/FRA/EventTrace/FaultInject/CircuitBridge)
├── devices/                  # C99 MOSFET/diode power primitives, analog comparators/ZCD/ABM & digital logic
├── control/                  # C99 filters, compensators (exact H(z) SimDiscreteTf), Clarke/Park/PLL
├── power_control_tools/      # Controller synthesis, phase unwrap, Fc/PM/GM/Ms/Mt, de-embedding & auto-design
├── topologies/               # Buck VMC / Buck PCMC / LLC half-bridge & Boost/LLC/DAB MNA specs
├── scope/                    # PySide6 + PyQtGraph Scope (time/Bode/cursors/FFT/THD/bench overlay/jump-to-anomaly)
├── python/sim_ys/            # Python ctypes bindings & lightweight helper API
├── tools/                    # run_matrix / diagnose_run / validate_sim_spec / fra_sweep / compare_bench / render_mna_svg / ai_tuning_demo / open_scope
├── examples/ & configs/      # F28004x Buck SIL, mna_netlist_runner, B2 plugin, Boost/LLC/DAB MNA netlists & ABM examples
├── DC/                       # Setup guide, ABM/logic manuals, UCC28180 manual & measured showcase assets
├── lib/ & bin/               # Sanitized sim_ys_core dual-platform binaries (macOS arm64 + Win11 x64)
├── setup_env.sh / .ps1       # One-click Python environment setup for macOS and Windows
└── CMakeLists.txt            # Open-shell CMake build configuration
```

---

## 7. Documentation

- [Runnable TI reference simulations](DC/TI_REFERENCE_DEMOS.md)
- [MCP Server Setup & 8-Tool Reference (`mcp/sim_ys_mcp/README.md`)](mcp/sim_ys_mcp/README.md)
- [C2000 F28004x SIL Adapter Guide (`mcu_adapters/c2000_f28004x/README.md`)](mcu_adapters/c2000_f28004x/README.md)
- [`sim_spec.v1` JSON Schema](user_config/sim_spec.schema.json) · [`diagnosis.v1` JSON Schema](tools/schemas/diagnosis.schema.json)
- [Setup & Troubleshooting (`DC/SETUP_GUIDE.md`)](DC/SETUP_GUIDE.md) · [Step 1–4 Manual (`DC/USER_CONFIG_MANUAL.md`)](DC/USER_CONFIG_MANUAL.md)
- [Step-by-Step Analog Modeling (`DC/ANALOG_AGENT_STEP_BY_STEP.md`)](DC/ANALOG_AGENT_STEP_BY_STEP.md) · [ABM (`DC/ANALOG_ABM.md`)](DC/ANALOG_ABM.md) · [Logic (`DC/LOGIC_DEVICES.md`)](DC/LOGIC_DEVICES.md) · [Analog Interfaces (`DC/ANALOG_DEVICE_INTERFACES.md`)](DC/ANALOG_DEVICE_INTERFACES.md) · [ABM Signal Blocks (`DC/ABM_SIGNAL_INTERFACES.md`)](DC/ABM_SIGNAL_INTERFACES.md)
- [SIMPLIS Netlist to Modifiable C Circuit: UCC28180 PFC (`DC/SIMPLIS_TO_C_UCC28180.md`)](DC/SIMPLIS_TO_C_UCC28180.md)
- [AI Agent Peripheral Modeling (`DC/AGENT_WORKFLOW_GUIDE.md`)](DC/AGENT_WORKFLOW_GUIDE.md) · [Agent Rules (`AGENTS.md`)](AGENTS.md)
- [`user_config/` Overview](user_config/README.md) · [`01_sim_config.schema.json`](user_config/01_sim_config.schema.json) · [AI Prompt Template](user_config/AGENT_PROMPT_TEMPLATE.md)
- [Open-Shell License (`LICENSE`)](LICENSE) · [Core Binary License (`CORE_BINARY_LICENSE.md`)](CORE_BINARY_LICENSE.md)

---

## 8. Verification Scope & Engineering Boundaries

- **`v0.3.2` Hotfix Release**: Fixes Windows 11 + Python 3.12 Scope `.wfs` array read failure caused by `os.stat`/`os.fstat` identity mismatches in `scope/waveform_scope/archive.py`, and strengthens Gate 4D/4F with full `load_capture` verification.
- **`v0.3.1` Maintenance & AI-Harness Release**: Fixes Windows MSVC `.wfs` overwrite failures via UTF-8 to UTF-16 `MoveFileExW` atomic replacement, aligns `sim_ys_version_string() == "0.3.1"`, adds `buck_pcmc_demo --help`, fixes `render_mna_svg.py` CLI/CSS rendering, and ships `Physics Eye`, MCP `physical_preflight`/`Doom-Loop Guard`, and De-IDE `open_companion.py`.

- **Verified**:
  - All 4 Open-Core security and isolation gates pass on both macOS arm64 and Windows 11 x64 (MSVC) CI (`102` symbol allowlist, sanitized binaries, zero core solver sources in archive, isolated black-box consumer test suite covering `sim_spec`/`MCP`/`mna_netlist_runner`);
  - Full development baseline (`113` C99 and Python tests) passes across `TR-BDF2` / energy + Zeno V&V, `POP` periodic steady state, sparse LU, Boost/LLC/DAB MNA netlists, F28004x SIL adapter, fault injection, 240-pt Virtual FRA, MCP closed-loop tuning, bench comparison, and Scope.
- **Explicit Boundaries**:
  - Models assume declared lumped circuit parameters (plus explicit `Coss`/`Ron`/ESR); **simulation PASS does not certify physical PCB layout, gate-drive parasitics, thermal margins, EMI/EMC, or high-voltage isolation**;
  - `user_config/template_step_by_step/` defaults to synchronous Buck; other topologies can use [declarative MNA netlists](configs/boost_mna_netlist.json) or custom ODEs in `03_user_plant.c` with independent verification.

---

## 9. Author & Contact

**Author: 杨帅 (Yang Shuai)**

Power Electronics · Digital Power · Embedded Control · Control Algorithms

- **GitHub**: [`yangshuai2022-star`](https://github.com/yangshuai2022-star)
- **Companion Open-Source Project**: [`power-design-toolkit`](https://github.com/yangshuai2022-star/power-design-toolkit) (Power Stage Designer, LLC/PFC/DAB modeling, magnetics catalog & digital control toolbox)
- **Email**: `maileyang@qq.com`
- **WeChat**: `maileyang`
- **Technical Blog / WeChat Official Account**: **开关电源仿真与实用设计** (*Switching Power Supply Simulation & Practical Design*)

![WeChat Official Account QR (Switching Power Supply Simulation & Practical Design)](DC/assets/wechat_official_account.jpg)

> For bug reports, please include your OS, Python version, config file (`01_sim_config.json` or `sim_spec.json`), expected behavior, actual output/error, and Scope screenshots where applicable. For **commercial licensing or custom collaboration**, please contact the author directly via Email or WeChat.

---

## 10. License

- Open-source shell components: [`LICENSE`](LICENSE)
- Precompiled `sim_ys_core` binary kernel: [`CORE_BINARY_LICENSE.md`](CORE_BINARY_LICENSE.md)
