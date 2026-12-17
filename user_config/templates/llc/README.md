# `llc/` — 48 V half-bridge LLC (open-loop, 1.0 ms)

Open-loop half-bridge LLC starter: 48 V input, 100 kHz PFM near series resonance, 1:1 transformer, full-wave diode rectifier, 24 Ω load and an RC snubber on the switch node for numerical damping. Precharged resonant capacitor and output capacitor make the 1 ms run a steady-state slice with a small start-up transient.

## Topology

```
48 V ── HB (Q1/Q2, 100 kHz, 100 ns deadtime) ── sw ── Cr 169 nF ── Lr 15 µH ── T1 1:1 ── Rect ── vout ── Rload 24 Ω
                                                   │                                   │          │
                                              Rsn 10 Ω + Csn 4 nF                    Cout 47 µF   ─
```

- `Vin` 48 V / 20 mΩ; `HB` half-bridge (`g_on=50`, `coss_f=400 pF`); resonant tank `Cr=169 nF` (40 mΩ ESR), `Lr=15 µH` (50 mΩ), transformer `T1` ratio 1:1, `l_mag=90 µH`, `r_mag=50 mΩ`; `Rect` diode bridge (`vf=0.4 V`, `g_on=50`, `g_off=1e-8`); `Cout=47 µF` (25 mΩ ESR); `Rload=24 Ω`.
- `Rsn=10 Ω` in series with `Csn=4 nF` from `sw` to ground is a switch-node snubber. It damps the stiff switching transition and keeps the rejected-step ratio low in the short run; see the pitfalls before reusing it in a real design.
- PFM modulator `mod_ch 0`: `min_pwm_count=800`, `max_pwm_count=1200`, `init_pcmd=0.5`, `init_duty_cmd=0.5`, `red_counts=fed_counts=20`. At 200 MHz that is 100 kHz and 100 ns deadtime per edge. There is no `control` block: the run is open-loop.
- The secondary DC return uses node `0` (the simulator reference), so this is a non-isolated model of an isolated converter.

## Files

| File | Purpose |
| --- | --- |
| `netlist.json` | `sim_ys.mna_netlist.v1` circuit, PFM bindings, initial conditions and probes. |
| `sim_spec.json` | `sim_ys.sim_spec.v1` open-loop scenario (`nominal`, 1.0 ms), locked hardware and hard assertions. |
| `README.md` | This guide. |

## Run from the repo root

```sh
# Validate netlist (schema + cross-field + C topology check) and spec
sim-ys validate user_config/templates/llc/netlist.json
sim-ys validate user_config/templates/llc/sim_spec.json

# Short netlist run (1.0 ms), waveform export and topology-review SVG
sim-ys run user_config/templates/llc/netlist.json --t-stop 0.001 \
  --steady-start 0.0008 --steady-stop 0.001 --wfs-out out/llc.wfs

# Scenario run with assertions and diagnosis.v1
sim-ys run user_config/templates/llc/sim_spec.json --out-dir runs/llc_demo
```

If `sim-ys` is not on `PATH`, use `.venv/Scripts/sim-ys.exe` (Windows) or `.venv/bin/sim-ys` (macOS/Linux). Pure-Python fallbacks: `python tools/validate_mna_netlist.py user_config/templates/llc/netlist.json --no-topology` and `python tools/validate_sim_spec.py user_config/templates/llc/sim_spec.json`.

To create an editable project copy:

```sh
sim-ys init-topology llc user_config/projects/my_llc
python tools/init_topology.py llc user_config/projects/my_llc --validate
```

## Expected result

Measured with `build_cmake/bin/mna_netlist_runner.exe` (Release) for `nominal`; `sim-ys run .../llc/sim_spec.json` returns `verdict=PASS`, `solver_trust.status=DEGRADED`, `finite=1`, `shoot_through=0`, `isr_overruns=0`.

| Quantity | Measured | `sim_spec.json` assertion |
| --- | --- | --- |
| `t_stop` | 1.0 ms (2001 samples at 0.5 µs) | — |
| steady window | 0.8–1.0 ms | — |
| `vout_mean` | **22.983 V** | between 22.0 and 24.0 V (hard) |
| `vout_p2p` (steady window) | **0.191 V** | ≤ 0.35 V (hard) |
| `vout` min / max in window | 22.882 / 23.073 V | — |
| `vout` min / max full record | 19.896 / 24.949 V (start-up transient) | — |
| resonant current `ir` in window | ±1.76 A (3.52 A pk-pk) | — |
| resonant current `ir` full record | −5.87 / +5.85 A (start-up inrush) | — |
| switching frequency / deadtime | 100 kHz / 100 ns per edge | — |
| `shoot_through` / `isr_overruns` | 0 / 0 | `== 0` (hard) |
| solver trust | `DEGRADED` (1560/212/1079 error/Newton/event rejects over 34430 steps) | — |

The run takes about 0.12 s (runner) plus `sim-ys` validation/diagnosis overhead.

## Assumptions and pitfalls

- **Open loop.** There is no output-voltage regulation: `Vout` is set by the 100 kHz excitation, the resonant tank, the transformer ratio and the 24 Ω load. Changing `Vin`, `Cr`/`Lr`/`T1`, switching frequency (`init_pcmd`), deadtime or load moves the output. Tune with the netlist and re-measure; do not expect 23 V across arbitrary operating points.
- **Precharge and start-up transient.** `Cr v_init = 24 V` (half the DC bus) and `Cout v_init = 20 V`. The first ~0.5 ms contains a resonant start-up transient: full-record `Vout` ranges 19.9–24.9 V and the resonant current peaks at about ±5.9 A. The assertions target the 0.8–1.0 ms steady window (22.98 V / 0.191 V p2p). If you want a clean start-up study, start from `Cout v_init = 0` or use the reference 4 ms run (`configs/llc_mna_netlist.json`, `topologies/llc_mna/sim_spec.json`).
- **RC snubber is a numerical aid.** `Rsn`/`Csn` (10 Ω + 4 nF from `sw` to ground) damp the switching node and keep the rejected-step ratio low (≈0.06 here). At 48 V / 100 kHz that capacitance dissipates roughly 0.5·C·V²·f ≈ 0.46 W in an ideal RC, so it is not a lossless addition; for a real design, size it for EMI/ringing or remove it and use the reference 4 ms netlist. The reference `llc_mna` netlist has no snubber.
- **Deadtime and measured duty.** With 20 counts at 5 ns/count, each edge has 100 ns deadtime; the gate-pair analysis reports high-side duty ≈ 0.49 for a nominal 0.5 command. This is expected and keeps `shoot_through` at zero.
- **Secondary reference and model limits.** The rectifier DC return is node `0` (same reference as the primary); the transformer is modelled by `ratio`, `l_mag` and `r_mag` with no separate leakage inductance beyond `Lr`; the diode bridge uses `g_on=50` and `vf=0.4 V`; there is no synchronous rectifier, no ZVS guarantee, no core-loss or thermal model. The `vsec_v` probe shows the secondary winding voltage, not a floating output.
- **Holding frequency.** The PFM modulator is configured but held at `init_pcmd=0.5` with no control loop. To sweep frequency, change `init_pcmd` (or attach a `voltage_pfm_pi` controller with an ADC channel; see `user_config/template_mna` and the supported `control.kind=voltage_pfm_pi`).
- **Solver trust.** `DEGRADED` is expected because of switch-node and diode commutation rejects. The verdict is `PASS` as long as `finite=1`, `shoot_through=0` and the assertions hold. Removing the snubber in a very short run can push the rejection ratio over the trust threshold; use the 4 ms reference or keep the snubber.

## Related references

- [`configs/llc_mna_netlist.json`](../../../configs/llc_mna_netlist.json) — reference LLC netlist without the snubber (4 ms run).
- [`topologies/llc_mna/sim_spec.json`](../../../topologies/llc_mna/sim_spec.json) — reference spec (4 ms; 3–4 ms window: 23.00 V / 0.041 V p2p).
- [`benchmarks/test_mna_topologies.py`](../../../benchmarks/test_mna_topologies.py) and [`benchmarks/test_topology_templates.py`](../../../benchmarks/test_topology_templates.py) — reference waveform checks and gallery tests.
- [`user_config/template_mna/`](../../template_mna/README.md) — declarative MNA walkthrough, control modes and plugin attachment.
- [`../README.md`](../README.md) — gallery index and shared assumptions.
