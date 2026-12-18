<div align="center">

# PWR_SIM_YS

**AI-First Millisecond C99 Power Electronics Simulator · Hardware-Faithful DSP Loop · Pro Waveform Scope · 3D Magnetics**

[![Release](https://img.shields.io/badge/Release-v0.4.0-00b894?style=flat-square)](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases/latest)
[![Gitee Mirror](https://img.shields.io/badge/Gitee-China%20Mirror-c71d23?style=flat-square)](https://gitee.com/maileyang/PWR_SIM_YS)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square)](#30-second-quickstart)
[![Platform](https://img.shields.io/badge/Platform-macOS%20arm64%20%7C%20Windows%2011%20x64-1e293b?style=flat-square)](#platforms--licensing)
[![License](https://img.shields.io/badge/License-Open--Core%20Non--Commercial-f59e0b?style=flat-square)](LICENSE)

[简体中文](README.md) · **English** · [Setup Guide](DC/SETUP_GUIDE.md) · [Reference Demos (15)](DC/TI_REFERENCE_DEMOS.md) · [AI Agent Guide](AGENTS.md)

</div>

---

## Why PWR_SIM_YS?

Traditional GUI simulators (PLECS / SIMPLIS / Simulink / LTspice) were built for mouse clicks. **PWR_SIM_YS** is engineered from the ground up for **digital power engineers & AI Agents iterating together**:

- **Pure-C99 Millisecond Stiff Kernel**: Variable-step `TR-BDF2` + Sparse-LU `MNA-DAE` + Superdense-Time hybrid events + `POP` steady-state + `.ckpt` warm restart — executing your real C99 control code directly.
- **Hardware-Faithful DSP Timing**: Models `PWM/PFM/Phase-Shift → ADC S+H/EOC → ISR Delay (5 µs) → ZERO Shadow Load → RED/FED Deadband → DAC+Slope/COMP+LEB/XBAR CBC·OST`, plus bounded host-side C2000 F28004x/F280039C SIL adapters.
- **Pro-Grade Desktop Waveform Scope (Major `v0.4.0` Upgrade)**:
  - **4 GiB RAM-First + Auto Spill-to-Disk** (Simulink-style memory buffer), ephemeral session auto-cleanup on close, and on-demand `Ctrl+S` `.wfs` archiving;
  - **Declarative `scope_config.json` Protocol** + `sim-ys-scope` CLI so external simulations customize pages, panes, Y-axis locks, and math channels via JSON without touching Scope source code;
  - **High-Contrast Amber Zoom Scrubber** (`Shift` + drag for 10× ultra-fine pan, `F9` hide/show), **default-hidden directory bar** (`F8`/`Ctrl+L`), **Zen Mode (`F11`)**, **Double-Click Pane Maximize (`Z`)**, **Per-Pane Y-Axis Lock**, **Horizontal Y1/Y2 Cursors (`H`)**, **On-Canvas Measurement HUD (`F7`)**, **Safe AST Math Channels (`Ctrl+M`: `vds * ids`, `moving_avg`, `rms_window`)**, **sin(x)/x reconstruction**, and **bilingual menus**.
- **Integrated 3D Magnetic Co-Simulation**: OpenMagnetics/MAS 7-family real cores, `128³` zero-aliasing `2n-FFT` solver with distributed gaps, 3D-iGSE core loss, Litz/foil AC copper loss, and Dual-3D A/B compare inside Scope.
- **AI-First Contracts & Zero-API-Key MCP Server**: `sim_spec.v1` hardware lockouts + `< 4 KB` `diagnosis.v1` causal reports + guided parametric topology compiler (SVG + confirmation card) + read-only C header import/drift audit + unmodified C controller `sil_abi` wrapper + 12-tool local `sim-ys-mcp` server with `BudgetGuard` & Glass-Box provenance sign-off.

---

## 30-Second Quickstart

```sh
# 1. Clone repository (GitHub or Gitee China mirror)
git clone https://github.com/yangshuai2022-star/PWR_SIM_YS.git
# China mirror: git clone https://gitee.com/maileyang/PWR_SIM_YS.git
cd PWR_SIM_YS

# 2. One-click Python environment setup (auto-installs Python 3.12 if missing, creates .venv)
./setup_env.sh               # macOS / Linux (add --cn for Tsinghua PyPI mirror)
# .\setup_env.ps1            # Windows 11 x64 PowerShell (add -CN for China mirror)

# 3. Run preflight, your first switching closed-loop demo, and launch Scope
.venv/bin/sim-ys preflight
.venv/bin/sim-ys demo run tidm_02022_multiphase_buck --scenario load_step
.venv/bin/sim-ys scope --companion
```

> **For AI Agents**: Point Claude Code / Codex / Cursor / Antigravity at this repo — [AGENTS.md](AGENTS.md) Section 0 instructs the agent to run `./setup_env.sh` and `sim-ys preflight` automatically on first run.

---

## 3-Minute AI Assistant Setup (Zero API Key · 100% Local · Model-Agnostic)

- **Zero API Key · Zero Source Upload**: `PWR_SIM_YS` never requests an LLM API key and never uploads schematics, netlists, or firmware source code. Connect your trusted AI client (Claude Code / Cursor / Codex / Antigravity or any local/enterprise MCP host) over local `stdio` (`sim-ys mcp`); all simulations execute locally.
- **No C Compiler Needed to Start**: Running MNA templates or the 15 TI reference demos from the precompiled Open-Core release requires **no C compiler** (CMake + C99 is needed only for custom C plants or SIL plugins).

```sh
# 1. Offline local self-check (Python, deps, core ABI, and MCP stdio handshake)
.venv/bin/sim-ys mcp doctor

# 2. Print ready-to-paste client configs (Windows: use .venv\Scripts\sim-ys.exe)
.venv/bin/sim-ys mcp config --client all

# 3. Safe dry-run preview and one-command merge into your client config (e.g. Cursor)
.venv/bin/sim-ys mcp install --client cursor
.venv/bin/sim-ys mcp install --client cursor --apply
```

Once connected, open this folder in your AI assistant and paste:

```text
Run a 100% local end-to-end verification using the local sim-ys MCP tools (do not fabricate any numbers):
1. Call sim_validate on user_config/projects/demo_buck_48v12v;
2. Call sim_run on nominal_load_step;
3. Call sim_inspect_window on 0.007..0.00705 s to verify vout_v, shoot-through, and deadtime;
4. Call sim_pack_review to generate an offline Glass-Box HTML sign-off report, and list the exact files, key metrics, and solver health.
```

See [`mcp/sim_ys_mcp/README.md`](mcp/sim_ys_mcp/README.md) for full MCP tool and client details.

---

## What's New in `v0.4.0`

| Area | `v0.4.0` Highlights | Entry / Shortcut |
| :--- | :--- | :--- |
| **4 GiB RAM-First WFS** | Buffers waveforms in RAM up to **4 GiB** (`SIM_YS_MEM_BUDGET_MB`), spilling seamlessly to anonymous temp storage only if exceeded; ephemeral Scope sessions auto-clean RAM & disk on close | `wfs_writer` / `--ephemeral` |
| **Declarative Scope Config** | Customize pages, panes, Y-axis bounds, math channels, zoom windows, and display flags via `--config <file.json>` or sidecar `<stem>.scope.json` | `sim-ys-scope` / [scope_config.py](scope/waveform_scope/scope_config.py) |
| **Pro Scope UX** | Amber Zoom progress bar (`Shift` 10× fine pan, `F9` toggle), hidden directory bar (`F8`/`Ctrl+L`), Zen Mode (`F11`), Pane Maximize (`Z`/double-click), Per-Pane Y Lock, Horizontal `Y1/Y2` Cursors (`H`), Floating HUD (`F7`), AST Math Channels (`Ctrl+M`), Bilingual Menus & Shortcut Guide (`?`/`F1`) | `sim-ys scope` |
| **One-Click Env Installer** | `setup_env.sh` / `setup_env.ps1` auto-installs Python 3.12 if missing, installs `setuptools/wheel` + deps + editable `sim-ys` / `sim-ys-scope`, with `--cn` / `-CN` mirror support | [setup_env.sh](setup_env.sh) / [setup_env.ps1](setup_env.ps1) |

---

## End-to-End Architecture

```mermaid
flowchart LR
    A["sim_spec.v1 Contract<br/>Scenarios + Hardware Locks"] --> B["C99 Control / C2000 SIL<br/>peripherals/ DSP Layer"]
    B --> C["libsim_ys_core (C99)<br/>TR-BDF2 · MNA-DAE · POP"]
    C --> D["4 GiB RAM-First .wfs<br/>+ &lt;4 KB diagnosis.v1"]
    D --> E["240-pt Virtual FRA<br/>Auto 3P3Z Tuning &amp; Replay"]
    D --> F["Scope Pro<br/>Math · HUD · Y1/Y2 · 3D Mag"]
    E --> F
```

---

## Measured Benchmarks & Visual Proof

### 1. 48 V → 12 V Sync Buck + 240-Point Virtual FRA Auto-Tuning

| Case | Steady `Vout` / Ripple `p2p` | Crossover `Fc` | Phase Margin `PM` | Gain Margin `GM` | 240-pt FRA Time & Checks |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Baseline `2P2Z`** | `11.994 V` / `102.8 mV` | `3.43 kHz` | `38.51°` | `16.67 dB` | `5.68 s` · `REVIEW_PM` |
| **Auto-Tuned `3P3Z`** | `11.994 V` / `102.7 mV` | **`5.00 kHz`** | **`54.93°`** | **`7.31 dB`** | **`5.60 s` · `PASS`** (0 shoot-through / 0 ISR overruns) |

![Buck VMC Open-Loop vs Baseline 2P2Z vs Auto-Tuned 3P3Z Waveforms](DC/assets/buck_vmc_waveforms.png)

![Buck VMC Native 240-Point Virtual FRA Bode Comparison](DC/assets/buck_vmc_bode.png)

---

### 2. 15 Runnable Reference Power Demos (28 Preset Scenarios)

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
| **Windows 11 x64 (`x86_64`)** | Supported | Run `.\setup_env.ps1` and extract `PWR_SIM_YS_windows_x64.zip` from [Releases](https://github.com/yangshuai2022-star/PWR_SIM_YS/releases) into the repo root |

- **Open-Source Shell**: `peripherals/`, `devices/`, `control/`, `power_control_tools/`, `scope/`, `tools/`, `mcp/`, `mcu_adapters/`, and `topologies/` are fully open source.
- **Licensing ([LICENSE](LICENSE) / [CORE_BINARY_LICENSE.md](CORE_BINARY_LICENSE.md))**: Free for personal learning, academic research, teaching, and internal enterprise evaluation/PoC/benchmarking. Commercial product delivery, production toolchains, or redistribution require prior written authorization. Reverse engineering of `sim_ys_core` is strictly prohibited.
- **Engineering Boundary**: Simulation and virtual FRA results provide software/model evidence only and never replace physical bench measurements, thermal/EMI testing, or high-voltage isolation sign-off.
- **Author & Contact**: **Yang Shuai (杨帅)** · Companion toolbox: [power-design-toolkit](https://github.com/yangshuai2022-star/power-design-toolkit) · Email `maileyang@qq.com` · WeChat `maileyang`
