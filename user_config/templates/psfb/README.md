# `psfb/` — 400 V → 12 V / 300 W phase-shifted full bridge (closed-loop, 0.6 ms)

Closed-loop phase-shifted full-bridge starter derived from the independent TIDM-02000 PSFB demonstration: 400 V input, four primary MOSFETs with 100 ns deadtime, 0.0625 transformer, diode rectifier, 20 µH / 2.2 mF output filter and a 0.48 Ω load (300 W at 12 V). The output filter and initial phase command are precharged to the steady-state operating point for a 0.6 ms run.

## Topology

```
400 V ── Q1..Q4 full bridge ── Rpri ── Lshim 2 µH ── T1 (0.0625) ── Rect ── Lout 20 µH ── vout ── Rload 0.48 Ω
             (PS A: A_H/A_L, B_H/B_L)                                           │          │
                                                                             Cout 2.2 mF   ADC (12-bit, 0–20 V)
```

- `Vin` 400 V / 50 mΩ; primary MOSFETs `Q1` (A_H), `Q4` (A_L), `Q2` (B_H), `Q3` (B_L) with `g_on=5`; `Rpri=50 mΩ` + `Lshim=2 µH` (20 mΩ) approximate the primary conduction and leakage impedance; transformer `T1` `ratio=0.0625`, `l_mag=1 mH`, `r_mag=50 mΩ`; `Rect` diode bridge (`vf=0.05 V`, `g_on=1000`, `g_off=1e-8`); `Lout=20 µH` (2 mΩ), `Cout=2.2 mF` (3 mΩ ESR), `Rload=0.48 Ω`.
- Phase-shift modulator `mod_ch 0`: 100 kHz up-down (`max_pwm_count=1000`), `phase_mode=unidir`, `max_phase_shift=0.5`, `init_pcmd=0.4955`, `red_counts_a/b = fed_counts_a/b = 20` (100 ns deadtime per edge on both legs), SOCA from counter zero.
- `voltage_ps_pi`: `ref_v = start_ref_v = 12 V`, `kp = 0.025`, `ki = 7.0`, 0.8 µs execution delay; ADC SOC0 reads `vout` with 0–20 V physical span, 12-bit.
- Initial conditions: `Lout i_init = 24.75 A`, `Cout v_init = 11.86 V`, `init_pcmd = 0.4955`. These are the 8 ms demo's steady-state values (≈ 11.86 V, 24.75 A, phase command ≈ 0.4955 ≈ 89.2°).

## Files

| File | Purpose |
| --- | --- |
| `netlist.json` | `sim_ys.mna_netlist.v1` circuit, PS modulator/ADC bindings, `voltage_ps_pi` control and probes. |
| `sim_spec.json` | `sim_ys.sim_spec.v1` scenario (`nominal`, 0.6 ms), locked hardware, `control.kp` / `control.ki` tunables and hard assertions. |
| `README.md` | This guide. |

## Run from the repo root

```sh
# Validate netlist (schema + cross-field + C topology check) and spec
sim-ys validate user_config/templates/psfb/netlist.json
sim-ys validate user_config/templates/psfb/sim_spec.json

# Short netlist run (0.6 ms), waveform export and topology-review SVG
sim-ys run user_config/templates/psfb/netlist.json --t-stop 0.0006 \
  --steady-start 0.0004 --steady-stop 0.0006 --wfs-out out/psfb.wfs

# Scenario run with assertions and diagnosis.v1
sim-ys run user_config/templates/psfb/sim_spec.json --out-dir runs/psfb_demo
```

If `sim-ys` is not on `PATH`, use `.venv/Scripts/sim-ys.exe` (Windows) or `.venv/bin/sim-ys` (macOS/Linux). Pure-Python fallbacks: `python tools/validate_mna_netlist.py user_config/templates/psfb/netlist.json --no-topology` and `python tools/validate_sim_spec.py user_config/templates/psfb/sim_spec.json`.

To create an editable project copy:

```sh
sim-ys init-topology psfb user_config/projects/my_psfb
python tools/init_topology.py psfb user_config/projects/my_psfb --validate
```

## Expected result

Measured with `build_cmake/bin/mna_netlist_runner.exe` (Release) for `nominal`; `sim-ys run .../psfb/sim_spec.json` returns `verdict=PASS`, `solver_trust.status=DEGRADED`, `finite=1`, `shoot_through=0`, `isr_overruns=0`.

| Quantity | Measured | `sim_spec.json` assertion |
| --- | --- | --- |
| `t_stop` | 0.6 ms (2401 samples at 0.25 µs) | — |
| steady window | 0.4–0.6 ms | — |
| `vout_mean` | **11.954 V** | between 11.6 and 12.4 V (hard) |
| `vout_p2p` (steady window) | **0.055 V** | ≤ 0.5 V (hard) |
| `vout` min / max in window | 11.921 / 11.976 V | — |
| `vout` min / max full record | 11.836 / 11.976 V | — |
| output inductor current `iout` in window | mean 25.49 A (≈ 305 W at 11.95 V), ripple 2.11 A pk-pk | — |
| `iout` full record | 23.18 / 26.48 A | — |
| primary current `ipri` in window | −1.99 / +2.29 A | — |
| switching frequency / phase shift | 100 kHz / ≈ 89.5° (2.49 µs secondary lag) | — |
| deadtime | 100 ns per edge, both legs | — |
| `shoot_through` / `isr_overruns` | 0 / 0 | `== 0` (hard) |
| solver trust | `DEGRADED` (4154/10/1021 error/Newton/event rejects over 44084 steps) | — |

The run takes about 0.10 s (runner) plus `sim-ys` validation/diagnosis overhead.

## Assumptions and pitfalls

- **Derived from the TIDM-02000 demo, not TI firmware.** The source model is `demo/ti_digitalpower_sdk/tidm_02000_psfb/run.py` (an independent public-operating-point switching model). The demo uses a dedicated `psfb_runner.c` with a feedforward phase command and an 8 ms run; this starter uses the generic `mna_netlist_runner` + `voltage_ps_pi` controller. No TI firmware is included, and ZVS, secondary synchronous-rectifier timing, core loss and thermal behaviour are not modelled.
- **Precharged 300 W operating point.** `Lout i_init = 24.75 A`, `Cout v_init = 11.86 V` and `init_pcmd = 0.4955` come from the demo's 6–8 ms window (11.86 V / 0.048 V p2p, `iout` 24.75 A, phase command ≈ 0.4955). If you change the load (0.48 Ω), reference voltage, or input bus, recompute these or run longer; otherwise the first 0.5 ms shows a transient and the controller may not hold 12 V.
- **Controller schema for `voltage_ps_pi`.** This control object accepts only `kind`, `mod_ch`, `soc_id`, `ref_v`, `kp`, `ki`, `start_ref_v`, `softstart_s`, `exec_delay_s` (no `feedforward` / `min_command` / `max_command`; those belong to the demo's custom runner). The `ps` modulator schema likewise does not expose `init_duty_a/b`; the loader defaults both to 0.5. Keep the phase command within the modulator's `max_phase_shift` and the controller's clamp range.
- **Phase-shift scaling and duty.** Effective lag scales with the `voltage_ps_pi` output; with `max_phase_shift=0.5` and command 0.4955 the measured secondary lag is 2.49 µs (89.5°) at 100 kHz. Deadtime of 100 ns per edge makes the measured diagonal duty ≈ 0.49. The gate-pair analyzer may report about 100003 Hz for leg B in the short window because of edge sampling; nominal switching is 100 kHz.
- **Measurement/probe notes.** `iout_a` is the `Lout` current (≈ 25 A at 300 W), not the load current at the capacitor; `ipri_a` is `Lshim` current. `adc_vout_v` has a 0 V entry before the first SOCA trigger. The output capacitor and inductor are large (2.2 mF / 20 µH), so precharge matters for a 0.6 ms run.
- **Deadtime and shoot-through.** Both primary legs are driven by the same PS modulator with 20-count (100 ns) deadtime; the analyzer checks `leg_a_h/leg_a_l` and `leg_b_h/leg_b_l` and reports zero shoot-through. Do not set deadtime counts to zero if you add `coss_f` or faster devices.
- **Solver trust.** `DEGRADED` is expected for this switching netlist; the verdict is `PASS` as long as `finite=1`, `shoot_through=0`, zero ISR overruns and the assertions hold.

## Related references

- [`demo/ti_digitalpower_sdk/tidm_02000_psfb/run.py`](../../../demo/ti_digitalpower_sdk/tidm_02000_psfb/run.py) — source netlist and 8 ms reference run.
- [`demo/ti_digitalpower_sdk/tidm_02000_psfb/psfb_runner.c`](../../../demo/ti_digitalpower_sdk/tidm_02000_psfb/psfb_runner.c) and [`demo.json`](../../../demo/ti_digitalpower_sdk/tidm_02000_psfb/demo.json) — demo's custom feedforward runner and metadata.
- [`benchmarks/test_topology_templates.py`](../../../benchmarks/test_topology_templates.py) — gallery tests, including this template.
- [`examples/sil_plugin/README.md`](../../../examples/sil_plugin/README.md) — attaching a custom C99 controller plugin to a netlist.
- [`user_config/template_mna/`](../../template_mna/README.md) — declarative MNA walkthrough and shared control modes.
- [`../README.md`](../README.md) — gallery index and shared assumptions.
