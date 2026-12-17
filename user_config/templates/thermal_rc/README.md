# Two-stage thermal RC equivalent starter

Open-loop declarative MNA starter using the **electrical-thermal analogy** for a two-stage junction→case→ambient thermal network:

- voltage = temperature (°C, referenced to 0 °C)
- current = heat flow (W)
- resistance = thermal resistance Rth (K/W)
- capacitance = thermal capacitance Cth (J/K)

## Files

- `netlist.json` — `Vamb=25 V` (25 °C), `Iheat=10 A` (10 W into `tj`), `Rjc=1 Ω` (1 K/W), `Cjc=0.01 F` (0.01 J/K), `Rca=1 Ω`, `Cca=0.02 F`; probes `vout_v` at `tj` and `vcase_v` at `tc`.
- `sim_spec.json` — 0.3 s scenario, steady window 0.25–0.3 s, hard assertions on `vout_mean`/`vout_p2p`/ISR/shoot-through.
- `README.md` — this file.

## Run

```sh
sim-ys validate user_config/templates/thermal_rc/netlist.json
sim-ys run user_config/templates/thermal_rc/netlist.json --t-stop 0.3 --wfs-out out/thermal_rc.wfs
sim-ys run user_config/templates/thermal_rc/sim_spec.json --out-dir runs/thermal_rc_demo
```

## Expected behavior

At 10 W, steady junction rise is `P × (Rjc + Rca) = 10 × 2 = 20 K`, so `Tj ≈ 25 + 20 = 45 °C`; case `Tc ≈ 35 °C`. The two-stage network settles in ~0.2 s (time constants 0.01 s and 0.02 s); the steady window is 0.25–0.3 s.

Measured with the Release runner: `vout_mean ≈ 44.994 °C`, `vout_p2p ≈ 0.009 °C`; `verdict=PASS`.

## Assumptions and pitfalls

- **No electro-thermal feedback.** This is a standalone thermal network; it does not compute semiconductor loss from current/voltage. Feed `Iheat` with a known or externally computed power-loss waveform (for example a current-source waveform or a plugin-driven source) and re-run.
- **Ambient reference is a voltage source:** `Vamb=25 V` sets 25 °C; node voltages in this template are absolute °C. Do not connect this network to an electrical power-stage node.
- **Linear Rth/Cth:** no temperature-dependent Rth, no thermal runaway, no multi-chip coupling. For a Foster/Cauer order >2, add more RC stages.
- **Power step:** `idc` injects 10 W from t=0; for a pulsed loss use `vpulse`/`resistor_step`-like stimulus or a C/ABM source.
- **Separate unit domain:** the `sim_spec` assertions are in °C (mapped from volts); document the analogy whenever sharing this template.
