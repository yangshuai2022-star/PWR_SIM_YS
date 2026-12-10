#!/usr/bin/env python3
"""Convert legacy/auxiliary SIM_YS configs into a validated sim_ys.sim_spec.v1 file.

Supported inputs:
  - 01_sim_config.json (user_config Step 1-4 template)
  - *_mna_netlist.json (sim_ys.mna_netlist.v1 declarative circuit netlist)
  - demo.json (TI reference demo manifest)
  - project.json (Workbench customer project)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools.validate_sim_spec import validate_sim_spec_dict


def _safe_name(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw.strip()).strip("_.-")
    return cleaned or "sim_project"


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def convert_to_sim_spec(source: Path) -> dict:
    src = source.resolve()
    data = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Input JSON must be an object")

    schema = data.get("schema", "")
    if schema == "sim_ys.sim_spec.v1":
        return data

    # 1. Declarative MNA netlist
    if schema == "sim_ys.mna_netlist.v1" or ("elements" in data and "dsp_bindings" in data):
        sim = data.get("simulation", {})
        t_stop = float(sim.get("t_stop_s", 0.006))
        steady = [round(t_stop * 0.8, 9), t_stop]
        ctrl = data.get("control", {})
        ref_v = float(ctrl.get("ref_v", 12.0))
        tol_v = max(0.3, abs(ref_v) * 0.025)
        locked: dict[str, dict] = {}
        dsp = data.get("dsp_bindings", {})
        if "clock_hz" in dsp:
            locked["dsp_bindings.clock_hz"] = {"value": dsp["clock_hz"], "unit": "Hz"}
        mods = dsp.get("modulators", [])
        if mods and isinstance(mods[0], dict) and "max_pwm_count" in mods[0]:
            locked["dsp_bindings.modulators.0.max_pwm_count"] = {"value": mods[0]["max_pwm_count"], "unit": "count"}
        tunable = []
        if "kp" in ctrl:
            kp = float(ctrl["kp"])
            tunable.append({"path": "control.kp", "kind": "config_param", "min": max(1e-6, kp * 0.1), "max": max(kp * 5.0, 1e-3)})
        if "ki" in ctrl:
            ki = float(ctrl["ki"])
            tunable.append({"path": "control.ki", "kind": "config_param", "min": max(1e-6, ki * 0.1), "max": max(ki * 5.0, 1.0)})
        return {
            "schema": "sim_ys.sim_spec.v1",
            "project_name": _safe_name(data.get("name", src.stem)),
            "topology": _safe_name(data.get("name", "mna_topology")),
            "runner": {
                "kind": "mna_demo",
                "entrypoint": "examples/mna_netlist_runner.c",
                "config_path": _rel(src),
            },
            "locked_hardware": locked,
            "tunable_surface": tunable,
            "scenarios": [
                {
                    "id": "nominal",
                    "mode": "closed-loop",
                    "overrides": {},
                    "t_stop_s": t_stop,
                    "steady_window_s": steady,
                    "description": data.get("description", "Converted from MNA netlist"),
                }
            ],
            "assertions": [
                {"id": "shoot_through", "metric": "shoot_through", "op": "==", "limit": 0, "severity": "hard", "unit": "samples"},
                {"id": "isr_overruns", "metric": "isr_overruns", "op": "==", "limit": 0, "severity": "hard", "unit": "count"},
                {"id": "vout_mean", "metric": "vout_mean", "op": "between", "min": round(ref_v - tol_v, 4), "max": round(ref_v + tol_v, 4), "severity": "hard", "unit": "V"},
            ],
            "notes": f"Migrated from {src.name} via tools/migrate_config.py.",
        }

    # 2. Step 1-4 user_config (01_sim_config.json)
    if "plant" in data and "dsp_peripherals" in data:
        plant = data["plant"]
        dsp = data["dsp_peripherals"]
        sim = data.get("simulation", {})
        t_stop = float(sim.get("t_stop_s", 0.008))
        steady = [
            float(sim.get("steady_window_start_s", round(t_stop * 0.85, 9))),
            float(sim.get("steady_window_stop_s", t_stop)),
        ]
        vref = float(plant.get("vref_target_v", 12.0))
        tol_v = max(0.2, abs(vref) * 0.02)
        locked = {}
        for key, unit in (
            ("vref_target_v", "V"), ("l_h", "H"), ("r_l_ohm", "ohm"),
            ("c_out_f", "F"), ("r_esr_ohm", "ohm"),
        ):
            if key in plant:
                locked[f"plant.{key}"] = {"value": plant[key], "unit": unit}
        for key, unit in (
            ("clk_hz", "Hz"), ("f_sw_hz", "Hz"), ("deadband_red_ns", "ns"),
            ("deadband_fed_ns", "ns"), ("isr_exec_delay_s", "s"),
        ):
            if key in dsp:
                locked[f"dsp_peripherals.{key}"] = {"value": dsp[key], "unit": unit}
        vin = float(plant.get("vin_v", 48.0))
        runner_py = src.with_name("04_run_sim.py")
        return {
            "schema": "sim_ys.sim_spec.v1",
            "project_name": _safe_name(data.get("project_name", src.parent.name)),
            "topology": _safe_name(data.get("topology", "synchronous_buck_vmc")),
            "runner": {
                "kind": "user_config",
                "entrypoint": _rel(runner_py) if runner_py.is_file() else "user_config/template_step_by_step/04_run_sim.py",
                "config_path": _rel(src),
            },
            "locked_hardware": locked,
            "tunable_surface": [
                {"path": "plant.vin_v", "kind": "config_param", "min": round(vin * 0.9, 4), "max": round(vin * 1.1, 4), "unit": "V"},
            ],
            "scenarios": [
                {
                    "id": "nominal_load_step",
                    "mode": str(data.get("mode", "closed-loop")),
                    "overrides": {},
                    "t_stop_s": t_stop,
                    "steady_window_s": steady,
                    "description": "Nominal transient migrated from 01_sim_config.json",
                }
            ],
            "assertions": [
                {"id": "shoot_through", "metric": "shoot_through", "op": "==", "limit": 0, "severity": "hard", "unit": "samples"},
                {"id": "isr_overruns", "metric": "isr_overruns", "op": "==", "limit": 0, "severity": "hard", "unit": "count"},
                {"id": "vout_steady_mean", "metric": "vout_steady_mean", "op": "between", "min": round(vref - tol_v, 4), "max": round(vref + tol_v, 4), "severity": "hard", "unit": "V"},
            ],
            "notes": f"Migrated from {src.name} via tools/migrate_config.py.",
        }

    # 3. TI demo manifest (demo.json) or Workbench project.json
    if "scenarios" in data and ("id" in data or "ti_design" in data):
        name = _safe_name(data.get("id") or src.parent.name)
        raw_scenarios = data.get("scenarios", [])
        if isinstance(raw_scenarios, dict):
            scenario_items = [{"id": k, "description": str(v.get("description", k) if isinstance(v, dict) else k)} for k, v in raw_scenarios.items()]
        else:
            scenario_items = [{"id": str(s.get("id", f"case_{i}")), "description": str(s.get("description", ""))} for i, s in enumerate(raw_scenarios) if isinstance(s, dict)]
        if not scenario_items:
            scenario_items = [{"id": "default", "description": "Default demo scenario"}]
        return {
            "schema": "sim_ys.sim_spec.v1",
            "project_name": name,
            "topology": _safe_name(str(data.get("topology", name))),
            "runner": {
                "kind": "binary",
                "entrypoint": _rel(src.with_name("run.py")) if src.with_name("run.py").is_file() else "tools/ti_reference_demo.py",
                "config_path": _rel(src),
            },
            "locked_hardware": {},
            "tunable_surface": [],
            "scenarios": [
                {"id": item["id"], "mode": "closed-loop", "overrides": {}, "description": item["description"]}
                for item in scenario_items
            ],
            "assertions": [
                {"id": "isr_overruns", "metric": "isr_overruns", "op": "==", "limit": 0, "severity": "hard", "unit": "count"},
            ],
            "notes": f"Reference spec migrated from {src.name}.",
        }

    raise ValueError(f"Unsupported config format in {src}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Source config JSON (01_sim_config.json, *_mna_netlist.json, or demo.json)")
    parser.add_argument("--out", type=Path, help="Output sim_spec.json path (prints JSON to stdout if omitted)")
    args = parser.parse_args(argv)
    try:
        spec = convert_to_sim_spec(args.source)
        errors, warnings = validate_sim_spec_dict(spec)
        if errors:
            print("Generated sim_spec validation errors:\n  " + "\n  ".join(errors), file=sys.stderr)
            return 1
        rendered = json.dumps(spec, indent=2, ensure_ascii=False) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
            print(f"Wrote valid sim_spec.v1 -> {args.out}")
        else:
            print(rendered, end="")
        for w in warnings:
            print(f"WARNING: {w}", file=sys.stderr)
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"migrate_config failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
