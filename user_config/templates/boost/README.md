# `boost/` — 12 V → 24 V / 1 A asynchronous Boost (closed-loop, 0.6 ms)

Voltage-mode asynchronous Boost starter: `voltage_pi` at 100 kHz, saturable 100 µH inductor, MOSFET switch, diode rectifier, 100 µF output capacitor and a 24 Ω load (1 A). The boost inductor current, output voltage and initial duty are precharged to the 24 V steady-state operating point so the scenario runs in 0.6 ms.

## Topology

```
12 V ── Lb 100 µH (sat 60 µH @ 6 A) ── sw ── D1 ── vout ── Rload 24 Ω
                                       │               │
                                   Q1 (100 kHz)      Cout 100 µF
```

- `Vin` 12 V / 30 mΩ; `Lb` saturating inductor `l0=100 µH`, `l_sat=60 µH`, `i_sat=6 A`, 40 mΩ series resistance; `Q1` MOSFET (`g_on=50`, 500 pF `coss_f`, nonlinear `coss_table`); `D1` diode (`vf=0.4 V`, `g_on=50`); `Cout` 100 µF / 25 mΩ ESR; `Rload` 24 Ω.
- PWM on `mod_ch 0`, 100 kHz up-down (`max_pwm_count=1000` at 200 MHz), `max_duty=0.75`, `init_pcmd=0.5155`; only the high-side switch `Q1` is driven (`pin=A_H`), so there is no complementary pair and `shoot_through` is inherently zero.
- `voltage_pi`: `ref_v = start_ref_v = 24 V`, `kp = 0.004`, `ki = 20`, 1.2 µs execution delay; ADC SOC0 reads `vout` with a 0–40 V physical span, 12-bit.

## Files

| File | Purpose |
| --- | --- |
| `netlist.json` | `sim_ys.mna_netlist.v1` circuit, DSP bindings, control and probes. |
| `sim_spec.json` | `sim_ys.sim_spec.v1` scenario (`nominal`, 0.6 ms), locked hardware, `control.kp` / `control.ki` tunables and hard assertions. |
| `README.md` | This guide. |

## Run from the repo root

```sh
# Validate netlist (schema + cross-field + C topology check) and spec
sim-ys validate user_config/templates/boost/netlist.json
sim-ys validate user_config/templates/boost/sim_spec.json

# Short netlist run (0.6 ms), waveform export and topology-review SVG
sim-ys run user_config/templates/boost/netlist.json --t-stop 0.0006 \
  --steady-start 0.0004 --steady-stop 0.0006 --wfs-out out/boost.wfs

# Scenario run with assertions and diagnosis.v1
sim-ys run user_config/templates/boost/sim_spec.json --out-dir runs/boost_demo
```

If `sim-ys` is not on `PATH`, use `.venv/Scripts/sim-ys.exe` (Windows) or `.venv/bin/sim-ys` (macOS/Linux). Pure-Python fallbacks: `python tools/validate_mna_netlist.py user_config/templates/boost/netlist.json --no-topology` and `python tools/validate_sim_spec.py user_config/templates/boost/sim_spec.json`.

To create an editable project copy:

```sh
sim-ys init-topology boost user_config/projects/my_boost
python tools/init_topology.py boost user_config/projects/my_boost --validate
```

## Expected result

Measured with `build_cmake/bin/mna_netlist_runner.exe` (Release) for `nominal`; `sim-ys run .../boost/sim_spec.json` returns `verdict=PASS`, `solver_trust.status=OK`, `finite=1`, `shoot_through=0`, `isr_overruns=0`.

| Quantity | Measured | `sim_spec.json` assertion |
| --- | --- | --- |
| `t_stop` | 0.6 ms (1201 samples at 0.5 µs) | — |
| steady window | 0.4–0.6 ms | — |
| `vout_mean` | **23.972 V** | between 23.6 and 24.4 V (hard) |
| `vout_p2p` (steady window) | **0.095 V** | ≤ 0.3 V (hard) |
| `vout` min / max in window | 23.921 / 24.016 V | — |
| `vout` min / max full record | 23.916 / 24.016 V | — |
| boost inductor current `iL` | mean 2.065 A, ripple 0.64 A pk-pk | — |
| PWM duty | mean 0.5156 (high-side gate duty ≈ 0.5156; asynchronous) | — |
| switching frequency | 100 kHz | — |
| `shoot_through` / `isr_overruns` | 0 / 0 | `== 0` (hard) |
| solver trust | `OK` (564 error rejects + 44 event rejects over 6630 steps) | — |

The run takes about 0.03 s plus validation/diagnosis overhead.

## Assumptions and pitfalls

- **Precharged operating point.** `Lb i_init = 2.067 A`, `Cout v_init = 23.97 V` and `init_pcmd = 0.5155` were taken from the 12 ms reference run at 10–12 ms (`vout ≈ 23.97 V`, `iL ≈ 2.07 A`, duty `0.5155`). This is why the 0.4–0.6 ms window already reports 23.97 V / 0.095 V p2p. The slightly larger 0.129 V p2p in `topologies/boost_mna/sim_spec.json` comes from its 10–12 ms window; both are within the 0.3 V limit.
- **The reference starts from rest.** `configs/boost_mna_netlist.json` starts with `Cout v_init = 11.55 V`, `start_ref_v = 11.6 V` and a 2 ms soft-start over 12 ms. Use that (or extend `t_stop` and lower `start_ref_v` here) when you want to study start-up, inrush or control-loop settling.
- **Saturation and duty limits.** `Lb` saturates above `i_sat = 6 A` (`l0 = 100 µH` → `l_sat = 60 µH`); the starter operates at ~2.07 A, well below saturation. The PI command is clamped between the modulator's `min_duty` (default 0) and `max_duty = 0.75`; pushing `ref_v` much above 24 V at 12 V input will saturate the duty command.
- **Asynchronous topology.** Only `Q1` is driven; `shoot_through` is trivially zero and there is no deadtime setting to tune. If you replace `Q1`+`D1` with a synchronous half-bridge, change the modulator to a complementary PWM setup, enable `red_counts`/`fed_counts`, and re-check shoot-through.
- **ADC scaling.** The ADC uses `input_is_phys=true` with `phys_span=40 V`, 12-bit, one SOC at SOCA. If `ref_v` or `Vin` changes so that `vout` leaves 0–40 V, update `phys_span` (or the signal gain), otherwise the control loop sees a clipped measurement.
- **Changing load or reference.** The precharge and `init_pcmd` are matched to 24 V / 24 Ω. With a different load or `ref_v`, either recompute them or run longer (e.g. 2–12 ms) so the loop can settle.
- **Solver trust.** `OK` for this starter; switching-event rejects still occur (error/event rejects are reported in the runner summary). A `FAIL_SOLVER` verdict would indicate sustained step rejection.

## Related references

- [`configs/boost_mna_netlist.json`](../../../configs/boost_mna_netlist.json) — reference Boost netlist (12 ms, soft-start from 11.55 V).
- [`topologies/boost_mna/sim_spec.json`](../../../topologies/boost_mna/sim_spec.json) — reference spec (12 ms, assertions on 10–12 ms window).
- [`benchmarks/test_mna_topologies.py`](../../../benchmarks/test_mna_topologies.py) and [`benchmarks/test_topology_templates.py`](../../../benchmarks/test_topology_templates.py) — reference waveform checks and gallery tests.
- [`user_config/template_mna/`](../../template_mna/README.md) — declarative MNA walkthrough and custom C99 plugin attachment.
- [`../README.md`](../README.md) — gallery index and shared assumptions.
