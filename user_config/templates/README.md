# `user_config/templates/` — runnable topology starter gallery

Eight short, runnable declarative-MNA starters: **Buck**, **Boost**, **half-bridge LLC**, **dual active bridge (DAB)**, **phase-shifted full bridge (PSFB)**, a **three-phase six-pulse diode rectifier**, a **three-phase two-level inverter**, and a **two-stage thermal RC equivalent**. Each directory contains a valid `sim_ys.mna_netlist.v1` netlist, a valid `sim_ys.sim_spec.v1` scenario with hard assertions, and a README with measured expected values and pitfalls.

The starters are **steady-state slices**: inductors, capacitors and the initial PWM/phase command are precharged to an operating point, and `t_stop` is 0.6–1.0 ms, so a run takes about 0.03–0.15 s with the Release `mna_netlist_runner`. For full start-up or load-step transients use the reference configurations linked in each README (and `user_config/template_mna/` for the 0 → 12 V Buck with a 4 → 2 Ω load step).

## Gallery

| Starter | Topology | Control | `t_stop` / steady window | Expected `vout_mean` / `vout_p2p` | Reference |
| --- | --- | --- | --- | --- | --- |
| [`buck/`](buck/README.md) | 48 V → 12 V / 6 A synchronous Buck, 100 kHz | closed-loop `voltage_pi` | 0.6 ms / 0.4–0.6 ms | 11.993 V / 0.106 V | [`configs/buck_mna_netlist.json`](../../configs/buck_mna_netlist.json), [`template_mna`](../template_mna/README.md) |
| [`boost/`](boost/README.md) | 12 V → 24 V / 1 A asynchronous Boost, 100 kHz | closed-loop `voltage_pi` | 0.6 ms / 0.4–0.6 ms | 23.972 V / 0.095 V | [`configs/boost_mna_netlist.json`](../../configs/boost_mna_netlist.json), [`topologies/boost_mna`](../../topologies/boost_mna/sim_spec.json) |
| [`llc/`](llc/README.md) | 48 V half-bridge LLC, diode rectifier, 100 kHz | open-loop PFM | 1.0 ms / 0.8–1.0 ms | 22.983 V / 0.191 V | [`configs/llc_mna_netlist.json`](../../configs/llc_mna_netlist.json), [`topologies/llc_mna`](../../topologies/llc_mna/sim_spec.json) |
| [`dab/`](dab/README.md) | 24 V dual active bridge, 36° single phase shift, 100 kHz | open-loop phase shift | 1.0 ms / 0.8–1.0 ms | 22.817 V / 0.122 V | [`configs/dab_mna_netlist.json`](../../configs/dab_mna_netlist.json), [`topologies/dab_mna`](../../topologies/dab_mna/sim_spec.json) |
| [`psfb/`](psfb/README.md) | 400 V → 12 V / 300 W phase-shifted full bridge, 100 kHz | closed-loop `voltage_ps_pi` | 0.6 ms / 0.4–0.6 ms | 11.954 V / 0.055 V | [`demo/ti_digitalpower_sdk/tidm_02000_psfb`](../../demo/ti_digitalpower_sdk/tidm_02000_psfb/run.py) |
| [`rectifier3ph/`](rectifier3ph/README.md) | 230 Vrms/50 Hz three-phase six-pulse diode bridge → 1 mF / 300 Ω | open-loop (no gate drive) | 20 ms / 15–20 ms | 513.66 V / 17.12 V | — |
| [`thermal_rc/`](thermal_rc/README.md) | two-stage junction→case→ambient thermal RC equivalent (10 W, 25 °C) | open-loop (no electrical coupling) | 0.3 s / 0.25–0.3 s | 44.994 °C / 0.0087 °C | — |
| [`inverter3ph/`](inverter3ph/README.md) | 200 V DC three-phase two-level inverter (6 switches), 100 kHz, 0/120/240° carrier | open-loop PWM (`phase_deg`) | 0.5 ms / 0.3–0.5 ms | -1.14 V / 400.01 V (Vab) | — |

All values above were measured from actual runs of these templates with `build_cmake/bin/mna_netlist_runner.exe` (Release) at the stated scenario settings. They are typical values, not equality assertions; the `sim_spec.json` bounds are what the tests enforce. `sim-ys run <spec>` reports `verdict=PASS` for all five; `solver_trust.status` is `DEGRADED` for the switching templates (a few rejected steps at switching edges) and `OK` for Boost, which is expected and does not fail the run.

## Quick start

Run from the repository root. If `sim-ys` is not on `PATH`, use `.venv/Scripts/sim-ys.exe` on Windows or `.venv/bin/sim-ys` on macOS/Linux; the pure-Python tools work with any Python 3.10+.

```sh
# List the available starters
sim-ys init-topology --list
python tools/init_topology.py --list

# Scaffold one into a project directory (rewrites runner.config_path and README paths)
sim-ys init-topology buck user_config/projects/my_buck
python tools/init_topology.py buck user_config/projects/my_buck --validate

# Validate a template in place (schema + cross-field checks + C topology check)
sim-ys validate user_config/templates/boost/netlist.json
sim-ys validate user_config/templates/boost/sim_spec.json

# Short netlist run: validates, writes a .wfs and renders a topology-review SVG
sim-ys run user_config/templates/boost/netlist.json --t-stop 0.0006 \
  --steady-start 0.0004 --steady-stop 0.0006 --wfs-out out/boost.wfs

# Scenario run: evaluates the sim_spec assertions and writes diagnosis.v1
sim-ys run user_config/templates/boost/sim_spec.json --out-dir runs/boost_demo
```

`sim-ys run <netlist.json>` renders `build/topology_review/<netlist-stem>.svg` by default; pass `--svg-out <path>` to choose the location or `--no-svg` to skip it. The C topology check needs a current runner; build it once with `cmake --build build_cmake --target mna_netlist_runner`. Without that, use the pure-Python check:

```sh
python tools/validate_mna_netlist.py user_config/templates/boost/netlist.json --no-topology
python tools/validate_sim_spec.py user_config/templates/boost/sim_spec.json
```

## Scaffolding and copying

`tools/init_topology.py` (stdlib only) copies `netlist.json`, `sim_spec.json` and `README.md` into the target directory and:

- rewrites `runner.config_path` in the copied `sim_spec.json` to point at the copied `netlist.json` (repo-root-relative when the target is inside the repository, absolute otherwise);
- rewrites the `$schema` hints and the `user_config/templates/<kind>` references in the copied README;
- prints validation and run commands for the new location.

`--force` overwrites existing `netlist.json` / `sim_spec.json` / `README.md` in the target; unrelated files are left alone. `--validate` additionally runs the pure-Python `tools/validate_sim_spec.py` and `tools/validate_mna_netlist.py --no-topology` checks on the copied files.

If you copy a template directory by hand instead, edit `runner.config_path` in the copied `sim_spec.json` yourself; otherwise `sim-ys run <copied sim_spec.json>` will run the gallery netlist, not your copy.

## Assumptions shared by all starters

- **Precharged initial conditions.** Inductor currents (`i_init` / `Lout i_init`), capacitor voltages (`v_init`) and the initial PWM duty / phase command are set to the steady-state operating point so the run is short and the steady window is meaningful. If you change the input voltage, output reference, load, or phase shift, either recompute the precharge values or extend `t_stop` and lower `start_ref_v` so the controller can start from rest.
- **The steady window is the measurement window.** `vout_mean` and `vout_p2p` refer to the scenario's `steady_window_s`; full-record minima/maxima (e.g. LLC/DAB start-up transients) are listed in each README.
- **Switching-event rejections are normal.** The fixed-step TR-BDF2 solver rejects a small fraction of steps at hard switching edges; `solver_trust.status=DEGRADED` means diagnostics are present and the run is still usable. The runner exits non-zero on non-finite values or shoot-through; `sim-ys run` additionally fails hard assertions, ISR/ADC overruns, or an `UNTRUSTED` solver status (e.g. sustained rejection).
- **No design sign-off implied.** Device models are simplified (ideal switches with `g_on`/`coss_f`, ideal diodes with `vf`/`g_on`, no thermal or magnetic loss models beyond `r_ser`/`r_mag`/ESR). Each README lists the modelling assumptions and pitfalls for its topology.

## Tests

`benchmarks/test_topology_templates.py` checks that every starter exists, validates its `sim_spec.json` with `tools/validate_sim_spec.py`, runs each netlist with `mna_netlist_runner` (resolved through `benchmarks/_cppaths.py`) and requires `finite=1`, `shoot_through=0` and all `sim_spec` assertions within a per-scenario budget, then exercises the `init_topology.py` CLI (`--list`, scaffold, `--force`, conflicts, `--validate`).

```sh
.venv/Scripts/python.exe -m pytest benchmarks/test_topology_templates.py -q
# or: python -m unittest benchmarks.test_topology_templates -v
```

## Adding a starter

Create `user_config/templates/<kind>/netlist.json`, `sim_spec.json` and `README.md`; `init_topology.py --list` discovers it automatically. Add the kind to `TEMPLATES`/`EXPECTED` in `benchmarks/test_topology_templates.py` and to the table above.

## Reference material

- [`user_config/template_mna/`](../template_mna/README.md) — declarative MNA walkthrough, custom C99 controller plugins, and the 10 ms Buck start-up + load-step example.
- [`user_config/mna_netlist.schema.json`](../mna_netlist.schema.json), [`user_config/sim_spec.schema.json`](../sim_spec.schema.json) — JSON Schemas.
- `tools/validate_mna_netlist.py`, `tools/validate_sim_spec.py`, `tools/init_topology.py`.
- `configs/*_mna_netlist.json` and `topologies/*_mna/sim_spec.json` — longer reference runs.
- `benchmarks/test_mna_topologies.py` — waveform-level checks of the reference Boost / LLC / DAB runs.
- `examples/sil_plugin/README.md` — attaching a custom C99 controller plugin (for example the 2P2Z Buck controller) to a template netlist.
