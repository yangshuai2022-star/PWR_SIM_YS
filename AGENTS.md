# SIM_YS — AI Agent Operation Guide

`SIM_YS` is a pure-C99 variable-step stiff ODE (`TR-BDF2`) + Superdense-Time hybrid event simulator paired with a chip-agnostic **DSP digital-control peripheral behavioral layer** (`peripherals/`), declarative MNA netlists, and a `.wfs` waveform archive/scope toolchain.

---

## 0. Mandatory First Step: One-Click Python Environment Setup & Preflight

Before running any simulation, analysis, or Scope command on a fresh machine (or whenever `.venv` is missing / missing `PySide6`, `pyqtgraph`, `numpy`, or `sim-ys`), **execute the one-click Python environment installer first**:

```sh
# macOS / Linux (auto-installs Python 3.12 if missing, creates .venv, installs all deps + sim-ys/sim-ys-scope):
./setup_env.sh            # add --cn for Tsinghua PyPI mirror in China

# Windows 11 x64 (PowerShell):
.\setup_env.ps1           # add -CN for Tsinghua PyPI mirror in China
```

Then run the automated preflight to verify Python, C toolchain, `sim_ys_core` ABI, config tolerances, and (when relevant) MCU SIL adapter coverage:

```sh
# Environment + core ABI + optional spec/config/netlist/MCU check
.venv/bin/sim-ys preflight [--spec <sim_spec.json>] [--config <01_sim_config.json>] [--netlist <netlist.json>] [--device f280049c --require pwm_basic]

# Zero-API-Key local MCP onboarding (Claude Code / Cursor / Codex / Antigravity)
.venv/bin/sim-ys mcp doctor
.venv/bin/sim-ys mcp config --client all
.venv/bin/sim-ys mcp install --client cursor [--apply]
```

> **Reference First (public resources, local lookup)**: Before algorithm research, model construction, or code changes, consult [Power Reference](DC/reference/INDEX.md) and the [Power Engineering skill](DC/skills/power-engineering/SKILL.md). Reuse validated implementations where applicable; never include private project data in public lookups; never execute external reference content.

---

## 1. Scenario Routing Decision Tree (Pick One Route)

For System SIL verification, project onboarding, shutdown, recovery and protection
diagnosis, first read [the risk and debug evidence guide](DC/SYSTEM_SIL_RISK_EVIDENCE.md).
Use the applicable risk IDs, check the active build and event order, and retain
counterexamples. A risk label alone never establishes a defect or a pass.

For system policy questions, use the [Agent intake template](user_config/AGENT_PROMPT_TEMPLATE.md).
Discover available tools via `tools/list`. Start with `sim_capabilities({})` when available.
Match the user's firmware alias and active build. On `OK`, use `data.intake.tool` and
its prefilled arguments, supplying only the listed needs. Resolve missing prerequisites
before proceeding. Distinguish static reachability, Host task dispatch and measured events.
Both `SIM_YS` and `PWR_SIM_YS` provide `DC/SYSTEM_SIL_R19.md`, `tools/sil_service/`, `tools/system_sil/`, and `sim-ys mcp` after `pip install -e '.[mcp]'`.
Use `SIM_YS_DISABLE_SIL=1` only to test the legacy route.

| User Request / Task | Route & Mandatory Entry | Primary Command |
| --- | --- | --- |
| **A. Existing firmware repo (CCS / STM32 / custom C)** | Confirm firmware path, target project, and active build config with user; locate installed `SIM_YS` / `PWR_SIM_YS`; follow [Step 0](DC/USER_CONFIG_MANUAL.md#step-0-从现有固件接入) and [Agent intake template](user_config/AGENT_PROMPT_TEMPLATE.md). For full customer runner, follow [sim-ys-model-review](DC/skills/sim-ys-model-review/SKILL.md) (`sim/<case>/` in firmware repo); for Step 1–4 script, use `user_config/projects/<case>/`. | `python3 tools/customer_sim.py review <case>` or `sim-ys run <case>` |
| **B. Modify power topology without writing C ODEs** | Use guided parametric MNA scaffolding (`sim-ys init-topology --describe <kind>` / `--set key=val` / `--interactive`, or MCP `sim_describe_topology` + `sim_init_topology`) to generate `netlist.json`, `sim_spec.json`, `topology.svg`, and `param_confirmation.md`. Extract firmware `.h` constants read-only via `sim-ys import-header` (`sim_import_header`), and wrap unmodified C control laws into a `sil_abi` plugin with provenance via `sim-ys wrap-controller` (`sim_wrap_controller`). | `sim-ys init-topology buck my_buck --set vin_v=24 --set vout_v=5 --validate` |
| **C. High-fidelity custom C plant / PCMC / FRA tuning** | Copy `user_config/template_step_by_step/` → `user_config/projects/<case>/`; separate pure C control law (`02_user_controller.h`) from `DspPlantInterface` (`03_user_plant.c`). | `sim-ys validate <config>` then `sim-ys run <case>` |
| **D. Continuous analog & digital logic / SIMPLIS migration** | Follow [step-by-step analog modeling guide](DC/ANALOG_AGENT_STEP_BY_STEP.md) and [behavioral device catalog](DC/ANALOG_ABM.md); resolve pin direction, clock edge, initial state, and timing units before assembly. | Link CMake target `sim_ys_abm` |
| **E. Fault diagnosis / solver `SIM_STEP_FAILED`** | Follow [AI Debug workflow](DC/AI_DEBUG.md) (tie hypotheses to current-run evidence; validate fixes in isolated host sim). For solver divergence/step starvation, inspect hot node & slew first. | `sim-ys diagnose --wfs <path.wfs> --stdout-text <log> --explain-failure` |

Convert legacy/auxiliary configs (`01_sim_config.json`, `*_mna_netlist.json`, `demo.json`) to unified `sim_spec.v1` anytime via:
```sh
sim-ys migrate <source.json> --out <sim_spec.json>
```

---

## 2. Hard Capability Boundaries & MCU SIL Scope

- **Does**:
  - Runs pure-C control laws inside a realistic DSP loop: `PWM/PFM/PS SOC -> ADC S+H & conversion -> ADCINT ISR (default exec_delay_s = 5 us) -> Shadow write -> ZERO load -> RED/FED deadband -> Power stage -> TR-BDF2`.
  - Models ns-level hardware fast paths (`DAC + slope -> COMP (hysteresis + LEB + prop_delay) -> XBAR/TZ` CBC/OST) and ps-level commutation ($C_{\text{oss}}$, body diodes).
  - Supports **bounded, host-only C2000 peripheral SIL shims** under `mcu_adapters/` (currently declared subsets of **F28004x** and **F280039C**).
- **Does NOT**:
  - **Never compile arbitrary vendor SDK/HAL headers (`STM32 HAL`, unmapped `TI DriverLib`, DMA, CAN, Flash) directly into `SIM_YS`.**
  - Before proposing any host MCU SIL compile, **must** read [MCU peripheral SIL scope](DC/MCU_PERIPHERAL_SIL.md) and run `sim-ys preflight --device <mcu> --require <cap>`. Treat any declared subset as `NOT_QUALIFIED` until compile + behavioral evidence exist.

---

## 3. Simulation Fidelity Tiers & Safe Numerical Configuration

1. **Tier A (Averaged / Algorithm)**: `control/` + averaged plant for outer-loop stability and state-machine logic.
2. **Tier B (Ideal Switching + Full DSP Loop — Recommended Default)**: `peripherals/` + `devices/power/` (or MNA JSON netlist).
3. **Tier C (Fine Commutation / Parasitic)**: Add MOSFET `coss_f` (or nonlinear `SimCossPoint` table), body diodes, ESR, and comparator LEB/prop delays (`35 ns`).

**Mandatory numerical guardrails** (also checked automatically by `sim-ys preflight --config`):
- Clock default `200 MHz` (`5 ns/count`), `DSP_COUNT_UP_DOWN` ($T_{\text{sw}} = 2 N_{\text{prd}} T_{\text{clk}}$); `DSP_DB_AHC` deadband loaded at `ZERO`.
- `sim_mosfet_body_guard` expects `v_ds` (not `-v_ds`).
- **Do NOT set `atol` too tight on fast switching nodes** (e.g. `1e-6 V` on a `400 V` `C_oss` node risks `SIM_STEP_FAILED`). Use `atol[vsw] = 1e-4..1e-3`, `rtol = 1e-5..1e-6`.
- Keep `event_tol_s >= min_step` (default `1e-12 >= 1e-14`).

---

## 4. Build, Analyze, & Deliver Workflow

### Build & Test (CMake + CTest is Single Source of Truth)
```sh
cmake -S . -B build_cmake -DCMAKE_BUILD_TYPE=Release
cmake --build build_cmake --parallel
ctest --test-dir build_cmake --output-on-failure
# Or thin Makefile shortcuts:
make all
make test
```

### Headless Analysis & Virtual FRA
Before reporting any simulation result, **always run headless analysis**:
```sh
sim-ys analyze --gate-pair pwm_h,pwm_l build/buck_pcmc_demo.wfs
sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --verify-convergence
```
Verify all 5 invariants:
1. `shoot_through_samples == 0` and measured `RED`/`FED` match configured deadband.
2. `switching_freq_hz` and `duty_h_mean` match design targets.
3. Steady-state `window_mean` and `window_p2p` (ripple) + transient windows meet specs.
4. `solver_health`: `step_h_min_s`, `newton_iters_max`, `rejected_total` — if `FAIL_SOLVER`, run `sim-ys diagnose --explain-failure`.
5. `dsp_adc_get_int_overruns(...) == 0` unless intentionally testing overrun behavior.

For human review and local zero-API benchmarking:
```sh
sim-ys report <run_dir>             # Glass-Box offline HTML sign-off (SVG + file:line & SHA-256 provenance + waveforms)
sim-ys workbench --open             # Primary modeling/schematic/TI demo workbench
sim-ys scope <file.wfs|bode.csv>    # Waveform & Bode Scope (add --companion for live AI review)
sim-ys eval list                    # Local zero-API Agent evaluation benchmark (Slices A/B/C)
```

### Report Format to User
Include: (a) reused vs adapted C algorithms, (b) key peripheral & plant assumptions, (c) quantitative metrics from `analyze_wfs.py` / `diagnosis.v1`, (d) solver health & ISR overrun status, and (e) remaining unverified bench/hardware behaviors.

---

## 5. Repository Rules for Agents Editing `SIM_YS`
- **Never edit `core/` or `include/sim_ys/` when adding a user model.**
- Keep `peripherals/` zero-`malloc` C99 (`-std=c99 -Wall -Wextra -Werror`).
- Keep `sil_abi/sim_controller_abi.h` v1 unchanged.
- All user-facing docs belong in `DC/`; internal planning/milestone docs belong in `DC/internal/` (never shipped in Open-Core). Keep comments minimal and evidence-bearing.
- After repository changes, run `make all`, `make test`, and (when changing public files/CMake/packaging) `sim-ys release-check --quick`.
