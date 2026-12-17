# `buck/` — 48 V → 12 V / 6 A synchronous Buck (closed-loop, 0.6 ms)

Minimal voltage-mode synchronous Buck starter: `voltage_pi` at 100 kHz with a 12-bit ADC on `vout`, 50 ns deadtime per edge, 22 µH / 220 µF output filter and a 2 Ω load (6 A). The circuit is precharged to its 12 V steady-state operating point so the scenario finishes in 0.6 ms without a start-up transient.

## Topology

```
48 V ── HB1 (Q1/Q2, 100 kHz, 50 ns deadtime) ── sw ── Lf 22 µH ── vout ── Rload 2 Ω
                                                          │              │
                                                        Cout 220 µF    ADC (12-bit, 0–24 V)
```

- `Vin` 48 V with 5 mΩ series resistance; `HB1` half-bridge (`g_on=50`, `coss_f=500 pF`); `Lf` 22 µH, 20 mΩ DCR; `Cout` 220 µF, 25 mΩ ESR; `Rload` 2 Ω.
- `voltage_pi`: `ref_v = start_ref_v = 12 V`, `kp = 0.002`, `ki = 45`, 5 µs ISR execution delay, PWM `min_duty = 0.02`, `max_duty = 0.90`.
- `signals[0]` is `vout` (gain 1.0) feeding ADC SOC0, triggered by SOCA at counter zero.

## Files

| File | Purpose |
| --- | --- |
| `netlist.json` | `sim_ys.mna_netlist.v1` circuit, DSP bindings, control and probes. |
| `sim_spec.json` | `sim_ys.sim_spec.v1` scenario (`nominal`, 0.6 ms), locked hardware, `control.kp` / `control.ki` tunables and hard assertions. |
| `README.md` | This guide. |

## Run from the repo root

```sh
# Validate netlist (schema + cross-field + C topology check) and spec
sim-ys validate user_config/templates/buck/netlist.json
sim-ys validate user_config/templates/buck/sim_spec.json

# Short netlist run (0.6 ms), waveform export and topology-review SVG
sim-ys run user_config/templates/buck/netlist.json --t-stop 0.0006 \
  --steady-start 0.0004 --steady-stop 0.0006 --wfs-out out/buck.wfs

# Scenario run with assertions and diagnosis.v1
sim-ys run user_config/templates/buck/sim_spec.json --out-dir runs/buck_demo
```

If `sim-ys` is not on `PATH`, use `.venv/Scripts/sim-ys.exe` (Windows) or `.venv/bin/sim-ys` (macOS/Linux). The pure-Python fallbacks are `python tools/validate_mna_netlist.py user_config/templates/buck/netlist.json --no-topology` and `python tools/validate_sim_spec.py user_config/templates/buck/sim_spec.json`.

To create an editable project copy:

```sh
sim-ys init-topology buck user_config/projects/my_buck
python tools/init_topology.py buck user_config/projects/my_buck --validate
```

`init_topology` rewrites `runner.config_path` and the README paths to the new directory; `--force` overwrites an existing scaffold.

## Expected result

Measured with `build_cmake/bin/mna_netlist_runner.exe` (Release) for `nominal`; `sim-ys run .../buck/sim_spec.json` returns `verdict=PASS` and `finite=1`, `shoot_through=0`, `isr_overruns=0`.

| Quantity | Measured | `sim_spec.json` assertion |
| --- | --- | --- |
| `t_stop` | 0.6 ms (1201 samples at 0.5 µs) | — |
| steady window | 0.4–0.6 ms | — |
| `vout_mean` | **11.993 V** | between 11.7 and 12.3 V (hard) |
| `vout_p2p` (steady window) | **0.106 V** | ≤ 0.25 V (hard) |
| `vout` min / max in window | 11.933 / 12.039 V | — |
| `vout` min / max full record | 11.932 / 12.043 V | — |
| inductor current `iL` | mean 6.00 A, ripple 4.15 A pk-pk | — |
| PWM duty | mean 0.2599 (measured high-side 0.2549 with 50 ns deadtime) | — |
| switching frequency / deadtime | 100 kHz / 50 ns per edge | — |
| `shoot_through` / `isr_overruns` | 0 / 0 | `== 0` (hard) |
| solver trust | `DEGRADED` (switching-event rejects; `verdict=PASS`) | — |

The run takes about 0.03 s (runner) plus ~0.3 s for `sim-ys run` validation/diagnosis.

## Assumptions and pitfalls

- **Precharged operating point.** `Lf i_init = 6 A`, `Cout v_init = 12 V` and `init_pcmd = 0.2599` (the measured 12 V / 2 Ω duty) are consistent steady-state values. If you change `Vin`, `Rload` or `ref_v`, the precharge no longer matches and the first ~0.5 ms shows a transient plus PI oscillation; either update the initial values or run longer (see below).
- **Short run, slow loop.** The baseline PI (`kp=0.002`, `ki=45`) has low bandwidth by design. A load step from 4 Ω to 2 Ω dips `Vout` by about 1 V and needs roughly 1.5 ms to recover; the reference `user_config/template_mna` runs 10 ms with a 4 → 2 Ω step at 5.5 ms. If you add a load step here, extend `t_stop_s`, relax `vout_p2p`/`vout_min`, or retune within the `tunable_surface` bounds (`kp` 0.0005–0.02, `ki` 10–120) and re-check stability.
- **Deadtime accounting.** The PWM command is `0.2599`, but the measured high-side gate duty is 0.2549 because 50 ns is removed at each edge (10 counts at 5 ns/count at 200 MHz). This is normal for the complementary half-bridge model.
- **Idealised devices.** The half-bridge uses `g_on=50` (20 mΩ on-resistance) and a fixed 500 pF `coss_f`, with no package inductance or thermal network. Inductor ripple of ~4.2 A pk-pk is expected for 22 µH at 100 kHz and 48 V input.
- **Steady-window metrics.** `vout_mean`/`vout_p2p` in the assertions come from the 0.4–0.6 ms window. Full-record assertions such as `vout_min`/`vout_max` would need different limits if you change precharge or run longer.
- **Solver trust.** `DEGRADED` is expected for a switching netlist; the runner still exits 0 with `finite=1` and zero shoot-through, and the spec verdict is `PASS`. A `FAIL_SOLVER` verdict would indicate sustained step rejection (e.g. after removing `coss_f` or adding ideal switches).

## Related references

- [`user_config/template_mna/`](../../template_mna/README.md) — declarative MNA walkthrough, 0 → 12 V start-up + 4 → 2 Ω load step at 10 ms, custom C99 plugin attachment.
- [`configs/buck_mna_netlist.json`](../../../configs/buck_mna_netlist.json) — reference Buck netlist from the 10 ms template run.
- [`benchmarks/test_mna_topologies.py`](../../../benchmarks/test_mna_topologies.py) and [`benchmarks/test_topology_templates.py`](../../../benchmarks/test_topology_templates.py) — reference waveform checks and gallery tests.
- [`../README.md`](../README.md) — gallery index and shared assumptions.
