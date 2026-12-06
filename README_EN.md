# PWR_SIM_YS

[简体中文](README.md) | **English**

> Release `v0.2.0` (synced from `main`): adds the conservation-form **MNA-DAE netlist engine (`sim_ys_circuit.h`)**, continuous **analog behavioral & sequential logic devices (`sim_ys_abm`)**, **UCC28180 continuous PFC model**, and **prebuilt macOS arm64 + Windows 11 x64 binaries (`libsim_ys_core.dylib` / `sim_ys_core.dll`)**, all verified alongside 240-pt Virtual FRA and unified Scope across the 4 Open-Core isolation gates.

> **License-free, engineering-grade switching power converter and digital-control closed-loop verification workspace — run your real C99 control firmware directly against variable-step switching circuits and DSP peripheral timing, then perform 240-pt Virtual FRA sweeps, margin checks, and interactive Scope inspection in one repository.**

TR-BDF2 Variable-Step Stiff ODE · MNA-DAE Netlist · Continuous ABM & Logic · Superdense-Time Events · DSP Peripherals · 240-pt Virtual FRA · Exact H(z) & C99 · macOS arm64 + Windows 11 x64 · Open-Core ABI

![Python](https://img.shields.io/badge/Python-%3E%3D3.10-blue)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon%20arm64-black)
![Windows](https://img.shields.io/badge/Windows%2011-x64%20(Ready)-0078D6)
[![GitHub Release](https://img.shields.io/github/v/release/yangshuai2022-star/PWR_SIM_YS)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-orange)

**PWR_SIM_YS** is a switching-level time/frequency-domain digital-control co-simulation workspace developed by **Yang Shuai (杨帅)**, author of the open-source power-electronics CAE suite [**power-design-toolkit**](https://github.com/yangshuai2022-star/power-design-toolkit). It unifies **stiff variable-step circuit simulation, hardware-faithful DSP peripheral modeling, 240-point quadrature-demodulated Virtual FRA, exact discrete $H(z)$ compensators, single-file `float32_t` C99 code generation, and a PyQtGraph OpenGL Scope** in a standalone repository with zero commercial simulator dependencies.

### Four Engineering Rules

1. **Hardware-faithful DSP closed-loop timing, not idealized block diagrams.** Every switching cycle advances through realistic firmware-to-hardware stages: `PWM/PFM/PS SOC trigger -> ADC S+H and conversion delay -> ADCINT ISR (5 µs default compute latency) -> shadow register write -> ZERO-point load -> complementary RED/FED deadband -> PWL/MOSFET Coss power stage`, alongside ns-level fast paths (`DAC + periodic slope compensation -> COMP(LEB + 35 ns delay) -> XBAR CBC/OST`).
2. **Exact discrete $H(z)$ semantics with zero silent re-fitting.** Downstream compensator wrappers (`SimDiscreteTf`) and generated C99 headers execute the exact `sos` / `b,a` difference equations produced by `power_control_tools` with anti-windup state freeze and strict `fs_hz == f_sw_hz` rate checking.
3. **Clean Open-Core boundary between open shell and binary solver kernel.** The core `TR-BDF2` / `MNA-DAE` / `PWL` / `WFS` engine is exposed strictly through `95` sanitized opaque-handle APIs (`sim_ys_*` / `wfs_writer_*`); the DSP peripheral layer, analog/logic/ABM behavioral library, control library, topologies, tools, and Scope UI are **100% open-source and extensible**.
4. **Software metrics and hardware sign-off remain distinct.** Passing builds, steady-state ripple, zero shoot-through, zero ISR overruns, and simulated Bode margins are **software/model-level evidence only**, never a substitute for bench testing, thermal/EMI verification, or high-voltage isolation sign-off.

---

## 1. End-to-End Architecture & Measured Showcase

```mermaid
flowchart TD
    A["Step 1: 01_sim_config.json (with JSON Schema validation)"] --> B["DSP Peripheral Layer (peripherals/: PWM/ADC/DAC/COMP/XBAR)"]
    C["Step 2: 02_user_controller.h (User pure-C99 control law)"] --> B
    D["Step 3: 03_user_plant.c (Circuit ODEs & shared signal bus)"] --> E["Open-Core Stiff Variable-Step Kernel libsim_ys_core"]
    B --> E
    E --> F["Single-file .wfs archive + tools/analyze_wfs.py headless verification"]
    E --> G["C99 Quadrature FRA Probe + DspWarmCheckpoint multi-core Virtual FRA (240 pts)"]
    G --> H["power_control_tools.fra (De-embedding / Fc·PM·GM·Ms·Mt / Auto-Design 3P3Z)"]
    H --> I["Export exact ctrl_tuned.json & C99 float32_t .h -> Switching closed-loop re-verification"]
    F --> J["Unified Desktop Scope (Time-domain waveforms + Deadband zoom + Bode overlay)"]
    H --> J
```

### Measured Example: `48 V -> 12 V` Synchronous Buck VMC (`100 kHz`, `5 µs` ISR, `50 ns` Deadband, `4 Ω -> 2 Ω` Load Step)

Verified end-to-end with [`user_config/projects/demo_buck_48v12v/`](user_config/projects/demo_buck_48v12v) across open-loop check, baseline `2P2Z` closed-loop, 240-point Virtual FRA, `3P3Z` auto-design, and switching-level re-verification:

| Case | Steady `Vout` Mean / Ripple `p2p` | Startup Peak `Vout` / `IL_peak` | Crossover `Fc` | Phase Margin `PM` | Gain Margin `GM` | `Ms / Mt` | FRA Runtime (14 cores) & Checks |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Open-Loop** (`open-loop`) | `11.913 V` / `107.7 mV` | `12.01 V` / `9.669 A` | — | — | — | — | `shoot_through=0`, `overruns=0`, `ost=0` |
| **Baseline `2P2Z` Closed-Loop** | `11.994 V` / `102.8 mV` | `12.32 V` / `9.895 A` | `3431.11 Hz` | `38.51°` | `16.67 dB` | `1.736 / 1.529` | `REVIEW_PM`; **240 pts** (`90.08 pts/dec`) in `5.677 s`, `0` warnings |
| **Auto-Tuned `3P3Z` Closed-Loop** | `11.994 V` / `102.7 mV` | `12.16 V` / `9.119 A` | **`5002.89 Hz`** | **`54.93°`** | **`7.31 dB`** | `1.802 / 1.280` | **`PASS`**; **240 pts** in `5.598 s`, `shoot_through=0`, `overruns=0`, `ost=0` |

![Buck VMC Open-Loop vs Baseline 2P2Z vs Auto-Tuned 3P3Z Time-Domain Waveforms with 50 ns Deadband Zoom](DC/assets/buck_vmc_waveforms.png)

![Buck VMC Native 240-Point Virtual FRA Bode Comparison Before vs After Auto-Design](DC/assets/buck_vmc_bode.png)

---

## 2. Capability Matrix

| Module | Capabilities | Location / Entry Point |
| :--- | :--- | :--- |
| **Open-Core Solver & MNA Engine** | Variable-step stiff `TR-BDF2`, conservation-form `MNA-DAE` netlist solver (`sim_ys_circuit.h`), `Superdense-Time` events, dense LU (`SimScaledLu`), PWL matrix exponential, and single-file `.wfs` archive | `lib/`, `include/sim_ys/`, `python/sim_ys/` |
| **Continuous ABM & Logic Devices** | Op-amps, OTAs, hysteresis comparators, ZCDs, carriers, `TABLE/FREQ` convolution, D/SR/JK latches, counters, nonlinear `I-V` devices, and `sim_ys_abm` static library wrapper | [`devices/`](devices/abm/abm_blocks.c), [`DC/ANALOG_ABM.md`](DC/ANALOG_ABM.md) |
| **Chip-Agnostic DSP Peripherals** | TI C2000 / STM32G474 compatible `PWM` / `PFM` / `Phase-Shift` modulators, `ZERO` shadow loads, complementary `RED/FED` deadband, `16`-channel ADC SOC/EOC, `DAC + slope`, `COMP + LEB`, `XBAR CBC/OST`, and `DspWarmCheckpoint` | [`peripherals/`](peripherals/dsp_subsystem.h), [`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md) |
| **Power / Analog / Control Primitives** | Zero-`malloc` C99 MOSFET (with nonlinear `Coss` tables & body diodes), PWL diodes, comparators/ZCD, DF2T SOS filters, exact `H(z)` `SimDiscreteTf` with anti-windup, and single-file C99 codegen | `devices/`, `control/`, `power_control_tools/` |
| **240-pt Multi-Core Virtual FRA** | Zero-`malloc` C99 `3x3` quadrature least-squares demodulator, automatic amplitude back-off on saturation, phase unwrapping, `Fc/PM/GM/Ms/Mt`, controller de-embedding, and `1p1z/2p2z/3p3z/type_ii/type_iii/pidf` synthesis | [`tools/fra_sweep.py`](tools/fra_sweep.py) |
| **Step-by-Step User Workspace** | 4-step project template + IDE JSON Schema tooltips + zero-dependency physics/DSP pre-flight validator (`--validate-only`) + runnable `demo_buck_48v12v` reference project | [`user_config/`](user_config/README.md), [`DC/USER_CONFIG_MANUAL.md`](DC/USER_CONFIG_MANUAL.md) |
| **Unified Desktop Scope** | PySide6 + PyQtGraph OpenGL Scope displaying multi-axis `.wfs` waveforms/deadband/solver diagnostics alongside dual-pane FRA Bode plots and multi-CSV overlays in one window | `scope/`, [`tools/open_scope.py`](tools/open_scope.py) |
| **Reference Topologies & Behavioral Cases** | Synchronous Buck VMC (open/closed-loop/FRA), Buck PCMC, LLC half-bridge, `buck_mna_demo`, `abm_compensation` / `current_mirror_ramp`, UCC28180 continuous PFC, and B2 plugin (`--ctrl-plugin`) | `topologies/`, `examples/`, [`user_config/projects/ucc28180_082511/`](user_config/projects/ucc28180_082511) |

---

## 3. Open-Core Architecture, Platforms & Licensing

| Platform | Status | How to Obtain & Run |
| :--- | :--- | :--- |
| **macOS Apple Silicon (`arm64`)** | **Clone & run out of the box** | Pre-built sanitized `lib/libsim_ys_core.dylib`, `lib/libsim_ys_abm.a`, and `bin/*` binaries are included in the repository |
| **Windows 11 x64 (`x86_64`)** | **Clone & run out of the box (and Release zip)** | Pre-built MSVC `lib/sim_ys_core.dll`, `lib/sim_ys_core.lib`, `lib/sim_ys_abm.lib`, and `bin/*.exe` are bundled in the repository (also downloadable via [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases)) |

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

## 5. Quick Start: 3 Minutes to Closed-Loop, Virtual FRA & Scope

### 5.1 Route A: Zero-Edit First Run (Prebuilt Binary & Built-In `demo_buck_48v12v`)

```sh
# 1) Run the precompiled 48V->12V Buck VMC closed-loop switching simulation + load step
#    (On Windows, use .\bin\buck_vmc_sim.exe and .venv\Scripts\python)
./bin/buck_vmc_sim --mode closed-loop --wfs-out demo_cl.wfs

# 2) Run headless quantitative acceptance checks (steady-state mean/ripple, shoot_through=0, deadband, f_sw)
.venv/bin/python tools/analyze_wfs.py --gate-pair pwm_h,pwm_l --t-start 0.007 --t-stop 0.008 demo_cl.wfs

# 3) Inspect time-domain waveforms, deadband edges, and solver step diagnostics in Scope
.venv/bin/python tools/open_scope.py demo_cl.wfs

# 4) Or run the complete built-in Step-by-Step demo (validate -> compile -> closed-loop -> 240-pt FRA -> Scope)
.venv/bin/python user_config/projects/demo_buck_48v12v/04_run_sim.py --mode closed-loop --fra --open-scope

# 5) Try the new UCC28180 continuous PFC / MNA netlist / ABM behavioral demos
./bin/ucc28180_pfc ucc_demo.wfs 0.01 50
./bin/buck_mna_demo --netlist configs/buck_mna_netlist.json --wfs-out mna_demo.wfs
./bin/abm_compensation --wfs-out abm_demo.wfs
.venv/bin/python tools/open_scope.py ucc_demo.wfs
```

**Expected terminal output**:

```text
USER_SIM (closed-loop) PASS: vout_steady=11.993 V (pp=0.103 V), il_peak=9.895 A, shoot_through=0, overruns=0, ost=0
Summary: vout_mean=11.994 V, vout_pp=0.1028 V, shoot_through=0, wfs=.../out/demo_buck_48v12v_closed-loop.wfs
```

### 5.2 Route B: Integrate Your Own Plant Parameters & C99 Control Code via `user_config/`

Full parameter definitions, SI units, allowed bounds, cross-field rules, and SDK contracts are documented in [**`DC/USER_CONFIG_MANUAL.md`**](DC/USER_CONFIG_MANUAL.md):

```sh
# 1) Copy the 4-step template to your own project folder (outputs go under out/, ignored by Git)
cp -r user_config/template_step_by_step user_config/projects/my_buck

# 2) Edit your specs and C control law:
#    - 01_sim_config.json    : Vin/Vref/L/C/Load/f_sw/Deadband/ADC spans/ISR delay/FRA (with IDE Schema hover hints)
#    - 02_user_controller.h  : Pure C99 control law (keep USER_CTRL_FS_HZ == f_sw_hz)
#    - 03_user_plant.c       : No edits needed for synchronous Buck; edit ODEs/signals only when changing topology

# 3) Zero-cost pre-flight validation (catches ADC saturation, ISR overruns, Nyquist violations, and Fs mismatch)
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --validate-only --fra

# 4) One-click compile, simulate, and verify open-loop & closed-loop
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode open-loop
.venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop --fra --open-scope
```

> Using **Claude Code / Codex / Cursor**? Copy [`user_config/AGENT_PROMPT_TEMPLATE.md`](user_config/AGENT_PROMPT_TEMPLATE.md) directly into your prompt and point your agent to [`AGENTS.md`](AGENTS.md), [`DC/USER_CONFIG_MANUAL.md`](DC/USER_CONFIG_MANUAL.md), and [`DC/AGENT_WORKFLOW_GUIDE.md`](DC/AGENT_WORKFLOW_GUIDE.md).

### 5.3 Route C: 240-Point Multi-Core Virtual FRA, Auto-Design & Bode Overlay

```sh
# 1) Run 240-pt parallel closed-loop FRA sweep + plant de-embedding + 3P3Z auto-design + C99 float32_t export
PYTHONPATH=.:scope .venv/bin/python tools/fra_sweep.py   --runner ./bin/buck_vmc_sim   --mode complete_loop   --ctrl-json topologies/buck_vmc/buck_vmc_ctrl_baseline.json   --auto-design --target-fc 7000 --target-pm 55   --out-csv user_config/projects/demo_buck_48v12v/out/loop_before.csv   --out-ctrl-json user_config/projects/demo_buck_48v12v/out/ctrl_tuned.json   --out-ctrl-h user_config/projects/demo_buck_48v12v/out/ctrl_tuned.h

# 2) Re-verify the tuned 3P3Z controller at the switching level
PYTHONPATH=.:scope .venv/bin/python tools/fra_sweep.py   --runner ./bin/buck_vmc_sim   --mode complete_loop   --ctrl-json user_config/projects/demo_buck_48v12v/out/ctrl_tuned.json   --out-csv user_config/projects/demo_buck_48v12v/out/loop_after.csv

# 3) Open Bode plot in the unified Scope UI (click "+ 叠加对比 CSV" to overlay loop_before.csv)
.venv/bin/python tools/open_scope.py user_config/projects/demo_buck_48v12v/out/loop_after.csv
```

### 5.4 Route D: B2 External Control Plugin (`--ctrl-plugin`) & CMake Full Rebuild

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
├── user_config/              # Step-by-Step user template, JSON Schema, demo_buck_48v12v & AI prompt template
├── include/sim_ys/           # Public Open-Core C ABI headers (4 stable headers)
├── peripherals/              # Chip-agnostic DSP peripheral behavioral layer (PWM/PFM/PS/ADC/DAC/COMP/XBAR/FRA)
├── devices/                  # C99 MOSFET/diode power primitives, analog comparators/ZCD, digital logic
├── control/                  # C99 filters, compensators (exact H(z) SimDiscreteTf), Clarke/Park/PLL
├── power_control_tools/      # Controller synthesis, phase unwrap, Fc/PM/GM/Ms/Mt, de-embedding & auto-design
├── topologies/               # Buck VMC / Buck PCMC / LLC half-bridge open topologies
├── scope/                    # Unified PySide6 + PyQtGraph time-domain & Bode desktop Scope
├── python/sim_ys/            # Python ctypes bindings & lightweight helper API
├── tools/                    # fra_sweep.py / analyze_wfs.py / validate_user_config.py / open_scope.py
├── examples/ & configs/      # B2 plugin, buck_mna_demo, ABM behavioral examples & MNA netlist config
├── DC/                       # Setup guide, ABM/logic manuals, UCC28180 manual & measured showcase assets
├── lib/ & bin/               # Sanitized sim_ys_core dual-platform binaries (macOS arm64 + Win11 x64)
├── setup_env.sh / .ps1       # One-click Python environment setup for macOS and Windows
└── CMakeLists.txt            # Open-shell CMake build configuration
```

---

## 7. Documentation

Start with the [step-by-step analog modeling guide](DC/ANALOG_AGENT_STEP_BY_STEP.md). Behavioral device guides cover [logic](DC/LOGIC_DEVICES.md), [analog devices](DC/ANALOG_DEVICE_INTERFACES.md), [signal blocks](DC/ABM_SIGNAL_INTERFACES.md) and [circuit assembly](DC/ANALOG_ABM.md).

- [Setup & Troubleshooting Guide (`DC/SETUP_GUIDE.md`)](DC/SETUP_GUIDE.md)
- [Step 1–4 Parameter Dictionary & SDK Manual (`DC/USER_CONFIG_MANUAL.md`)](DC/USER_CONFIG_MANUAL.md)
- [SIMPLIS Netlist to Modifiable C Circuit: UCC28180 PFC (`DC/SIMPLIS_TO_C_UCC28180.md`)](DC/SIMPLIS_TO_C_UCC28180.md)
- [AI Agent Peripheral Modeling, C2000/STM32 Mapping & Troubleshooting (`DC/AGENT_WORKFLOW_GUIDE.md`)](DC/AGENT_WORKFLOW_GUIDE.md)
- [`user_config/` Overview](user_config/README.md) · [`01_sim_config.schema.json`](user_config/01_sim_config.schema.json) · [AI Prompt Template](user_config/AGENT_PROMPT_TEMPLATE.md)
- [Agent Engineering Instructions (`AGENTS.md`)](AGENTS.md)
- [Open-Shell License (`LICENSE`)](LICENSE) · [Core Binary License (`CORE_BINARY_LICENSE.md`)](CORE_BINARY_LICENSE.md)

---

## 8. Verification Scope & Engineering Boundaries

- **Verified**:
  - All 4 Open-Core security and isolation gates pass (symbol allowlist, sanitized binaries, zero core solver sources in archive, isolated black-box consumer test suite);
  - `user_config/template_step_by_step/` and `demo_buck_48v12v/` pass parameter/header rate checks, open/closed-loop waveform verification, and 240-pt Virtual FRA + `3P3Z` closed-loop re-verification;
  - All 58 unit, ODE torture, MNA-DAE, ABM/logic, DSP peripheral, FRA, Scope, and config-validator tests pass on the maintained development source baseline.
- **Explicit Boundaries**:
  - Models assume declared lumped circuit parameters (plus explicit `Coss`/`Ron`/ESR); **simulation PASS does not certify physical PCB layout, gate-drive parasitics, thermal margins, EMI/EMC, or high-voltage isolation**;
  - `user_config/template_step_by_step/` defaults to synchronous Buck; other topologies (Boost/LLC/PSFB/DAB) require implementing their corresponding plant equations in `03_user_plant.c` and independent verification.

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

> For bug reports, please include your OS, Python version, config file (`01_sim_config.json`), expected behavior, actual output/error, and Scope screenshots where applicable. For **commercial licensing or custom collaboration**, please contact the author directly via Email or WeChat.

---

## 10. License

- Open-source shell components: [`LICENSE`](LICENSE)
- Precompiled `sim_ys_core` binary kernel: [`CORE_BINARY_LICENSE.md`](CORE_BINARY_LICENSE.md)
