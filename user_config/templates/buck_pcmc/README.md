# Synchronous Buck PCMC Starter (48 V -> 12 V, Hardware Slope + COMP + XBAR)

Declarative MNA starter for a closed-loop 48 V -> 12 V / 6 A / 100 kHz synchronous Buck under **true hardware Peak Current Mode Control (PCMC)**:

- Outer voltage PI (`control.kind = "voltage_pcmc_pi"`) writes the peak-current reference to `DAC0` (`ramp_sync = "mod_on"`, `slope_v_per_s = 70 kV/s`).
- Current-sense signal `sig_id = 1` (`0.2 V/A` on `Lf`) feeds `COMP0` (`leb_s = 150 ns`, `prop_delay_s = 35 ns`) -> `XBAR pre_db_cbc_reset`, terminating every high-side pulse cleanly through deadband.
- `COMP1` (`fixed_v = 3.0 V` = 15 A) -> `XBAR post_db_ost_off` latches both gates off on overcurrent.
- Dual ADC channels (`SOC0 = Vout`, `SOC1 = iL`) are also exposed so you can swap in your own unmodified C controller via `sim-ys wrap-controller --output-target dac --attach-netlist user_config/templates/buck_pcmc/netlist.json`.

## Quick Run

```sh
sim-ys validate user_config/templates/buck_pcmc/netlist.json
sim-ys run user_config/templates/buck_pcmc/sim_spec.json --out-dir runs/buck_pcmc_demo --open
```

## Expected Steady-State Metrics

- `vout_mean`: ~12.0 V (within 11.7..12.3 V)
- `vout_p2p`: <= 0.25 V
- `shoot_through`: 0 samples, `isr_overruns`: 0, `ost_latched`: 0

## Pitfalls & Modeling Assumptions

- Keep slope compensation `slope_v_per_s >= 0.5 * (Vout / Lf) * sense_gain` when duty approaches or exceeds 50% to avoid sub-harmonic oscillation.
- Keep `leb_s` (default 150 ns) long enough to blank the turn-on current spike; bind `bind_leb_mod_id` to the active PWM modulator.
- When replacing the built-in outer PI with a custom C controller via `sim-ys wrap-controller --output-target dac`, match `u_min`/`u_max` to the DAC voltage scale.

## Parametric Scaffolding

```sh
sim-ys init-topology buck_pcmc my_pcmc --set vin_v=24 --set vout_v=5 --set iout_a=4 --set fsw_hz=200kHz --validate
```
