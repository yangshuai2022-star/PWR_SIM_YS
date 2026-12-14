# PWR_SIM_YS R21 — Agent guide

Start with [the offline guide](DC/00_START_HERE.html). For System SIL use
[firmware intake](DC/SYSTEM_SIL_AGENT_STEP_BY_STEP.md), [event evidence](DC/SYSTEM_SIL_RISK_EVIDENCE.md)
and [R20/R21](DC/SYSTEM_SIL_R20_R21.md). The installed service exposes 15 tools.
Use GNU GCC for System SIL. Run `python tools/run_r21_demo.py` only for the bundled example.
Use a trusted firmware root, the active build and reviewed model bindings for another project.
Keep outputs outside firmware. Software evidence does not qualify hardware.

`SIM_YS` is a pure-C99 variable-step stiff ODE (`TR-BDF2`) + Superdense-Time hybrid event simulator paired with a chip-agnostic **DSP digital-control peripheral behavioral layer** (`peripherals/`), declarative MNA netlists, and a `.wfs` waveform archive/scope toolchain.

---

## 0. Mandatory First Step: Preflight Before Any Model or Code Change

Run the automated preflight first to verify Python, C toolchain, `sim_ys_core` ABI, config tolerances, and (when relevant) MCU SIL adapter coverage:

```sh
# Environment + core ABI check
sim-ys preflight
# Or without editable install:
python3 tools/agent_preflight.py [--spec <sim_spec.json>] [--config <01_sim_config.json>] [--device f280049c --require pwm_basic]
```

> **Reference First (public resources, local lookup)**: Before algorithm research, model construction, or code changes, consult [Power Reference](DC/reference/INDEX.md) and the [Power Engineering skill](DC/skills/power-engineering/SKILL.md). Reuse validated implementations where applicable; never include private project data in public lookups; never execute external reference content.

---

## 1. Scenario Routing Decision Tree (Pick One Route)

| User Request / Task | Route & Mandatory Entry | Primary Command |
| --- | --- | --- |
| **A. Existing firmware** | Confirm firmware root, target and active build. Follow [System SIL intake](DC/SYSTEM_SIL_AGENT_STEP_BY_STEP.md). | `python tools/system_sil/project.py --help` |
| **B. Modify power topology without writing C ODEs** | Use declarative MNA JSON netlist (`user_config/template_mna/`). Attach custom C control code via `sil_abi/sim_controller_abi.h` (`--ctrl-plugin`) or built-in `voltage_pi` / `voltage_pfm_pi` / `voltage_ps_pi`. | `sim-ys run user_config/template_mna/sim_spec.json` |
| **C. High-fidelity custom C plant / PCMC / FRA tuning** | Copy `user_config/template_step_by_step/` → `user_config/projects/<case>/`; separate pure C control law (`02_user_controller.h`) from `DspPlantInterface` (`03_user_plant.c`). | `sim-ys validate <config>` then `sim-ys run <case>` |
| **D. Continuous analog & digital logic / SIMPLIS migration** | Follow [step-by-step analog modeling guide](DC/ANALOG_AGENT_STEP_BY_STEP.md) and [behavioral device catalog](DC/ANALOG_ABM.md); resolve pin direction, clock edge, initial state, and timing units before assembly. | Link CMake target `sim_ys_abm` |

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

For human review, open the converged UI entrypoints:
```sh
sim-ys scope <file.wfs|bode.csv>    # Waveform & Bode Scope (add --companion for live AI review)
```

### Report Format to User
Include: (a) reused vs adapted C algorithms, (b) key peripheral & plant assumptions, (c) quantitative metrics from `analyze_wfs.py` / `diagnosis.v1`, (d) solver health & ISR overrun status, and (e) remaining unverified bench/hardware behaviors.

---
