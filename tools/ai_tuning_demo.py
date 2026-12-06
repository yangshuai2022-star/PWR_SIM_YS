#!/usr/bin/env python3
"""Tune the 48 V to 12 V Buck in an isolated project and verify the resulting controller."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import mkdtemp

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from mcp.sim_ys_mcp.tools_impl import sim_compare, sim_fra, sim_pack_review, sim_run_matrix, sim_validate

DEMO_PROJECT = ROOT / "user_config" / "projects" / "demo_buck_48v12v"
PHASE_LIMIT_DEG = 45.0


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _assertions(matrix: dict, spec: dict) -> list[dict]:
    scenarios = matrix.get("scenarios", [])
    if {case["id"] for case in spec["scenarios"]} != {case["scenario_id"] for case in scenarios}:
        raise RuntimeError(f"Matrix did not execute every scenario ({matrix.get('status', 'incomplete')})")
    results = []
    for case in scenarios:
        scenario_id = case["scenario_id"]
        expected = {a["id"] for a in spec["assertions"] if not a.get("scenarios") or scenario_id in a["scenarios"]}
        diagnosis = _read_json(Path(case["diagnosis_path"]))
        if {a["id"] for a in diagnosis["assertions"]} != expected:
            raise RuntimeError(f"Missing assertion measurements in {case['diagnosis_path']}")
        results.extend({**a, "scenario_id": scenario_id} for a in diagnosis["assertions"])
    return results


def _install_controller(project: Path, design: dict) -> None:
    candidate = design.get("auto_design") or {}
    if candidate.get("controller_kind") != "3p3z" or not candidate.get("accepted"):
        raise RuntimeError(f"Virtual FRA did not produce an accepted 3P3Z: {candidate}")
    fs_hz = _read_json(Path(design["ctrl_json"]))["fs_hz"]
    exported = Path(design["ctrl_h"])
    shutil.copyfile(exported, project / exported.name)
    # The generated header implements the filter. The project interface owns duty limiting and anti-windup.
    adapter = f"""#ifndef USER_CONFIG_CONTROLLER_H
#define USER_CONFIG_CONTROLLER_H

#include "{exported.name}"

#define USER_CTRL_FS_HZ {fs_hz:.17e}

typedef struct {{
    BUCK_VMC_TUNED_STATE_T filter;
    double previous;
    int was_saturated;
}} USER_CTRL_STATE_T;

static inline void USER_CTRL_Reset(USER_CTRL_STATE_T *state)
{{
    *state = (USER_CTRL_STATE_T){{0}};
}}

static inline double USER_CTRL_Run(USER_CTRL_STATE_T *state, double vref_v,
                                   double vout_v, double il_a, double u_min,
                                   double u_max, int *saturated_out)
{{
    (void)il_a;
    BUCK_VMC_TUNED_STATE_T trial = state->filter;
    const double raw = BUCK_VMC_TUNED_Run(&trial, (float32_t)(vref_v - vout_v));
    const double bounded = raw > u_max ? u_max : (raw < u_min ? u_min : raw);
    const int driving_further = (raw > u_max && raw >= state->previous) ||
                                (raw < u_min && raw <= state->previous);
    if (!(state->was_saturated && driving_further)) {{
        state->filter = trial;
        state->previous = raw;
    }}
    state->was_saturated = raw != bounded;
    if (saturated_out != (void *)0) {{
        *saturated_out = state->was_saturated;
    }}
    return bounded;
}}

#endif
"""
    (project / "02_user_controller.h").write_text(adapter, encoding="utf-8")


def run_demo(project_dir: Path, output: Path, *, points: int = 60, workers: int = 8) -> dict:
    project_dir, output = project_dir.resolve(), output.resolve()
    if output.is_relative_to(project_dir):
        raise ValueError("Choose an output directory outside the input project")
    if any(output.is_relative_to((ROOT / name).resolve()) for name in ("build", "build_cmake")):
        raise ValueError("Choose an independent output directory")
    if points < 2 or workers < 1:
        raise ValueError("Use at least two FRA points and one worker")
    project = output / "project"
    shutil.copytree(project_dir, project, ignore=shutil.ignore_patterns("out", "runs", "__pycache__"))
    validation = sim_validate(project)
    if validation["status"] != "PASS":
        raise RuntimeError(f"Buck project validation failed: {validation['checks']}")
    spec = _read_json(project / "sim_spec.json")
    config_path = project / "01_sim_config.json"
    config = _read_json(config_path)
    config["fra"]["points"] = points
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    before = sim_run_matrix(project, workers=workers, out_dir=output / "before")
    before_checks = _assertions(before, spec)
    before_fra = sim_fra(project, points=points, out_dir=output / "before_fra")
    failures = {a["metric"] for a in before_checks if not a["passed"]}
    if (before["verdict"] != "FAIL_SPEC" or failures != {"pm_deg"}
            or before_fra["pm_deg"] is None or before_fra["pm_deg"] >= PHASE_LIMIT_DEG):
        raise RuntimeError(f"Expected the baseline to fail only phase margin, got {failures}, PM={before_fra['pm_deg']}")

    design = sim_fra(project, mode="plant", auto_design=True, target_fc_hz=7000.0,
                     target_pm_deg=55.0, points=points, out_dir=output / "design")
    _install_controller(project, design)
    validation_after = sim_validate(project)
    if validation_after["status"] != "PASS":
        raise RuntimeError(f"Tuned project validation failed: {validation_after['checks']}")
    after = sim_run_matrix(project, workers=workers, out_dir=output / "after")
    after_checks = _assertions(after, spec)
    after_fra = sim_fra(project, points=points, out_dir=output / "after_fra")
    failures = [f"{a['scenario_id']}/{a['id']}" for a in after_checks if not a["passed"]]
    if (after["verdict"] != "PASS" or failures or after_fra["pm_deg"] is None
            or after_fra["pm_deg"] < PHASE_LIMIT_DEG):
        raise RuntimeError(f"Tuned Buck verification failed: {failures}, PM={after_fra['pm_deg']}")

    comparison = sim_compare(before, after)
    # Keep reductions in passing margins visible. Acceptance regressions cross a spec limit or lose evidence.
    lower_passing_margins = [row for row in comparison["regressions"] if row["reason"] == "margin_changed"
                             and row["passed_a"] and row["passed_b"]]
    comparison["regressions"] = [row for row in comparison["regressions"] if row not in lower_passing_margins]
    comparison["lower_passing_margins"] = lower_passing_margins
    pm_delta = after_fra["pm_deg"] - before_fra["pm_deg"]
    pm_ids = {a["id"] for a in before_checks if a["metric"] == "pm_deg"}
    if (comparison["regressions"] or pm_delta <= 0 or not any(
            row.get("assertion_id") in pm_ids and row["delta_margin"] > 0 for row in comparison["improvements"])):
        raise RuntimeError(f"Expected phase-margin improvement with zero acceptance regressions: {comparison}")
    comparison["pm_delta_deg"] = pm_delta

    review = sim_pack_review(after, out_html=output / "review.html")
    return {"validation": validation, "before": {**before, "fra": before_fra, "assertions": before_checks},
            "after": {**after, "validation": validation_after, "fra": after_fra, "assertions": after_checks}, "design": design,
            "comparison": comparison, "review": review}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, default=DEMO_PROJECT)
    parser.add_argument("--out-dir", type=Path, help="Save the isolated project, results and review here")
    parser.add_argument("--points", type=int, default=60, help="Number of FRA points (default: 60)")
    parser.add_argument("--workers", type=int, default=8, help="Matrix worker budget (default: 8)")
    args = parser.parse_args(argv)
    output = args.out_dir or Path(mkdtemp(prefix="sim-ys-ai-tuning-"))
    try:
        result = run_demo(args.project_dir, output, points=args.points, workers=args.workers)
        payload = json.dumps(result, indent=2, allow_nan=False)
        (output / "demo_result.json").write_text(payload + "\n", encoding="utf-8")
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"AI tuning demo failed. Evidence directory {output}: {exc}", file=sys.stderr)
        return 1
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
