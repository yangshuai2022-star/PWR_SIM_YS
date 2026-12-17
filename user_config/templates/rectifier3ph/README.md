# Three-phase six-pulse diode rectifier starter

Open-loop declarative MNA starter for a **three-phase 50 Hz, 230 Vrms phase-to-neutral, six-pulse diode bridge** feeding a precharged 1 mF / 300 Ω DC load.

## Files

- `netlist.json` — `sim_ys.mna_netlist.v1`; three `vac` sources (0°/-120°/+120°), line inductors `La/Lb/Lc` (1 mH, 20 mΩ), six `diode` elements (`D1..D6`), `Cout` (1 mF, 20 mΩ ESR) and `Rload` (300 Ω).
- `sim_spec.json` — `sim_ys.sim_spec.v1`; 20 ms scenario, steady window 15–20 ms, hard assertions on output mean/ripple and shoot-through/ISR overruns.
- `README.md` — this file.

## Run

```sh
sim-ys validate user_config/templates/rectifier3ph/netlist.json
sim-ys run user_config/templates/rectifier3ph/netlist.json --t-stop 0.02 --wfs-out out/rectifier3ph.wfs
sim-ys run user_config/templates/rectifier3ph/sim_spec.json --out-dir runs/rectifier3ph_demo
```

The netlist run also renders a topology-review SVG (`build/topology_review/rectifier3ph.svg` by default).

## Expected behavior

Measured with the Release `mna_netlist_runner` (0.02 s, steady window 0.015–0.020 s):

| Metric | Value |
| --- | --- |
| `vout_mean` | ≈ 513.7 V |
| `vout_p2p` | ≈ 17.1 V |
| `shoot_through` / `isr_overruns` | 0 / 0 |
| Solver steps | ≈ 4.2k (no error/newton rejects; event rejects at diode commutations) |

The DC link precharge is 540 V so the first 15 ms are not dominated by the RC start-up. The 6-pulse ripple frequency is 300 Hz (6 × 50 Hz); 1 mF and 300 Ω give the ≈17 V ripple above.

## Assumptions and pitfalls

- **Four-wire equivalent:** all three `vac` sources and the DC negative share node `0`. For a floating three-wire source, add a neutral reference or a high-value bleed resistor and re-check topology.
- **Open-loop diode bridge:** no gate drive, no control, no PFC. `shoot_through=0` is structural (no active switches), but the same harness and assertions are useful as a baseline before adding switches.
- **Ideal-ish devices:** `diode` uses PWL `vf=0.8 V`, `g_on=50 S`, `g_off=1e-9 S`; line inductance and ESR are the only parasitics. Add source impedance/snubbers or a diode reverse-recovery model when matching a specific bench.
- **Precharged link:** `Cout.v_init=540 V`; if you change the source amplitude/load, recompute or remove the precharge and extend `t_stop_s`.
- **Not Vienna / active front end:** a Vienna rectifier needs bidirectional switches and phase-shifted gate modulation; the current `mna_netlist_runner` PWM binding has no phase-offset field for three-phase interleaving. This starter is the passive three-phase bridge building block.
- The neutral of the `vac` sources and the DC return are both ground; the `D1/D3/D5` upper and `D4/D6/D2` lower diodes form the standard six-pulse bridge.

## Extension ideas

- Replace `D1..D6` with `mosfet`/`halfbridge` stages and add `voltage_pi`/`voltage_pfm_pi` or a C controller plugin for an active front end.
- Add a `resistor_step` or `cpl` load for a load-step/constant-power transient.
- Add phase-current probes (`il_a`, `il_b`, `il_c`) for THD/unbalance analysis in Scope.
