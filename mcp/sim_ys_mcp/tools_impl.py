"""MCP entry points over the SIM_YS validators, runners and analysis tools."""

from __future__ import annotations

from base64 import b64decode, b64encode
from contextlib import contextmanager
from hashlib import sha256
from html import escape
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

import numpy as np

from tools import (
    analyze_wfs,
    compare_bench,
    header_param_import,
    init_topology,
    run_matrix,
    topology_params,
    validate_mna_netlist,
    wrap_controller,
)
from tools.diagnose_run import FRA_METRICS, _trace, compact_json
from tools.validate_sim_spec import (
    _object_with_unique_keys, _override_leaves, _path_parts,
    _touches_locked, validate_sim_spec_file,
)
from tools.validate_user_config import validate_project_config


ROOT = run_matrix.ROOT
CONFIG = "01_sim_config.json"
CONTROLLER = "02_user_controller.h"
NETLIST = "netlist.json"
SPEC = "sim_spec.json"
PASS = "PASS"
VERDICTS = ("FAIL_SOLVER", "FAIL_SAFETY", "FAIL_SPEC", PASS)
SIGN_OFF_BOUNDARY = "Software/Model PASS != Hardware/Bench Sign-Off"


def _path(value, base=None):
    path = Path(value).expanduser()
    return ((base / path) if base is not None else path).resolve()


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object_with_unique_keys)


def _write_atomic(path, data, mode=None):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            if mode is not None:
                temp.chmod(mode)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _checked_spec(path):
    errors, _ = validate_sim_spec_file(path)
    if errors:
        raise ValueError("\n".join(errors))
    return _read_json(path)


def _bind_project(project, spec):
    runner = spec["runner"]
    if runner["kind"] != "user_config":
        return
    # The repository runner may supply the build recipe for a project outside the
    # checkout. Always build the actual project's plant and controller.
    runner["config_path"] = str(project / CONFIG)
    entry = ROOT / runner["entrypoint"]
    local_entry = project / entry.name
    if local_entry.is_file() and (project.is_relative_to(ROOT) or not entry.is_file()):
        runner["entrypoint"] = str(local_entry)
    if not (project / "03_user_plant.c").is_file():
        raise FileNotFoundError(f"Missing project plant: {project / '03_user_plant.c'}")


def _output_dir(project, out_dir, run_id):
    output = _path(out_dir) if out_dir is not None else project / "runs" / run_id
    for shared in ("build", "build_cmake"):
        if output.is_relative_to((ROOT / shared).resolve()):
            raise ValueError(f"Choose an independent run directory outside {ROOT / shared}")
    return output


def _run_matrix(spec, output, ledger, run_id, *, scenarios=None, workers=None):
    if (output / "matrix_summary.json").exists():
        raise ValueError(f"Matrix result already exists in {output}. Choose a separate out_dir.")
    with TemporaryDirectory(prefix="sim-ys-mcp-spec-") as temp:
        effective_spec = Path(temp) / SPEC
        effective_spec.write_text(compact_json(spec), encoding="utf-8")
        return run_matrix.run_matrix(effective_spec, scenarios=scenarios, workers=workers,
                                     out_dir=output, ledger=ledger, run_id=run_id)


def _physical_preflight(config):
    plant = config.get("plant", {})
    dsp = config.get("dsp_peripherals", {})
    vin = plant.get("vin_v")
    vref = plant.get("vref_target_v")
    l_h = plant.get("l_h")
    f_sw = dsp.get("f_sw_hz")
    r_vals = [r for r in (plant.get("r_load_init_ohm"), plant.get("r_load_step_ohm"))
              if isinstance(r, (int, float)) and r > 0]
    if not all(isinstance(v, (int, float)) and v > 0 for v in (vin, vref, l_h, f_sw)) or not r_vals:
        return None
    duty_est = min(max(vref / vin, 0.0), 1.0)
    il_ripple_a = vref * (1.0 - duty_est) / (l_h * f_sw)
    il_peak_est_a = (vref / min(r_vals)) + 0.5 * il_ripple_a
    ocp = dsp.get("ocp_limit_a")
    adc_il = dsp.get("adc_il_span_a")
    isr_delay = dsp.get("isr_exec_delay_s")
    d_min, d_max = dsp.get("duty_min"), dsp.get("duty_max")

    warnings = []
    ocp_headroom = (ocp - il_peak_est_a) if isinstance(ocp, (int, float)) else None
    adc_headroom = (adc_il - il_peak_est_a) if isinstance(adc_il, (int, float)) else None
    isr_util_pct = (isr_delay * f_sw * 100.0) if isinstance(isr_delay, (int, float)) else None
    if ocp_headroom is not None and ocp_headroom < 1.0:
        warnings.append(f"Estimated peak IL {il_peak_est_a:.2f} A is near/above ocp_limit_a {ocp:.2f} A.")
    if adc_headroom is not None and adc_headroom < 0.5:
        warnings.append(f"Estimated peak IL {il_peak_est_a:.2f} A leaves low margin under adc_il_span_a {adc_il:.2f} A.")
    if isr_util_pct is not None and isr_util_pct > 75.0:
        warnings.append(f"ISR execution delay consumes {isr_util_pct:.1f}% of switching period (>75%).")
    if isinstance(d_min, (int, float)) and isinstance(d_max, (int, float)) and not (d_min <= duty_est <= d_max):
        warnings.append(f"Estimated steady duty {duty_est:.3f} is outside [{d_min}, {d_max}].")
    return {
        "duty_est": round(duty_est, 4),
        "il_ripple_a": round(il_ripple_a, 4),
        "il_peak_est_a": round(il_peak_est_a, 4),
        "ocp_headroom_a": round(ocp_headroom, 4) if ocp_headroom is not None else None,
        "adc_il_headroom_a": round(adc_headroom, 4) if adc_headroom is not None else None,
        "isr_utilization_pct": round(isr_util_pct, 2) if isr_util_pct is not None else None,
        "warnings": warnings,
    }


def _allowed_tunables(spec):
    allowed = []
    for item in spec.get("tunable_surface", []):
        if item.get("kind") != "config_param":
            continue
        entry = {"path": item["path"]}
        if "min" in item:
            entry["min"] = item["min"]
        if "max" in item:
            entry["max"] = item["max"]
        allowed.append(entry)
    return allowed


def _resolve_mna_netlist_path(project: Path, spec_doc: dict | None) -> Path | None:
    if isinstance(spec_doc, dict):
        runner = spec_doc.get("runner")
        if isinstance(runner, dict) and runner.get("kind") == "mna_demo":
            cfg_rel = runner.get("config_path")
            if isinstance(cfg_rel, str) and cfg_rel:
                raw = Path(cfg_rel).expanduser()
                if raw.is_absolute():
                    return raw.resolve()
                for anchor in (ROOT, project):
                    cand = (anchor / raw).resolve()
                    if cand.is_file():
                        return cand
                return (project / raw).resolve()
    local_nl = project / NETLIST
    return local_nl if local_nl.is_file() else None


def sim_validate(project_dir, spec_path=None, dry_run=True):
    """Validate the simulation specification and, where applicable, the user project or MNA netlist."""
    project = _path(project_dir)
    path = _path(spec_path or SPEC, project)
    spec_errors, spec_warnings = validate_sim_spec_file(path)
    spec_doc = None if spec_errors else _read_json(path)
    runner_kind = None if spec_doc is None else spec_doc["runner"]["kind"]
    checks = {"sim_spec": {"errors": spec_errors, "warnings": spec_warnings}}
    preflight = None
    if runner_kind == "user_config" or (project / CONFIG).is_file():
        errors, warnings = validate_project_config(project / CONFIG)
        if not (project / CONTROLLER).is_file():
            errors.append(f"Missing controller header: {project / CONTROLLER}")
        checks["user_config"] = {"errors": errors, "warnings": warnings}
        if dry_run and (project / CONFIG).is_file():
            try:
                preflight = _physical_preflight(_read_json(project / CONFIG))
            except ValueError:
                preflight = None
    netlist_path = _resolve_mna_netlist_path(project, spec_doc)
    if runner_kind == "mna_demo" or (netlist_path is not None and "user_config" not in checks):
        if netlist_path is None or not netlist_path.is_file():
            checks["mna_netlist"] = {
                "path": str(netlist_path) if netlist_path else str(project / NETLIST),
                "topology_checked": False,
                "errors": [f"Missing MNA netlist: {netlist_path or (project / NETLIST)}"],
                "warnings": [],
            }
        else:
            nl_errors, nl_warnings = validate_mna_netlist.validate_mna_netlist_file(netlist_path)
            topo_checked = False
            if not nl_errors and dry_run:
                runner = validate_mna_netlist._find_runner(None)
                if runner is not None:
                    t_errs, t_warns = validate_mna_netlist.check_topology(netlist_path, runner)
                    nl_errors.extend(t_errs)
                    nl_warnings.extend(t_warns)
                    topo_checked = True
            checks["mna_netlist"] = {
                "path": str(netlist_path),
                "topology_checked": topo_checked,
                "errors": nl_errors,
                "warnings": nl_warnings,
            }
    result = {"status": "INVALID" if any(c["errors"] for c in checks.values()) else PASS,
              "project_dir": str(project), "spec_path": str(path), "checks": checks}
    if preflight is not None:
        result["physical_preflight"] = preflight
    return result


def _override_assignments(spec, overrides):
    locked = {name: _path_parts(name) for name in spec["locked_hardware"]}
    tunables = {_path_parts(t["path"]): t for t in spec["tunable_surface"] if t["kind"] == "config_param"}
    allowed = _allowed_tunables(spec)
    allowed_paths = [item["path"] for item in allowed]
    assignments = {}
    for path, value in _override_leaves(overrides):
        name = ".".join(path)
        for key, locked_path in locked.items():
            if _touches_locked(path, locked_path):
                return {}, {
                    "status": "REJECTED_LOCKED_HARDWARE",
                    "code": "REJECTED_LOCKED_HARDWARE",
                    "path": name,
                    "locked_path": key,
                    "received": {name: value},
                    "allowed": allowed,
                    "message": f"{name} overlaps locked_hardware key {key}",
                    "fix_hint": (f"Remove {name!r} from overrides; hardware keys cannot change. "
                                 f"Use one of tunable_surface={allowed_paths} or update controller code."),
                }
        if name in assignments:
            raise ValueError(f"Duplicate override path {name!r}")
        tunable = tunables.get(path)
        if tunable is None:
            return {}, {
                "status": "REJECTED_TUNABLE_SURFACE",
                "code": "REJECTED_TUNABLE_SURFACE",
                "path": name,
                "received": value,
                "allowed": allowed,
                "message": "Override must name a config_param in tunable_surface",
                "fix_hint": f"Choose an allowed tunable_surface path: {allowed_paths}.",
            }
        lo, hi = tunable.get("min"), tunable.get("max")
        if lo is not None or hi is not None:
            if (type(value) not in (float, int) or (type(value) is float and not math.isfinite(value))
                    or (lo is not None and value < lo) or (hi is not None and value > hi)):
                return {}, {
                    "status": "REJECTED_TUNABLE_BOUNDS",
                    "code": "REJECTED_TUNABLE_BOUNDS",
                    "path": name,
                    "min": lo,
                    "max": hi,
                    "received": value,
                    "allowed": {"min": lo, "max": hi},
                    "message": "Override must be a finite number within tunable_surface bounds",
                    "fix_hint": f"Set {name} to a finite number inside [{lo}, {hi}].",
                }
        assignments[name] = value
    return assignments, None


def sim_run(project_dir, scenario_id, overrides=None, spec_path=None, out_dir=None):
    """Run one scenario with validated, run-local config overrides."""
    project = _path(project_dir)
    spec = _checked_spec(_path(spec_path or SPEC, project))
    if overrides is not None and not isinstance(overrides, dict):
        raise ValueError("overrides must be an object")
    assignments, rejection = _override_assignments(spec, {} if overrides is None else overrides)
    if rejection is not None:
        return rejection

    scenario = next((case for case in spec["scenarios"] if case["id"] == scenario_id), None)
    if scenario is None:
        allowed_ids = [case["id"] for case in spec["scenarios"]]
        raise ValueError(f"Unknown scenario {scenario_id!r}; allowed={allowed_ids}")
    if assignments:
        baseline = {".".join(path): value for path, value in _override_leaves(scenario["overrides"])}
        scenario["overrides"] = baseline | assignments
    _bind_project(project, spec)
    run_id = uuid4().hex
    output = _output_dir(project, out_dir, run_id)
    summary = _run_matrix(spec, output, output / "ledger.jsonl", run_id, scenarios=[scenario_id], workers=1)
    return _read_json(Path(summary["scenarios"][0]["diagnosis_path"]))


class BudgetGuard:
    """Track completed matrix attempts and retain the best tested file snapshot."""

    def __init__(self, project_dir, ledger_path, session_id, max_iterations=8, *,
                 spec_path=None, rollback_on_fail=True):
        if type(max_iterations) is not int or max_iterations < 1:
            raise ValueError("max_iterations must be a positive integer")
        self.project = _path(project_dir)
        ledger = _path(ledger_path)
        directory = ledger.with_name(ledger.name + ".sessions")
        project_key = sha256(str(self.project).encode()).hexdigest()
        session_key = sha256(compact_json([str(spec_path), session_id]).encode()).hexdigest()
        self.directory = directory / project_key
        self.state_path = self.directory / f"{session_key}.json"
        self.session_id = session_id
        self.max_iterations = max_iterations
        self.rollback_on_fail = rollback_on_fail

    @contextmanager
    def locked(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "project.lock").open("a+b") as stream, run_matrix._ledger_lock(stream):
            yield _read_json(self.state_path) if self.state_path.exists() else {"iterations": 0}

    def capture(self):
        names = {CONFIG, CONTROLLER, NETLIST} | {path.name for path in self.project.glob("ctrl_*.json")}
        files = {}
        for name in sorted(names):
            path = self.project / name
            if path.is_symlink():
                raise ValueError(f"Budget snapshots require regular project files: {path}")
            if path.is_file():
                files[name] = {"data": b64encode(path.read_bytes()).decode("ascii"),
                               "mode": stat.S_IMODE(path.stat().st_mode)}
            elif path.exists():
                raise ValueError(f"Budget snapshots require regular project files: {path}")
        return files

    def _apply_snapshot(self, desired, current):
        for name, entry in desired.items():
            if entry != current.get(name):
                _write_atomic(self.project / name, b64decode(entry["data"]), entry["mode"])
        for name in current.keys() - desired.keys():
            (self.project / name).unlink(missing_ok=True)

    def _save(self, state):
        _write_atomic(self.state_path, compact_json(state).encode("utf-8"))

    def _rollback(self, state):
        current = self.capture()
        desired = state["best_files"]
        if current != desired:
            if current != state["last_files"]:
                raise RuntimeError("Project files changed after the final attempt. Rollback needs review.")
            try:
                self._apply_snapshot(desired, current)
            except OSError:
                self._apply_snapshot(current, self.capture())
                raise
        state["rolled_back"] = True
        state.pop("last_files")
        self._save(state)

    def _failed_signature(self, failures):
        ids = []
        for item in failures:
            diag_raw = item.get("diagnosis_path")
            if diag_raw and Path(diag_raw).is_file():
                try:
                    diag = _read_json(Path(diag_raw))
                    bad = [a["id"] for a in diag.get("assertions", []) if not a.get("passed", True)]
                    if bad:
                        ids.extend(bad)
                        continue
                except ValueError:
                    pass
            ids.append(str(item.get("scenario_id", "")))
        return sorted(set(ids))

    def _strategy_hint(self, state):
        streak = int(state.get("stagnant_streak", 0))
        if streak < 2:
            return None
        sig = set(state.get("last_failed_signature", []))
        if sig & {"pm_deg", "gm_db", "fc_hz", "ms", "mt"}:
            return ("Doom-loop warning: manual coefficient edits failed to improve frequency margins "
                    f"for {streak} consecutive runs. Switch strategy: call sim_fra(auto_design=True) to "
                    "de-embed the plant and synthesize a fresh compensator.")
        if sig & {"il_peak", "shoot_through", "shoot_through_samples", "isr_overruns", "ost_trips"}:
            return ("Doom-loop warning: current/protection failure repeated without improvement. "
                    "Call sim_inspect_window on suggested_zoom_windows and inspect physics_eye tags before editing.")
        return (f"Doom-loop warning: verdict/margin stagnated for {streak} runs ({sorted(sig)}). "
                "Inspect physics_eye tags and sim_compare regression deltas before continuing.")

    def report(self, state):
        rolled_back = state.get("rolled_back", False)
        last_failures = state.get("last_failures", [])
        streak = int(state.get("stagnant_streak", 0))
        return {"session_id": self.session_id, "iterations": state["iterations"],
                "max_iterations": self.max_iterations, "best_run": state.get("best_run"),
                "exhausted": state["iterations"] >= self.max_iterations,
                "rolled_back": rolled_back, "last_failures": last_failures,
                "remaining_failures": state["best_failures"] if rolled_back else last_failures,
                "stagnant_streak": streak,
                "doom_loop_detected": streak >= 2,
                "strategy_hint": self._strategy_hint(state)}

    def exhausted(self, state):
        if state["iterations"] < self.max_iterations:
            return False
        if "last_files" in state and self.rollback_on_fail:
            self._rollback(state)
        return True

    def record(self, state, summary, files):
        margin = summary["worst_hard_margin"]
        score = [VERDICTS.index(summary["verdict"]), summary["passed_count"], margin is not None, margin]
        failures = [item for item in summary["scenarios"] if item["verdict"] != PASS]
        signature = self._failed_signature(failures)
        prev_score = state.get("prev_score")
        prev_sig = state.get("last_failed_signature", [])
        if summary["verdict"] == PASS:
            state["stagnant_streak"] = 0
        elif state["iterations"] == 0:
            state["stagnant_streak"] = 0
        elif (prev_score is not None and score <= prev_score) or (signature and signature == prev_sig and score <= (prev_score or score)):
            state["stagnant_streak"] = int(state.get("stagnant_streak", 0)) + 1
        else:
            state["stagnant_streak"] = 0
        state["prev_score"] = score
        state["last_failed_signature"] = signature

        if state["iterations"] == 0 or score > state["best_score"]:
            state.update(best_run=summary["run_id"], best_score=score, best_files=files,
                         best_failures=failures)
        state["iterations"] += 1
        state["last_failures"] = failures
        state.pop("rolled_back", None)
        state.pop("last_files", None)
        if state["iterations"] >= self.max_iterations and failures and self.rollback_on_fail:
            state["last_files"] = files
        self._save(state)
        self.exhausted(state)
        return self.report(state)


def sim_run_matrix(project_dir, spec_path=None, scenarios=None, workers=None, out_dir=None,
                   ledger_path=None, session_id=None):
    """Run a scenario matrix and account for the attempt in a persistent session."""
    project = _path(project_dir)
    path = _path(spec_path or SPEC, project)
    spec = _checked_spec(path)
    _bind_project(project, spec)
    ledger = _path(ledger_path) if ledger_path is not None else project / "runs" / "ledger.jsonl"
    budget = spec.get("budget", {})
    guard = BudgetGuard(project, ledger, session_id if session_id is not None else "default",
                        budget.get("max_iterations", 8), spec_path=path,
                        rollback_on_fail=budget.get("rollback_on_fail", True))
    with guard.locked() as state:
        if guard.exhausted(state):
            return {"status": "BUDGET_EXHAUSTED", "budget": guard.report(state), "ledger_path": str(ledger)}
        snapshot = guard.capture()
        run_id = uuid4().hex
        output = _output_dir(project, out_dir, run_id)
        summary = _run_matrix(spec, output, ledger, run_id, scenarios=scenarios, workers=workers)
        report = guard.record(state, summary, snapshot)
    return {**summary, "budget": report, "summary_path": str(output / "matrix_summary.json"),
            "ledger_path": str(ledger)}


def _fra_runner(project, output):
    config_path = project / CONFIG
    if config_path.is_file() and (project / SPEC).is_file():
        spec = _checked_spec(project / SPEC)
        if spec["runner"]["kind"] == "user_config":
            return (*_compile_user_fra(project, output, spec), config_path)

    env = os.environ.copy()
    local = (project, project / "bin", project / "out")
    for directory in local:
        for name in ("user_sim", "buck_vmc_sim"):
            runner = directory / f"{name}{run_matrix.EXE}"
            if runner.is_file() and os.access(runner, os.X_OK):
                return runner, env, config_path if config_path.is_file() else None
    if config_path.is_file() and (project / "04_run_sim.py").is_file():
        spec = {"runner": {"kind": "user_config", "entrypoint": str(project / "04_run_sim.py")}}
        return (*_compile_user_fra(project, output, spec), config_path)
    if project in (ROOT, ROOT / "topologies" / "buck_vmc"):
        for directory in ("bin", "build_cmake/bin", "build"):
            runner = ROOT / directory / f"buck_vmc_sim{run_matrix.EXE}"
            if runner.is_file() and os.access(runner, os.X_OK):
                return runner, env, None
    raise FileNotFoundError(f"No FRA-capable user_sim or buck_vmc_sim for {project}")


def _compile_user_fra(project, output, spec):
    _bind_project(project, spec)
    return run_matrix._compile_runner(spec, output)


def sim_fra(project_dir, mode="complete_loop", ctrl_json=None, target_fc_hz=7000.0,
            target_pm_deg=55.0, auto_design=False, points=60, out_dir=None):
    """Measure virtual FRA and optionally synthesize a controller with fra_sweep.py."""
    if mode not in ("complete_loop", "plant"):
        raise ValueError("mode must be complete_loop or plant")
    if type(points) is not int or points < 2:
        raise ValueError("points must be an integer >= 2")
    if auto_design and mode == "complete_loop" and ctrl_json is None:
        raise ValueError("Complete-loop auto-design requires ctrl_json for de-embedding")
    project = _path(project_dir)
    output = _output_dir(project, out_dir, uuid4().hex)
    runner, env, config_path = _fra_runner(project, output)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "fra.csv"
    command = [sys.executable, ROOT / "tools" / "fra_sweep.py", "--runner", runner,
               "--mode", mode, "--points", str(points), "--out-csv", csv_path,
               "--target-fc", str(target_fc_hz), "--target-pm", str(target_pm_deg),
               "--workers", str(min(points, os.cpu_count() or 1, 8))]
    if config_path is not None:
        command.extend(["--config", config_path])
        config = _read_json(config_path)
        if (auto_design and ctrl_json is None
                and config["dsp_peripherals"]["f_sw_hz"] != 100_000):
            raise ValueError("Plant auto-design at this sample rate requires ctrl_json with matching fs_hz")
        fra = config.get("fra", {})
        for flag, key in (("f-start", "f_start_hz"), ("f-stop", "f_stop_hz"), ("amp", "amp"),
                          ("settle-cycles", "settle_cycles"), ("meas-cycles", "meas_cycles"),
                          ("warm-t-stop", "warm_t_stop_s"), ("controller-kind", "controller_kind")):
            if key in fra:
                command.extend([f"--{flag}", str(fra[key])])
    if ctrl_json is not None:
        command.extend(["--ctrl-json", _path(ctrl_json, project)])
    if auto_design:
        command.append("--auto-design")
    proc = subprocess.run(command, cwd=output, env=env, capture_output=True, text=True, timeout=600)
    if proc.returncode:
        raise RuntimeError(f"FRA failed (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-2000:]}")

    metadata = _read_json(csv_path.with_suffix(".json"))
    stability = metadata["stability_metrics"] or {}
    design = {key: None if isinstance(value, float) and not math.isfinite(value) else value
              for key, value in (metadata["auto_design_summary"] or {}).items()}
    metrics = {}
    for name, field in FRA_METRICS.items():
        value = stability.get(field)
        metrics[name] = value if value is not None and math.isfinite(value) else None
    return {**metrics, "status": stability.get("status", metadata["quality_summary"]["status"]),
            "csv": str(csv_path), "ctrl_json": design.get("out_ctrl_json"), "ctrl_h": design.get("out_ctrl_h"),
            "auto_design": design or None}


def _window_samples(t, y, start, stop, step):
    if not len(t):
        return None
    start, stop = max(start, t[0]), min(stop, t[-1])
    if start > stop:
        return None
    i, j = t.searchsorted(start), t.searchsorted(stop, side="right")
    tw, yw = t[i:j], y[i:j].astype(float)
    ends = [lo for lo in (start, stop) if not len(tw) or lo < tw[0] or lo > tw[-1]]
    if ends:
        ends = np.unique(ends)
        values = y[t.searchsorted(ends, side="right") - 1] if step else np.interp(ends, t, y)
        tw, yw = np.r_[tw, ends], np.r_[yw, values]
        order = np.argsort(tw, kind="stable")
        tw, yw = tw[order], yw[order]
    return tw, yw


def _window_gate_pair(entries, axes, data, start, stop):
    if not {"pwm_h", "pwm_l"} <= entries.keys():
        return None
    t_h, t_l = (axes[entries[name]["axis"]] for name in ("pwm_h", "pwm_l"))
    if not len(t_h) or not len(t_l):
        return None
    h, l = data["pwm_h"], data["pwm_l"]
    start, stop = max(start, t_h[0], t_l[0]), min(stop, t_h[-1], t_l[-1])
    if start > stop:
        return None
    if not np.array_equal(t_h, t_l):
        times = np.union1d(t_h, t_l)
        times = times[(times >= max(t_h[0], t_l[0])) & (times <= min(t_h[-1], t_l[-1]))]
        h, l = h[t_h.searchsorted(times, side="right") - 1], l[t_l.searchsorted(times, side="right") - 1]
        t_h = times

    # Include the previous gate state so edges exactly at the window start are
    # counted, while computing duty and shoot-through only inside the window.
    tw, hw = _window_samples(t_h, h, start, stop, True)
    _, lw = _window_samples(t_h, l, start, stop, True)
    report = analyze_wfs._analyze_gate_pair(tw, hw, tw, lw, np.ones(tw.size, bool), "pwm_h", "pwm_l")
    edges = {}
    for tag, gate in (("h", h), ("l", l)):
        first, last = t_h.searchsorted(start), t_h.searchsorted(stop, side="right")
        span = slice(max(0, first - 1), last)
        for transition, find in (("rise", analyze_wfs._rising_edges), ("fall", analyze_wfs._falling_edges)):
            values = find(t_h[span], gate[span] > 0.5)
            edges[f"{tag}_{transition}_s"] = values
    rises = edges["h_rise_s"]
    report.update(edges={name: times.tolist() for name, times in edges.items()}, h_rising_edges=len(rises),
                  switching_freq_hz=(len(rises) - 1) / (rises[-1] - rises[0])
                  if len(rises) > 1 and rises[-1] > rises[0] else None,
                  min_deadtime_red_ns=analyze_wfs._min_deadtime_ns(edges["l_fall_s"], edges["h_rise_s"]),
                  min_deadtime_fed_ns=analyze_wfs._min_deadtime_ns(edges["h_fall_s"], edges["l_rise_s"]))
    return report


def sim_inspect_window(wfs_path, t_start_s, t_stop_s, signals=None):
    """Measure a waveform window with bounded endpoints and no raw sample arrays."""
    if not all(math.isfinite(t) for t in (t_start_s, t_stop_s)) or t_start_s >= t_stop_s:
        raise ValueError("Require finite t_start_s < t_stop_s")
    path = _path(wfs_path)
    manifest, axes, data = analyze_wfs._load_wfs(path)
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    selected = list(entries) if signals is None else signals
    missing = set(selected) - entries.keys()
    if missing:
        preview = ", ".join(list(entries)[:16])
        suffix = ", ..." if len(entries) > 16 else ""
        raise ValueError(f"Unknown signals: {', '.join(sorted(missing))}. "
                         f"Available IDs: {preview}{suffix}. Omit signals to inspect all channels.")
    if not any(t.size and t_start_s <= t[-1] and t_stop_s >= t[0] for t in axes.values()):
        spans = sorted({(t[0], t[-1]) for t in axes.values() if t.size})
        if not spans:
            raise ValueError("Archive has no time samples")
        preview = ", ".join(f"[{start:.9g}, {stop:.9g}]" for start, stop in spans[:4])
        suffix = ", ..." if len(spans) > 4 else ""
        raise ValueError(f"Requested window is outside the archive. Axis ranges in seconds: {preview}{suffix}.")
    stats = {}
    for name in selected:
        entry = entries[name]
        step = entry.get("kind") == "step" if "kind" in entry else data[name].dtype.kind in "bui"
        clipped = _window_samples(axes[entry["axis"]], data[name], t_start_s, t_stop_s, step)
        if clipped is None:
            stats[name] = None
            continue
        t, y = clipped
        dt, dy = np.diff(t), np.diff(y)
        positive = dt > 0
        report = analyze_wfs._channel_stats(t, y, np.ones(t.size, bool), step)
        stats[name] = {key: report[f"window_{key}"] for key in ("min", "max", "mean", "rms", "p2p")}
        stats[name]["max_abs_slew"] = float(np.max(np.abs(dy[positive] / dt[positive]))) if np.any(positive) else None

    trace = _trace(path, manifest)
    events = [event for event in trace.get("events", []) if event.get("t_s") is not None
              and event["t_s"] <= t_stop_s and event.get("t_stop_s", event["t_s"]) >= t_start_s]
    return {"wfs_path": str(path), "t_start_s": t_start_s, "t_stop_s": t_stop_s, "signals": stats,
            "gate_pair": _window_gate_pair(entries, axes, data, t_start_s, t_stop_s),
            "events": sorted(events, key=lambda event: event["t_s"]),
            "dropped_events": trace.get("stats", {}).get("dropped_events", 0)}


def _artifact_path(path, base):
    local = _path(path, base)
    return local if local.exists() or Path(path).is_absolute() else _path(path)


def _resolve_run(source, ledger=None):
    if isinstance(source, dict):
        return source, Path.cwd()
    path = _path(source)
    if path.is_dir():
        matrix, diag = path / "matrix_summary.json", path / "diagnosis.json"
        path = matrix if matrix.is_file() else diag
    if path.is_file():
        return _read_json(path), path.parent
    if ledger is not None:
        with ledger.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    record = json.loads(line)
                    if record["run_id"] == source:
                        return record, ledger.parent
    raise FileNotFoundError(f"No simulation result or ledger run ID {source!r}")


def _diagnoses(document, base):
    if document.get("schema") == "sim_ys.diagnosis.v1":
        return [(document, base)]
    if "scenarios" not in document:
        raise ValueError("Expected a matrix_summary.json or diagnosis.v1 result")
    results = []
    for scenario in document["scenarios"]:
        path = _artifact_path(scenario["diagnosis_path"], base)
        diagnosis = _read_json(path)
        if diagnosis.get("run_id") != document["run_id"]:
            raise ValueError(f"Diagnosis {path} belongs to a different run")
        results.append((diagnosis, path.parent))
    return results


def sim_compare(run_a, run_b, ledger_path=None):
    """Compare scenarios and assertion margins from run A to run B."""
    ledger = _path(ledger_path) if ledger_path is not None else None
    a, b = (_resolve_run(source, ledger) for source in (run_a, run_b))
    old, new = ({diag["scenario_id"]: diag for diag, _ in _diagnoses(*item)} for item in (a, b))
    scenarios, regressions, improvements = [], [], []
    for scenario in sorted(old.keys() | new.keys()):
        before, after = old.get(scenario, {}), new.get(scenario, {})
        verdict_a, verdict_b = before.get("verdict"), after.get("verdict")
        change = {"scenario_id": scenario, "verdict_a": verdict_a, "verdict_b": verdict_b}
        if not after:
            regressions.append({**change, "reason": "scenario_removed"})
        elif verdict_a and VERDICTS.index(verdict_b) != VERDICTS.index(verdict_a):
            bucket = improvements if VERDICTS.index(verdict_b) > VERDICTS.index(verdict_a) else regressions
            bucket.append({**change, "reason": "verdict_changed"})

        left, right = ({item["id"]: item for item in diag.get("assertions", [])} for diag in (before, after))
        assertions = []
        for assertion in sorted(left.keys() | right.keys()):
            prior, current = left.get(assertion, {}), right.get(assertion, {})
            m1, m2 = prior.get("margin"), current.get("margin")
            delta = m2 - m1 if m1 is not None and m2 is not None else None
            row = {"assertion_id": assertion, "margin_a": m1, "margin_b": m2,
                   "delta_margin": delta if delta is not None and math.isfinite(delta) else None,
                   "passed_a": prior.get("passed"), "passed_b": current.get("passed")}
            assertions.append(row)
            comparison = {"scenario_id": scenario, **row}
            if prior and not current and after:
                regressions.append({**comparison, "reason": "assertion_removed"})
            elif current and not prior and not current["passed"]:
                regressions.append({**comparison, "reason": "new_failed_assertion"})
            elif delta:
                bucket = improvements if delta > 0 else regressions
                bucket.append({**comparison, "reason": "margin_changed"})
        scenarios.append({**change, "assertions": assertions})
    return {"run_a": a[0]["run_id"], "run_b": b[0]["run_id"], "scenarios": scenarios,
            "regressions": regressions, "improvements": improvements}


def _table(columns, rows):
    headings = "".join(f"<th scope='col'>{escape(name)}</th>" for name in columns)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in row) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table>"


def sim_pack_review(
    run_dir_or_summary,
    out_html=None,
    spec_path=None,
    confirmation_path=None,
    controller_provenance_path=None,
):
    """Write a standalone Glass-Box HTML report for human review of simulation evidence."""
    from tools.glassbox_report import generate_glassbox_report

    document, base = _resolve_run(run_dir_or_summary)
    reports = _diagnoses(document, base)
    output = _path(out_html) if out_html is not None else base / "review.html"
    summary_path = base / "matrix_summary.json"
    target = summary_path if summary_path.is_file() else (reports[0][1] if reports else base)
    result = generate_glassbox_report(
        target,
        out_html=output,
        spec_path=_path(spec_path, ROOT) if spec_path is not None else None,
        confirmation_path=_path(confirmation_path, ROOT) if confirmation_path is not None else None,
        controller_provenance_path=(
            _path(controller_provenance_path, ROOT) if controller_provenance_path is not None else None
        ),
    )
    result["run_id"] = document["run_id"]
    result["verdict"] = document["verdict"]
    result["scenario_count"] = len(reports)
    return result

def sim_compare_bench(kind, sim_path, bench_csv, sim_signal=None, bench_col=None):
    """Compare WFS or Bode data against bench CSV with the repository algorithms."""
    if kind == "time":
        return compare_bench.compare_time_series(_path(sim_path), _path(bench_csv), sim_signal, bench_col)
    if kind == "bode":
        if sim_signal is not None or bench_col is not None:
            raise ValueError("sim_signal and bench_col apply to time comparisons only")
        return compare_bench.compare_bode(_path(sim_path), _path(bench_csv))
    raise ValueError("kind must be time or bode")


def sim_describe_topology(kind="all"):
    """Describe guided per-topology physical parameters and prompt questions."""
    try:
        result = topology_params.describe_topology(kind)
    except ValueError as exc:
        return {"status": "INVALID", "message": str(exc)}
    return {"status": PASS, **result}


def sim_init_topology(kind, target_dir, params=None, force=False, validate=True, render_svg=True):
    """Instantiate a parameterized MNA topology with confirmation card and optional SVG."""
    import contextlib
    import io

    target = _path(target_dir, ROOT)
    params_file = None
    tmp_dir = None
    try:
        if params is not None:
            if not isinstance(params, dict):
                return {"status": "INVALID", "message": "params must be a JSON object"}
            tmp_dir = TemporaryDirectory(prefix="simys_mcp_params_")
            params_file = Path(tmp_dir.name) / "params.json"
            params_file.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")

        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = init_topology._scaffold(
                kind,
                str(target),
                bool(force),
                bool(validate),
                params_file=params_file,
                no_svg=not bool(render_svg),
                as_json=True,
            )
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()

    raw_out = out_buf.getvalue().strip()
    raw_err = err_buf.getvalue().strip()
    if raw_out:
        try:
            doc = json.loads(raw_out)
            if isinstance(doc, dict):
                if doc.get("status") == "ERROR":
                    return {"status": "INVALID", "message": doc.get("message", raw_err or "Invalid topology input")}
                return doc
        except ValueError:
            pass
    if rc != 0:
        return {"status": "INVALID", "message": raw_err or raw_out or f"init_topology exited with {rc}"}
    return {"status": PASS, "target_dir": str(target)}


def sim_import_header(
    headers,
    map_overrides=None,
    topology=None,
    out_dir=None,
    compare_netlist=None,
    force=False,
    validate=True,
    render_svg=True,
):
    """Extract C firmware header constants with file:line provenance, optional topology scaffold, and drift audit."""
    if out_dir is not None and not topology:
        return {"status": "INVALID", "message": "out_dir requires topology"}
    try:
        header_paths = [_path(item, ROOT) for item in headers]
        raw_items = header_param_import.extract_header_constants(header_paths)
    except (OSError, ValueError) as exc:
        return {"status": "INVALID", "message": str(exc)}

    resolved, unresolved = header_param_import.evaluate_constants(raw_items)
    mapped_res = header_param_import.map_constants(resolved, custom_map=map_overrides or None)
    mapped = mapped_res["mapped"]
    conflicts = mapped_res["conflicts"]
    unmapped = mapped_res["unmapped_constants"]

    drift = None
    if compare_netlist is not None:
        cmp_path = _path(compare_netlist, ROOT)
        if not cmp_path.is_file():
            return {"status": "INVALID", "message": f"compare_netlist not found: {cmp_path}"}
        drift = header_param_import.compare_with_netlist(mapped, cmp_path)

    if topology is not None:
        try:
            topo_params = header_param_import._filter_params_for_topology(topology, mapped)
        except ValueError as exc:
            return {"status": "INVALID", "message": str(exc)}
    else:
        topo_params = {k: rec["value"] for k, rec in sorted(mapped.items())}

    scaffold = None
    if out_dir is not None:
        resolved_out = _path(out_dir, ROOT)
        scaffold = sim_init_topology(
            topology,
            str(resolved_out),
            params=topo_params,
            force=force,
            validate=validate,
            render_svg=render_svg,
        )
        if scaffold.get("status") in ("INVALID", "ERROR"):
            return scaffold
        conf_json_path = resolved_out / "param_confirmation.json"
        if conf_json_path.is_file():
            conf_data = json.loads(conf_json_path.read_text(encoding="utf-8"))
            conf_data["firmware_provenance"] = {
                "mapped": mapped,
                "conflicts": conflicts,
                "unmapped_constants": unmapped,
                "unresolved": unresolved,
            }
            conf_json_path.write_text(json.dumps(conf_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        conf_md_path = resolved_out / "param_confirmation.md"
        if conf_md_path.is_file():
            existing_md = conf_md_path.read_text(encoding="utf-8")
            prov_md = header_param_import._render_provenance_section(mapped, conflicts, unmapped, unresolved, drift)
            conf_md_path.write_text(existing_md + "\n" + prov_md, encoding="utf-8")

    status = PASS
    if scaffold is not None and scaffold.get("status") == "FAIL":
        status = "FAIL"
    elif drift is not None and drift.get("drift_count", 0) > 0:
        status = "DRIFT"

    return {
        "schema": "sim_ys.header_import.v1",
        "status": status,
        "headers": [str(p) for p in header_param_import._collect_header_files(header_paths)],
        "topology": topology,
        "topology_params": topo_params,
        "mapped": mapped,
        "conflicts": conflicts,
        "unmapped_constants": unmapped,
        "unresolved": unresolved,
        "drift": drift,
        "scaffold": scaffold,
    }


def sim_wrap_controller(
    header,
    out_dir,
    mode="user_ctrl",
    run_fn="USER_CTRL_Run",
    reset_fn=None,
    signature="vref_vout",
    extra_srcs=None,
    include_dirs=None,
    plugin_name=None,
    vout_ch=0,
    vref_ch=1,
    il_ch=None,
    u_min=0.02,
    u_max=0.90,
    output_target="pwm",
    dac_ch=0,
    max_duty=0.85,
    attach_netlist=None,
    build=True,
):
    """Wrap unmodified user C controller code into a SIM_CONTROLLER_ABI_VERSION=1 plugin with provenance."""
    try:
        return wrap_controller.wrap_controller(
            header=_path(header, ROOT),
            out_dir=_path(out_dir, ROOT),
            mode=mode,
            run_fn=run_fn,
            reset_fn=reset_fn if mode == "custom_fn" else "USER_CTRL_Reset",
            signature=signature,
            extra_srcs=[_path(p, ROOT) for p in (extra_srcs or ())],
            include_dirs=[_path(p, ROOT) for p in (include_dirs or ())],
            plugin_name=plugin_name,
            vout_ch=int(vout_ch),
            vref_ch=int(vref_ch),
            il_ch=int(il_ch) if il_ch is not None else None,
            u_min=float(u_min),
            u_max=float(u_max),
            output_target=output_target,
            dac_ch=int(dac_ch),
            max_duty=float(max_duty),
            attach_netlist=_path(attach_netlist, ROOT) if attach_netlist is not None else None,
            build=bool(build),
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"status": "INVALID", "message": str(exc)}


_STRING = {"type": "string", "minLength": 1}
_NUMBER = {"type": "number"}
_POSITIVE = {"type": "number", "exclusiveMinimum": 0}
_STRINGS = {"type": "array", "items": _STRING}
_PROJECT = {"project_dir": _STRING, "spec_path": _STRING}
_RUN = {"type": ["string", "object"], "description": "Run path, ledger run ID or result object."}


def _tool(handler, description, required, properties):
    return {"name": handler.__name__, "description": description,
            "inputSchema": {"type": "object", "required": required, "properties": properties,
                            "additionalProperties": False}}


TOOL_SCHEMAS = [
    _tool(sim_validate, "Validate simulation specs, user config, controller sample rate, and run fast physical dry-run preflight.",
          ["project_dir"], {**_PROJECT, "dry_run": {"type": "boolean"}}),
    _tool(sim_run, "Run one sim_spec.json scenario by ID and return diagnosis.v1. User C projects need a compiler.",
          ["project_dir", "scenario_id"], {**_PROJECT, "scenario_id": _STRING, "out_dir": _STRING,
          "overrides": {"type": "object", "description": "Nested or dotted config assignments within tunable_surface."}}),
    _tool(sim_run_matrix, "Run scenarios in parallel, update the ledger and enforce the session budget.",
          ["project_dir"], {**_PROJECT, "scenarios": {**_STRINGS, "minItems": 1},
          "workers": {"type": "integer", "minimum": 1}, "out_dir": _STRING,
          "ledger_path": _STRING, "session_id": _STRING}),
    _tool(sim_fra, "Measure plant or full-loop frequency response and optionally synthesize a controller.",
          ["project_dir"], {"project_dir": _STRING, "mode": {"type": "string", "enum": ["complete_loop", "plant"]},
          "ctrl_json": _STRING, "target_fc_hz": _POSITIVE, "target_pm_deg": _POSITIVE,
          "auto_design": {"type": "boolean"}, "points": {"type": "integer", "minimum": 2}, "out_dir": _STRING}),
    _tool(sim_inspect_window, "Read an existing .wfs without rerunning. Use seconds, e.g. 0.007 to 0.008 for 7–8 ms. Omit signals for all channels.",
          ["wfs_path", "t_start_s", "t_stop_s"], {"wfs_path": _STRING, "t_start_s": _NUMBER,
          "t_stop_s": _NUMBER, "signals": _STRINGS}),
    _tool(sim_compare, "Report verdict changes, assertion margin deltas, regressions and improvements.",
          ["run_a", "run_b"], {"run_a": _RUN, "run_b": _RUN, "ledger_path": _STRING}),
    _tool(sim_pack_review, "Build an HTML review from a run directory or summary. For a standalone .wfs use sim_inspect_window.",
          ["run_dir_or_summary"], {"run_dir_or_summary": {"type": ["string", "object"]}, "out_html": _STRING}),
    _tool(sim_compare_bench, "Compare simulation time traces or Bode response against bench CSV.",
          ["kind", "sim_path", "bench_csv"], {"kind": {"type": "string", "enum": ["time", "bode"]},
          "sim_path": _STRING, "bench_csv": _STRING, "sim_signal": _STRING, "bench_col": _STRING}),
    _tool(sim_describe_topology, "Describe guided per-topology physical parameters and prompt questions.",
          [], {"kind": _STRING}),
    _tool(sim_init_topology, "Scaffold a parameterized MNA topology with confirmation card and optional SVG.",
          ["kind", "target_dir"], {"kind": _STRING, "target_dir": _STRING,
          "params": {"type": "object"}, "force": {"type": "boolean"},
          "validate": {"type": "boolean"}, "render_svg": {"type": "boolean"}}),
    _tool(sim_import_header, "Read-only extract C firmware header constants with file:line provenance, optional scaffold, and drift audit.",
          ["headers"], {"headers": {**_STRINGS, "minItems": 1}, "map_overrides": {"type": "object"},
          "topology": _STRING, "out_dir": _STRING, "compare_netlist": _STRING,
          "force": {"type": "boolean"}, "validate": {"type": "boolean"}, "render_svg": {"type": "boolean"}}),
    _tool(sim_wrap_controller, "Wrap unmodified user C controller code into a sil_abi plugin with file:line and SHA-256 provenance.",
          ["header", "out_dir"], {"header": _STRING, "out_dir": _STRING,
          "mode": {"type": "string", "enum": ["user_ctrl", "custom_fn"]},
          "run_fn": _STRING, "reset_fn": _STRING,
          "signature": {"type": "string", "enum": ["vref_vout", "vref_vout_il", "err"]},
          "extra_srcs": _STRINGS, "include_dirs": _STRINGS, "plugin_name": _STRING,
          "vout_ch": {"type": "integer"}, "vref_ch": {"type": "integer"}, "il_ch": {"type": "integer"},
          "u_min": _NUMBER, "u_max": _NUMBER,
          "output_target": {"type": "string", "enum": ["pwm", "dac", "pwm_and_dac"]},
          "dac_ch": {"type": "integer"}, "max_duty": _NUMBER,
          "attach_netlist": _STRING, "build": {"type": "boolean"}}),
]


# A trimmed public distribution may intentionally ship only the eight original tools.
if (os.getenv("SIM_YS_DISABLE_SIL") != "1" and (ROOT / "tools/sil_service/contract.py").is_file()
        and (ROOT / "tools/system_sil/project.py").is_file()):
    try:
        from tools.sil_service.contract import TOOLS as SIL_TOOLS
    except ModuleNotFoundError as exc:
        if exc.name != "jsonschema":
            raise
        print("System SIL disabled. Install sim-ys[mcp] for schema validation.", file=sys.stderr)
    else:
        TOOL_SCHEMAS.extend(SIL_TOOLS)


def sil_call(name, args, cancel_event=None):
    from tools.sil_service.service import call
    return call(name, args, cancel_event)
