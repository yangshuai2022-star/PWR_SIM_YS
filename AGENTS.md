# SIM_YS — AI Agent Operation Guide

`SIM_YS` is a pure-C99 variable-step stiff ODE (`TR-BDF2`) + Superdense-Time hybrid event simulator paired with a chip-agnostic **DSP digital-control peripheral behavioral layer** (`peripherals/`), declarative MNA netlists, and a `.wfs` waveform archive/scope toolchain.

---

## 0. First run and tool selection

For a **public PWR_SIM_YS first run**, follow this section before considering the engineering workflows below. Stay in the checkout root. Use the existing environment if healthy. The public binaries target Windows 11 x64 and Apple Silicon macOS. Check the host architecture, runner and matching library first. If missing, report the gap and see [setup recovery](DC/SETUP_GUIDE.md#recovery). Do not mix binary versions or assume a development-only service exists.

1. Review the setup script. Use Python 3.10+ (3.12 recommended). With installation authorized, use `./setup_env.sh --headless` on macOS or `.\setup_env.ps1 -Headless` in PowerShell. Omit the headless flag for desktop Scope. Optional mirror flags are `--cn` and `-CN`. Missing GUI packages alone do not require reinstalling a headless environment.
2. Use the repository CLI (`.venv/bin/sim-ys` or `.\.venv\Scripts\sim-ys.exe`) for `preflight`. On failure, record the command, error and first missing dependency. Avoid changes to client settings, the global environment or existing output files.
3. For a smoke test use the [prebuilt Buck commands](DC/SETUP_GUIDE.md#step). Write a fresh WFS, analyze 5–7 ms and 7–8 ms separately, then report the measured minimum, steady mean, ripple, gate overlap sample count with window, and artifact path. Never use README numbers as a substitute for a run. This path needs neither a C compiler nor MCP registration.
4. For MCP use `sim-ys mcp doctor` and `sim-ys mcp config --client all --profile core` (11 AI-native tools via `SIM_YS_MCP_PROFILE=core`; omit `--profile core` for the full tool catalog). Preview `sim-ys mcp install --client cursor --profile core` without `--apply`. Discover available tools via `tools/list` after client initialization. If MCP is unavailable, use CLI commands and say which path actually ran.

| Task | Entry point | If blocked |
| --- | --- | --- |
| Overview & ROIs (L0) | `sim_brief(target)` / `sim-ys brief <run:id\|wfs>` | Budgeted `<= 3.5 KB` verdict, trust, `crime_scene`, ranked ROIs, and next queries. |
| Inspect ROI (L1) | `sim_inspect_roi(target, roi)` / `sim-ys inspect <run:id\|wfs> --roi <id>` | Budgeted `<= 4 KB` stats, deadband/shoot-through, cycle trends, sparkline, and `<= 16` events. Optional PNG card via `sim_render_card` / `--render-card`. |
| Drill waveform (L2) | `sim_slice(target, roi, points=64)` / `sim-ys slice <run:id\|wfs> --roi <id>` | Peak-preserving downsampled columnar samples (`<= 6 KB`). |
| Compare A/B runs | `sim_diff(baseline, candidate)` / `sim-ys diff run:prev run:latest` | Delta-only summary (`<= 3 KB`). For full-mode ledger review, use `sim_compare` / `sim_pack_review`. |
| Read exact window | `sim_inspect_window(wfs_path, t_start_s, t_stop_s)` | Accepts `run:<id>` or file path; seconds. Omit `signals` for channel IDs. |
| Run editable C | `sim_validate` then `sim_run(project_dir, scenario_id)` | Read IDs from `sim_spec.json`. Check compiler availability. Keep locked hardware and assertions unchanged. |
| List run handles | `sim_runs()` / `sim-ys runs list` | Aliases: `run:latest`, `run:prev`, or `run:<id>`. |

### AI-Native Progressive Context Protocol (CLI & MCP)

To avoid flooding Agent context windows with large `.wfs` waveforms or logs, always follow this order:
1. Run with `sim-ys run <target> --agent` (or MCP `sim_run` / `sim_run_matrix`), which applies SI unit sanity guardrails and registers a `run:<id>` handle (`run:latest`, `run:prev`).
2. Read L0 `brief` (`<= 3.5 KB`) first. On `FAIL_SOLVER`, inspect `crime_scene` (`*.wfs.crime_scene.json`) before guessing circuit issues.
3. Drill into one ROI via L1 `inspect` (`<= 4 KB`; add `--render-card <png>` or `sim_render_card` for visual inspection).
4. Fetch numeric samples only via L2 `slice` (`<= 6 KB`, peak-preserving) when needed.
5. After editing parameters, compare with `diff run:prev run:latest` (`<= 3 KB`).
6. Hand off to human review with `sim-ys scope run:latest --roi <id> --cursors` (auto-popup analysis dialogs are **off by default**; pass `--view <xy|overlay|trends> --popup` only when explicitly requested).

For `FAIL_SOLVER`, check `solver_trust.notes` for build failures before diagnosing the circuit. Distinguish execution errors, failed assertions and solver trust. Preserve warnings and convergence status. State what remains unverified on hardware. Share only redacted public reproductions with user authorization.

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
Check `DC/SYSTEM_SIL_R19.md` and the local tool catalog for System SIL availability. Some distributions omit the backend.
Use `SIM_YS_DISABLE_SIL=1` only to test the legacy route.

| User Request / Task | Route & Mandatory Entry | Primary Command |
| --- | --- | --- |
| **A. Existing firmware repo (CCS / STM32 / custom C)** | Confirm firmware path, target project, and active build config with user; locate installed `SIM_YS` / `PWR_SIM_YS`; follow [Step 0](DC/USER_CONFIG_MANUAL.md#step-0-从现有固件接入) and [Agent intake template](user_config/AGENT_PROMPT_TEMPLATE.md). For full customer runner, follow `DC/skills/sim-ys-model-review/SKILL.md` when present (`sim/<case>/` in firmware repo); for Step 1–4 script, use `user_config/projects/<case>/`. | `python3 tools/customer_sim.py review <case>` or `sim-ys run <case>` |
| **B. Modify power topology without writing C ODEs** | Use guided parametric MNA scaffolding (`sim-ys init-topology --describe <kind>` / `--set key=val` / `--interactive`, or MCP `sim_describe_topology` + `sim_init_topology`) to generate `netlist.json`, `sim_spec.json`, `topology.svg`, and `param_confirmation.md`. Extract firmware `.h` constants read-only via `sim-ys import-header` (`sim_import_header`), and wrap unmodified C control laws into a `sil_abi` plugin with provenance via `sim-ys wrap-controller` (`sim_wrap_controller`). | `sim-ys init-topology buck my_buck --set vin_v=24 --set vout_v=5 --validate` |
| **C. High-fidelity custom C plant / PCMC / FRA tuning** | Copy `user_config/template_step_by_step/` → `user_config/projects/<case>/`; separate pure C control law (`02_user_controller.h`) from `DspPlantInterface` (`03_user_plant.c`). | `sim-ys validate <config>` then `sim-ys run <case>` |
| **D. Continuous analog & digital logic / SIMPLIS migration** | Follow [step-by-step analog modeling guide](DC/ANALOG_AGENT_STEP_BY_STEP.md) and [behavioral device catalog](DC/ANALOG_ABM.md); resolve pin direction, clock edge, initial state, and timing units before assembly. | Link CMake target `sim_ys_abm` |
| **E. Fault diagnosis / solver `SIM_STEP_FAILED`** | Where available, follow `DC/AI_DEBUG.md`. Check `sim-ys brief <target>` first for `crime_scene.json` (hot node, residual, chatter, step collapse), then tie hypotheses to current-run evidence and validate fixes in isolated host simulation. | `sim-ys brief <run:id\|*.crime_scene.json>` then `sim-ys diagnose --wfs <path.wfs> --stdout-text <log> --explain-failure` |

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
Before reporting any simulation result, **always run headless analysis** (prefer the budgeted progressive protocol below to keep context small):
```sh
sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --agent
sim-ys brief run:latest
sim-ys inspect run:latest --roi steady_state
sim-ys slice run:latest --roi steady_cycles --points 64
sim-ys diff run:prev run:latest
# Full diagnostic / legacy checks when needed:
sim-ys analyze --gate-pair pwm_h,pwm_l build/buck_pcmc_demo.wfs
sim-ys run user_config/projects/demo_buck_48v12v/sim_spec.json --verify-convergence
```
Verify all 5 invariants:
1. `shoot_through_samples == 0` and measured `RED`/`FED` match configured deadband.
2. `switching_freq_hz` and `duty_h_mean` match design targets.
3. Steady-state `window_mean` and `window_p2p` (ripple) + transient windows meet specs.
4. `solver_health`: `step_h_min_s`, `newton_iters_max`, `rejected_total` — if `FAIL_SOLVER`, check `sim-ys brief` (`crime_scene.json`) and run `sim-ys diagnose --explain-failure`.
5. `dsp_adc_get_int_overruns(...) == 0` unless intentionally testing overrun behavior.

For human review and local zero-API benchmarking:
```sh
sim-ys scope run:latest --roi <id> --cursors   # Deep-link Scope (auto-popup dialogs OFF by default; add --view <xy|overlay|trends> --popup if requested)
sim-ys report <run_dir>                        # Glass-Box offline HTML sign-off (SVG + file:line & SHA-256 provenance + waveforms)
sim-ys workbench --open                        # Primary modeling/schematic/TI demo workbench
sim-ys scope <file.wfs|bode.csv>               # Waveform & Bode Scope (add --companion for live AI review)
sim-ys eval list                               # Local zero-API Agent evaluation benchmark (Slices A/B/C)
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
