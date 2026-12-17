# Three-phase two-level inverter starter

Open-loop declarative MNA starter for a **three-phase two-level (six-switch) inverter**: 200 V DC bus, three `halfbridge` legs driven by 100 kHz PWM carriers at **0°/120°/240°** phase offset (`phase_deg`), feeding a star RL load (1 mH + 2 Ω per phase, neutral referenced through 1 MΩ).

## Files

- `netlist.json` — `Vdc=200 V`, `LegA/LegB/LegC` (`halfbridge`, `mod_ch` 0/1/2), `La/Lb/Lc` (1 mH, 50 mΩ), `Ra/Rb/Rc` (2 Ω), `Rn` (1 MΩ neutral reference); probes `vout_v` (Vab line-line), `vphase_a_v`, `il_a`, `il_b`, `ga_h`/`gb_h`/`gc_h`.
- `sim_spec.json` — 0.5 ms scenario, steady window 0.3–0.5 ms, hard assertions on line-line mean/ripple, shoot-through and ISR overruns.
- `README.md` — this file.

## Run

```sh
sim-ys validate user_config/templates/inverter3ph/netlist.json
sim-ys run user_config/templates/inverter3ph/netlist.json --t-stop 0.0005 --wfs-out out/inverter3ph.wfs
sim-ys run user_config/templates/inverter3ph/sim_spec.json --out-dir runs/inverter3ph_demo
```

## Expected behavior

Measured with the Release runner (0.5 ms, steady window 0.3–0.5 ms):

| Metric | Value |
| --- | --- |
| `vout_mean` (Vab line-line) | ≈ -1.1 V (near zero under balanced 50% duty) |
| `vout_p2p` | ≈ 400 V (line-line swings between ±200 V) |
| `shoot_through` / `isr_overruns` | 0 / 0 |
| Solver steps | ≈ 30k |

Gate rising edges on `ga_h`/`gb_h`/`gc_h` are separated by one third of the 10 µs PWM period (≈3.33 µs), confirming the carrier phase offsets.

## PWM phase offset

`dsp_bindings.modulators[i].phase_deg` (0 ≤ phase_deg < 360, PWM only) delays the first cycle of that modulator by `phase_deg/360 × period`; subsequent cycles keep the same offset. The model is a sampled power-stage slice, not a specific commercial modulator implementation.

## Assumptions and pitfalls

- **Open-loop 50% duty:** no voltage/current loop, no dead-time compensation, no SPWM/SVPWM; the line-line waveform is a six-step-like square wave. Add a control mode or C plugin for closed-loop or SVM.
- **No ADC/current sensors:** `ga_h`/`gb_h`/`gc_h` probes are for timing checks; for current-mode/servo control add `signals`/`adc` and a controller or plugin.
- **Star neutral:** `Rn=1 MΩ` gives the floating star point a DC reference; for a grounded-neutral load connect `n` directly to `0` and remove `Rn`.
- **Precharge:** inductor currents start at 0; the first 0.3 ms include the RL start-up. For pure steady-state start, set `i_init` on each phase inductor.
- **Not Vienna / multilevel:** a Vienna rectifier or 3-level NPC needs additional diodes/clamped switches and a different modulation; this starter is the two-level six-switch building block.
