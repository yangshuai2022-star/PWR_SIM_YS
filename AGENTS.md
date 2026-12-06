# SIM_YS — AI Agent Operation Guide

`SIM_YS` is a license-free, pure-C99 variable-step stiff ODE (`TR-BDF2`) + Superdense-Time hybrid event simulator, paired with a chip-agnostic **DSP digital-control peripheral behavioral layer** (`peripherals/`) and a `.wfs` waveform archive/scope toolchain (`tools/`, `scope/`).

This file is the step-by-step operating manual for **AI Agents** helping power-electronics engineers migrate firmware, assemble closed-loop simulations, run builds, analyze `.wfs` waveforms, and deliver verified engineering reports.

> **First Entry Point for New User Models & Configs (`user_config/`)**:
> For a new user model, copy the applicable files from `user_config/template_step_by_step/` into the customer DSP repository under `sim/<case>/`, or use `user_config/projects/<project_name>/` for a repository example. Reuse the customer's existing project on later reviews. Keep its parameters, control code, plant assembly and run automation together. Never edit `core/` or `include/sim_ys/` when adding a user model.
>
> For a customer handoff, follow [the Agent intake prompt](user_config/AGENT_PROMPT_TEMPLATE.md) and [the review skill](DC/skills/sim-ys-model-review/SKILL.md). The Agent reads the customer's materials, fills the intake, and runs `tools/customer_sim.py review`. Give the customer the generated HTML and explain any assumptions in their terms. After they approve the displayed revision, run that revision and return the measured results and function-call evidence.

---

For a topology/specification review, editable component parameters, schematic confirmation and traceable time-domain or frequency-response runs, use the repository skill [sim-ys-model-review](DC/skills/sim-ys-model-review/SKILL.md). Use the customer project workbench for synchronous Buck voltage/peak-current and asynchronous Boost voltage control. Electrical pins, controller bindings and the requested injection/measurement are reviewed together.

For continuous analog and digital logic cases, follow the [step-by-step analog modeling guide](DC/ANALOG_AGENT_STEP_BY_STEP.md) from intake through review and headless verification. The [behavioral device catalog](DC/ANALOG_ABM.md) links each family to its public header, configuration ranges and runnable examples. Resolve pin direction, clock edge, initial state and timing units there before assembling a customer circuit.

## 0. What `SIM_YS` Does vs Does NOT Do

- **Does**:
  - Runs the user's real C control algorithm inside a realistic DSP software-hardware loop:
    `PWM/PFM/PS SOC trigger -> ADC S+H & conversion delay -> ADCINT ISR (with configurable exec_delay_s, default 5 us) -> Shadow write -> ZERO-point load -> Complementary RED/FED deadband -> Power stage -> TR-BDF2`.
  - Models ns-level hardware-in-the-loop fast paths: `DAC + periodic slope compensation -> COMP (hysteresis + LEB + prop_delay) -> XBAR/TZ` (`Pre-DB` CBC reset/set/toggle or `Post-DB` OST latch-off).
  - Resolves $C_{\text{oss}}$, body diodes, and dead-time commutation down to ps precision while taking larger steps across smooth intervals.
- **Does NOT**:
  - Compile or emulate vendor peripheral registers bit-for-bit (`STM32 HAL`, `TI DriverLib`, DMA, CAN, Flash). **Never attempt to compile vendor register headers directly into `SIM_YS`.** Instead, separate the pure-C control law and map register writes to `peripherals/dsp_subsystem.h`.

---

## 1. Choose Simulation Fidelity Tier

1. **Tier A — Pure Algorithm / Cycle-Averaged Loop**: Use `control/` + averaged plant equations (`DspPlantInterface` without fast switching edges) for outer-loop stability and state-machine logic.
2. **Tier B — Ideal Switching + Full DSP Peripheral Loop (Recommended Default)**: Use `peripherals/` (`PWM`/`PFM`/`Phase-Shift`, `ADC`, `DAC+Ramp`, `COMP`, `XBAR/TZ`) + `devices/power/` for PCMC, PFM LLC, PSFB/DAB, dead-time, and ISR timing checks.
3. **Tier C — Fine Commutation / Parasitic Verification**: Add MOSFET `coss_f` (or nonlinear `SimCossPoint` table), body diodes, ESR, and comparator LEB/propagation delays (`35 ns`) as shown in `topologies/buck_pcmc/buck_pcmc_demo.c`.

---

## 2. Step-by-Step Integration Workflow

### Step 1: Separate User Firmware into 3 Clean Parts
1. **Keep unchanged**: Pure C control math (`PI/PR`, soft-start, mode state machines, fault counters).
2. **Translate peripheral calls** to `peripherals/dsp_subsystem.h` (detailed C2000 / STM32G474 mapping tables are in `DC/AGENT_WORKFLOW_GUIDE.md`):
   - ePWM / HRTIM period & duty (`pcmd` in `[0, 1]`, direct clamp `clamp(pcmd, min_duty, max_duty)`): `dsp_pwm_config`, `dsp_pwm_set_pcmd`, `dsp_mod_set_deadband`.
   - PFM / variable frequency (`pcmd` in `[0, 1]` maps `min_pwm_count -> max_pwm_count`): `dsp_pfm_config`, `dsp_pfm_set_pcmd`, `dsp_pfm_set_duty`.
   - Phase-Shift (`PWMA H/L` & `PWMB H/L`, `UNIDIR [0,1]` or `BIDIR [-1,1]`): `dsp_ps_config`, `dsp_ps_set_pcmd`.
   - ADC SOC & EOC Interrupt (`exec_delay_s` defaults to `5e-6` s): `dsp_adc_config_soc`, `dsp_adc_bind_int`, `dsp_adc_read_raw/pu/phys`.
   - Slow Timer ISR: `dsp_timer_config`.
   - DAC + Slope + COMP + XBAR: `dsp_dac_config`, `dsp_comp_config`, `dsp_xbar_bind`, `dsp_tz_bind_int`.
3. **Build the plant** using `DspPlantInterface`:
   - `eval_rhs_jac(plant_ctx, t, x, f_out, jac_out)` reading `dsp_mod_get_h(dsp, ch)` / `dsp_mod_get_l(dsp, ch)` (and `dsp_ps_get_b_h/l` for Phase-Shift).
   - `eval_plant_guards(plant_ctx, t, x, g_out)` for diode/MOSFET body-diode knees (`sim_mosfet_body_guard` expects `v_ds`, not `-v_ds`).
   - `eval_signals(plant_ctx, t, x, sig_bus, sig_cap)` — **single shared signal bus** read automatically by both ADC SOCs and COMP guards.

### Step 2: Configure Parameters Safely
- **Clock & Count Mode**: Default `200 MHz` (`5 ns/count`), `DSP_COUNT_UP_DOWN` ($T_{\text{sw}} = 2 N_{\text{prd}} \cdot T_{\text{clk}}$). Switch to `DSP_COUNT_UP` ($T_{\text{sw}} = N_{\text{prd}} \cdot T_{\text{clk}}$) if edge-aligned.
- **Deadband**: Default `DSP_DB_AHC` (Active-High Complementary), `RED`/`FED` in counts, loaded at `ZERO`. Runtime changes use `dsp_mod_set_deadband`.
- **Solver Tolerances (`SimSolverConfig`)**:
  - Start from `sim_solver_default_config()`.
  - **Do NOT set `atol` too tight on fast switching nodes** (e.g., `1e-6 V` on a `C_oss` node with `400 V` swings can force steps below `min_step` and return `SIM_STEP_FAILED`). Use `atol[vsw] = 1e-4`..`1e-3`, `rtol = 1e-5`..`1e-6`.
  - Keep `event_tol_s >= min_step` (default `1e-12 >= 1e-14`).

### Step 3: Compile & Run
Build all C99 targets and run the reference Buck PCMC demo:
```sh
make all
./build/test_dsp_peripherals
./build/buck_pcmc_demo --wfs-out build/buck_pcmc_demo.wfs
```
Template compile command for a custom topology `my_sim.c`:
```sh
cc -O3 -std=c99 -Wall -Wextra -Werror \
  -Icore/linalg -Icore/ode -Icore/wfs_writer -Icore/config \
  -Idevices/power -Idevices/analog -Idevices/logic \
  -Icontrol/filters -Icontrol/compensators -Icontrol/threephase \
  -Iperipherals \
  my_sim.c core/linalg/*.c core/ode/*.c core/wfs_writer/*.c \
  devices/power/*.c control/compensators/*.c peripherals/*.c \
  -lm -lz -o build/my_sim
```
Always run simulation binaries with a reasonable wall-clock timeout and check exit code `0`.

### Step 4: Analyze Waveforms & Solver Health Headlessly
Before summarizing results to the user, **always run `tools/analyze_wfs.py`**:
```sh
python3 tools/analyze_wfs.py --gate-pair pwm_h,pwm_l build/buck_pcmc_demo.wfs
python3 tools/analyze_wfs.py --json --t-start 0.008 --t-stop 0.010 build/buck_pcmc_demo.wfs
```
Verify:
1. `shoot_through_samples == 0` and `min_deadtime_red_ns` / `min_deadtime_fed_ns` match configured `RED`/`FED`.
2. `switching_freq_hz` and `duty_h_mean` match design targets.
3. Steady-state `window_mean` and `window_p2p` (ripple) meet specs; check transient windows around load steps or soft-start.
4. `solver_health`: inspect `step_h_min_s`, `newton_iters_max`, `rejected_total` — distinguish circuit oscillation from solver step starvation.
5. `dsp_adc_get_int_overruns(...) == 0` unless intentionally testing ISR overrun behavior.

### Step 5: Launch Waveform Scope for Human Review
```sh
python3 tools/open_scope.py build/buck_pcmc_demo.wfs
# Virtual FRA Bode CSV also opens directly inside the same Scope window:
python3 tools/open_scope.py build/buck_vmc_loop_after.csv
```
Recommend the user inspect: (1) Overview / soft-start + load-step envelope, (2) Steady-State zoomed 3–5 switching cycles, (3) Dead-time / commutation edge zoom + `Solver Diag` page, and (4) Bode magnitude/phase & `Fc/PM/GM/Ms/Mt` annotations when reviewing FRA sweeps (`tools/fra_sweep.py`).

### Step 5b: Virtual FRA & Exact `H(z)` Verification (`buck_vmc` Reference)
- C99 quadrature demodulator (`peripherals/dsp_fra_probe.[ch]`) + `DspWarmCheckpoint` (`dsp_sim_run_checkpoint` / `dsp_sim_resume`) measure `COMPLETE_LOOP` or `PLANT` frequency response with 3x3 least-squares demodulation.
- Run Buck VMC open-loop / closed-loop (`./build/buck_vmc_sim --mode open-loop|closed-loop`) or multi-core FRA + auto-design (`tools/fra_sweep.py --mode complete_loop --auto-design`). Exact `SimDiscreteTf` (`control/compensators/discrete_tf.[ch]`) enforces ISR rate consistency (`sim_dtf_validate_fs`) and replays `power_control_tools` `H(z)` / C99 headers directly.

### Step 6: Report Format to User
Include: (a) which user C algorithms were reused vs adapted, (b) key peripheral & plant assumptions, (c) quantitative metrics from `analyze_wfs.py`, (d) solver health & ISR overrun status, and (e) remaining unverified bench/hardware behaviors.

---

## 3. Repository Rules for Agents Editing `SIM_YS`
- Keep `peripherals/` zero-`malloc` C99 (`-std=c99 -Wall -Wextra -Werror`).
- Keep `sil_abi/sim_controller_abi.h` v1 unchanged.
- All project prose documents belong in `DC/` (`DC/AGENT_WORKFLOW_GUIDE.md`); keep comments minimal and evidence-bearing.
- Run `make all` and `make test` after changes (use `$HOME/Applications/Python_Envs/power-tools-py312/bin/python` if system `python3` lacks `PySide6`/`scipy`).
