# `dab/` — 24 V dual active bridge (open-loop, 1.0 ms)

Open-loop single-phase-shift dual active bridge starter: 24 V primary full bridge, 10 µH transfer inductor, 1:1 transformer, 24 V synchronous secondary full bridge, 100 µF output capacitor and a 12 Ω load. A 36° secondary phase lag at 100 kHz transfers about 43 W to a precharged 22.8 V output, giving a 1 ms quasi-steady slice.

## Topology

```
24 V ── QP1..QP4 full bridge ── Llk 10 µH ── T1 1:1 ── QS1..QS4 full bridge ── vout ── Rload 12 Ω
                    (PS A: A_H/A_L)             (PS B: B_H/B_L)                │
                                                                             Cout 100 µF
```

- `Vin` 24 V / 20 mΩ; primary MOSFETs `QP1`–`QP4` (`g_on=80`, pins `A_H`/`A_L`) form the primary bridge; `Llk=10 µH` (35 mΩ) is the transfer inductance; `T1` is a coupled inductor with `ratio=1`, `l_mag=250 µH`, `r_mag=50 mΩ`; secondary MOSFETs `QS1`–`QS4` (`g_on=80`, pins `B_H`/`B_L`) form the synchronous secondary bridge; `Cout=100 µF` (20 mΩ ESR); `Rload=12 Ω`.
- Phase-shift modulator `mod_ch 0`: 100 kHz up-down (`max_pwm_count=1000`), `max_phase_shift=0.25`, `init_pcmd=0.4`, `red_counts=fed_counts=20` (100 ns deadtime per edge on both bridges). With `init_pcmd=0.4` and `max_phase_shift=0.25`, the secondary lags by `0.4 × 0.25 × 360° = 36°` (1.00 µs of the 10 µs period).
- There is no `control` block: the run is open-loop. Both bridge diagonals are driven by the same PS modulator (`A_H`/`A_L` for the primary, `B_H`/`B_L` for the secondary).
- The secondary DC return uses node `0` (the simulator reference), so the model is not galvanically isolated.

## Files

| File | Purpose |
| --- | --- |
| `netlist.json` | `sim_ys.mna_netlist.v1` circuit, PS modulator bindings, initial conditions and probes. |
| `sim_spec.json` | `sim_ys.sim_spec.v1` open-loop scenario (`nominal`, 1.0 ms), locked hardware and hard assertions. |
| `README.md` | This guide. |

## Run from the repo root

```sh
# Validate netlist (schema + cross-field + C topology check) and spec
sim-ys validate user_config/templates/dab/netlist.json
sim-ys validate user_config/templates/dab/sim_spec.json

# Short netlist run (1.0 ms), waveform export and topology-review SVG
sim-ys run user_config/templates/dab/netlist.json --t-stop 0.001 \
  --steady-start 0.0008 --steady-stop 0.001 --wfs-out out/dab.wfs

# Scenario run with assertions and diagnosis.v1
sim-ys run user_config/templates/dab/sim_spec.json --out-dir runs/dab_demo
```

If `sim-ys` is not on `PATH`, use `.venv/Scripts/sim-ys.exe` (Windows) or `.venv/bin/sim-ys` (macOS/Linux). Pure-Python fallbacks: `python tools/validate_mna_netlist.py user_config/templates/dab/netlist.json --no-topology` and `python tools/validate_sim_spec.py user_config/templates/dab/sim_spec.json`.

To create an editable project copy:

```sh
sim-ys init-topology dab user_config/projects/my_dab
python tools/init_topology.py dab user_config/projects/my_dab --validate
```

## Expected result

Measured with `build_cmake/bin/mna_netlist_runner.exe` (Release) for `nominal`; `sim-ys run .../dab/sim_spec.json` returns `verdict=PASS`, `solver_trust.status=DEGRADED`, `finite=1`, `shoot_through=0`, `isr_overruns=0`.

| Quantity | Measured | `sim_spec.json` assertion |
| --- | --- | --- |
| `t_stop` | 1.0 ms (2001 samples at 0.5 µs) | — |
| steady window | 0.8–1.0 ms | — |
| `vout_mean` | **22.817 V** | between 22.0 and 24.0 V (hard) |
| `vout_p2p` (steady window) | **0.122 V** | ≤ 0.5 V (hard) |
| `vout` min / max in window | 22.718 / 22.840 V | — |
| `vout` min / max full record | 19.027 / 22.869 V (start-up transient) | — |
| transfer inductor `Llk` current in window | −2.54 / +2.51 A (5.05 A pk-pk) | — |
| `Llk` current full record | −2.54 / +4.53 A (start-up) | — |
| switching frequency / phase | 100 kHz / 36.0° (1.00 µs secondary lag) | — |
| deadtime | 100 ns per edge, both bridges | — |
| `shoot_through` / `isr_overruns` | 0 / 0 | `== 0` (hard) |
| solver trust | `DEGRADED` (5533/0/20 error/Newton/event rejects over 32967 steps) | — |

The run takes about 0.09 s (runner) plus `sim-ys` validation/diagnosis overhead.

## Assumptions and pitfalls

- **Open loop.** Output voltage and power are set by the phase shift, input voltage, transformer/leakage inductance and load. The reference spec's 4 ms run with `Cout v_init = 22 V` reaches 22.81 V / 0.153 V p2p in its 3–4 ms window; this starter precharges `Cout` to 22.8 V so the 0.8–1.0 ms window is already at the same operating point (22.82 V / 0.122 V p2p). Changing the load or phase command changes the output; verify with a longer run.
- **Start-up transient from zero transformer currents.** `coupled_inductor` has no initial-current field, so magnetizing/leakage currents start at zero even though `Cout` is precharged. The full-record output therefore dips to about 19.0 V at the beginning before recovering to 22.8 V. The assertions use the steady window; do not add a full-record `vout_min` assertion of 22 V without extending `t_stop` or adding a soft-start phase sweep.
- **Phase-shift scaling.** For this `ps` modulator, effective lag = `init_pcmd × max_phase_shift × 360°`. `init_pcmd=0.4`, `max_phase_shift=0.25` gives 36°; increasing `init_pcmd` towards 1.0 increases power transfer and output voltage. The deadtime (100 ns per edge) reduces the measured diagonal duty from 0.5 to about 0.49 and contributes to the small difference between ideal phase-shift theory and the simulated output.
- **Synchronous secondary bridge.** Both secondary diagonals are actively driven; there is no diode rectifier. The gate-pair analysis checks `shoot_through` for both `ps_a_h/ps_a_l` and `ps_b_h/ps_b_l`; keep the complementary pins and 100 ns deadtime when editing `init_duty_a`/`init_duty_b`-style settings (the loader defaults both to 0.5; they are omitted here because the schema does not expose them on the `ps` modulator).
- **Shared reference and model limits.** The secondary DC return is node `0`; the transformer is represented by `ratio`, `l_mag` and `r_mag` plus the external `Llk`; switch `coss_f` is not specified on the DAB MOSFETs (idealised gate transition with `g_on=80`); there is no ZVS check, core loss, or thermal model. Use the `mode_mask`/gate probes to inspect ZVS timing if needed.
- **Solver trust.** `DEGRADED` is expected for this switching netlist. The verdict is `PASS` as long as the runner reports `finite=1`, `shoot_through=0`, zero ISR overruns and the assertions hold.

## Related references

- [`configs/dab_mna_netlist.json`](../../../configs/dab_mna_netlist.json) — reference DAB netlist (`Cout v_init = 22 V`, 4 ms).
- [`topologies/dab_mna/sim_spec.json`](../../../topologies/dab_mna/sim_spec.json) — reference spec (4 ms; 3–4 ms window: 22.81 V / 0.153 V p2p, assertions 20–24 V, p2p ≤ 0.7 V).
- [`benchmarks/test_mna_topologies.py`](../../../benchmarks/test_mna_topologies.py) and [`benchmarks/test_topology_templates.py`](../../../benchmarks/test_topology_templates.py) — reference waveform checks and gallery tests.
- [`user_config/template_mna/`](../../template_mna/README.md) — declarative MNA walkthrough and control-mode/plugin guidance.
- [`../README.md`](../README.md) — gallery index and shared assumptions.
