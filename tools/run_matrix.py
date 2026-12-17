#!/usr/bin/env python3
"""Validate and run a SIM_YS scenario matrix, then append its verdict to a ledger."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
import xml.etree.ElementTree as ET
from zipfile import BadZipFile

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools.diagnose_run import (
    CONVERGENCE_VOUT_V, _compact_diagnosis, _finite, _saturation, _stdout_metrics, compact_json, diagnose_run,
)
from tools.validate_sim_spec import (
    _object_with_unique_keys, _override_leaves, _path_parts, _touches_locked,
    validate_sim_spec_dict, validate_sim_spec_file,
)
from tools.validate_mna_netlist import validate_mna_netlist_dict
from tools.render_mna_svg import render as render_netlist_svg

EXE = ".exe" if os.name == "nt" else ""
CORE_LIBS = ("libsim_ys_core.dylib", "libsim_ys_core.so", "sim_ys_core.lib")


def _run(cmd: list, cwd: Path, env: dict | None = None, timeout: int = 300) -> None:
    subprocess.run(cmd, cwd=cwd, env=env, stdout=sys.stderr, check=True, timeout=timeout)


def _check_mna_settings(stdout: Path, simulation: dict) -> None:
    actual = _stdout_metrics(stdout.read_text(encoding="utf-8", errors="replace"), None)
    for key in ("rtol", "max_step_s"):
        if key in simulation and actual.get(key) != simulation[key]:
            raise ValueError(f"MNA runner did not confirm {key}={simulation[key]}. Rebuild mna_netlist_runner.")


def _build_cmake(out_dir: Path, target: str) -> None:
    configure = ["cmake", "-S", ROOT, "-B", out_dir, "-DCMAKE_BUILD_TYPE=Release"]
    if not (out_dir / "CMakeCache.txt").is_file() and not os.environ.get("CMAKE_GENERATOR"):
        if which("ninja"):
            configure.extend(["-G", "Ninja"])
        elif sys.platform == "darwin" and Path("/usr/bin/make").is_file():
            configure.append("-DCMAKE_MAKE_PROGRAM=/usr/bin/make")
    _run(configure, ROOT)
    _run(["cmake", "--build", out_dir, "--config", "Release", "--target", target], ROOT)

def _compile_runner(spec: dict, out_dir: Path) -> tuple[Path, dict | None]:
    runner = spec["runner"]
    entry = (ROOT / runner["entrypoint"]).resolve()
    if runner["kind"] == "ucc28180_c":
        for exe in (ROOT / "bin" / f"ucc28180_pfc{EXE}",
                    ROOT / "build_cmake" / "bin" / f"ucc28180_pfc{EXE}", entry):
            if exe.is_file() and os.access(exe, os.X_OK) and exe.suffix != ".c":
                return exe, None
        _build_cmake(out_dir, "ucc28180_pfc")
        return out_dir / "bin" / f"ucc28180_pfc{EXE}", None
    if runner["kind"] == "mna_demo":
        for exe in (ROOT / "build_cmake" / "bin" / f"mna_netlist_runner{EXE}",
                    ROOT / "bin" / f"mna_netlist_runner{EXE}",
                    ROOT / "build" / f"mna_netlist_runner{EXE}", entry):
            if exe.is_file() and os.access(exe, os.X_OK) and exe.suffix != ".c":
                return exe, None
        _build_cmake(out_dir, "mna_netlist_runner")
        return out_dir / "bin" / f"mna_netlist_runner{EXE}", None
    module_spec = importlib.util.spec_from_file_location("_sim_ys_project_runner", entry)
    if module_spec is None or module_spec.loader is None:
        raise ValueError(f"Cannot import project runner {entry}")
    module = importlib.util.module_from_spec(module_spec)
    # Load the selected runner without creating a bytecode cache in the project.
    exec(compile(entry.read_bytes(), str(entry), "exec"), vars(module))
    core_lib = module._find_core_lib(ROOT)
    if core_lib is None:
        for directory in (ROOT / "lib", ROOT / "build_cmake" / "lib"):
            core_lib = next((directory / name for name in CORE_LIBS if (directory / name).is_file()), None)
            if core_lib is not None:
                break
    if core_lib is None:
        _build_cmake(out_dir, "sim_ys_core")
        core_lib = next((out_dir / "lib" / name for name in CORE_LIBS
                         if (out_dir / "lib" / name).is_file()), None)
        if core_lib is None:
            raise FileNotFoundError("CMake did not produce sim_ys_core in the matrix lib directory")
    # Older project runners miss CMake's lib/ output subdirectory.
    module._find_core_lib = lambda _root: core_lib
    config = (ROOT / runner.get("config_path", entry.parent / "01_sim_config.json")).resolve()
    project = config.parent if (config.parent / "03_user_plant.c").is_file() else entry.parent
    return module.compile_user_runner(project, out_dir / "bin"), module._sub_env(core_lib)


def _override(config: dict, parts: tuple[str, ...], value: object) -> None:
    node = config
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) and part.isdecimal() else node[part]
    key = int(parts[-1]) if isinstance(node, list) and parts[-1].isdecimal() else parts[-1]
    if isinstance(node, dict) and key not in node:
        raise KeyError(key)
    node[key] = value


def _scenario_config(kind: str, base: dict, scenario: dict, locked: dict) -> dict:
    config = deepcopy(base)
    for path, value in _override_leaves(scenario["overrides"]):
        try:
            _override(config, path, value)
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError(f"{scenario['id']}: unknown override {'.'.join(path)!r}") from exc
    fields = {}
    if kind == "user_config":
        config.setdefault("simulation", {})
        fields["mode"] = scenario["mode"]
        if "t_stop_s" in scenario:
            fields["simulation.t_stop_s"] = scenario["t_stop_s"]
        if "steady_window_s" in scenario:
            fields["simulation.steady_window_start_s"], fields["simulation.steady_window_stop_s"] = scenario["steady_window_s"]
    elif kind == "mna_demo":
        config.setdefault("simulation", {})
        if "t_stop_s" in scenario:
            fields["simulation.t_stop_s"] = scenario["t_stop_s"]
    elif "t_stop_s" in scenario:
        fields["runner.t_stop_s"] = scenario["t_stop_s"]
    for path, value in fields.items():
        parts = _path_parts(path)
        section = config if len(parts) == 1 else config[parts[0]]
        if section.get(parts[-1]) != value:
            for name in locked:
                if _touches_locked(parts, _path_parts(name)):
                    raise ValueError(f"{scenario['id']}: {path} overlaps locked_hardware key {name!r}")
        section[parts[-1]] = value
    return config


def _fra_command(exe: Path, config_path: Path, config: dict, csv_path: Path, workers: int) -> list:
    fra = config["fra"]
    args = [sys.executable, ROOT / "tools" / "fra_sweep.py", "--runner", exe,
            "--sim-mode", config["mode"], "--config", config_path, "--out-csv", csv_path,
            "--workers", str(workers)]
    for flag, key in (
        ("mode", "mode"), ("f-start", "f_start_hz"), ("f-stop", "f_stop_hz"), ("points", "points"),
        ("amp", "amp"), ("settle-cycles", "settle_cycles"), ("meas-cycles", "meas_cycles"),
        ("warm-t-stop", "warm_t_stop_s"),
    ):
        if key in fra:
            args.extend([f"--{flag}", str(fra[key])])
    return args


def _execution_failure(spec: dict, scenario_id: str, run_id: str, path: Path, reason: str) -> dict:
    return _compact_diagnosis({
        "schema": "sim_ys.diagnosis.v1", "run_id": run_id, "project_name": spec["project_name"],
        "scenario_id": scenario_id, "verdict": "FAIL_SOLVER",
        "solver_trust": {
            "status": "UNTRUSTED", "step_h_min_s": 0, "newton_iters_max": 0, "rejected_total": 0,
            "isr_overruns": 0, "shoot_through_samples": 0, "notes": reason[:500],
        },
        "assertions": [], "first_failure_timeline": [], "suggested_zoom_windows": [],
        "saturation_profile": _saturation({}), "artifacts": {"wfs_path": str(path)},
    })


def _run_scenario(spec: dict, scenario: dict, config: dict, run_id: str, out_dir: Path,
                  executable: Path | None, env: dict | None, build_error: str, fra_workers: int,
                  reference_rtol: float | None = None) -> dict:
    scenario_dir = out_dir / scenario["id"]
    scenario_dir.mkdir(parents=True, exist_ok=True)
    wfs_path = scenario_dir / "run.wfs"
    stdout_path = scenario_dir / "stdout.txt"
    fra_csv = None
    convergence_status = "UNTESTED" if reference_rtol is None else "INCONCLUSIVE"
    if executable is None:
        diagnosis = _execution_failure(spec, scenario["id"], run_id, wfs_path, build_error)
    else:
        try:
            with TemporaryDirectory(prefix="work-", dir=scenario_dir) as temp_dir:
                work = Path(temp_dir)
                config_path = work / "config.json"
                work_wfs = work / wfs_path.name
                if spec["runner"]["kind"] == "mna_demo":
                    net_errors, _ = validate_mna_netlist_dict(config, base_dir=ROOT)
                    if net_errors:
                        raise ValueError("MNA netlist validation failed: " + "; ".join(net_errors[:8]))
                    try:
                        svg_root = render_netlist_svg(config)
                        ET.indent(svg_root)
                        ET.ElementTree(svg_root).write(scenario_dir / "topology.svg",
                                                        encoding="utf-8", xml_declaration=True)
                    except (KeyError, TypeError, ValueError, AttributeError) as exc:
                        print(f"{scenario['id']}: warning: topology SVG render failed: {exc}", file=sys.stderr)
                if spec["runner"]["kind"] == "user_config":
                    config_path.write_text(compact_json(config), encoding="utf-8")
                    cmd = [executable, "--config", config_path, "--mode", config["mode"], "--wfs-out", work_wfs]
                elif spec["runner"]["kind"] == "mna_demo":
                    config_path.write_text(compact_json(config), encoding="utf-8")
                    cmd = [executable, "--netlist", config_path, "--wfs-out", work_wfs]
                    if "t_stop_s" in scenario:
                        cmd.extend(["--t-stop", str(scenario["t_stop_s"])])
                    if "steady_window_s" in scenario:
                        cmd.extend([
                            "--steady-start", str(scenario["steady_window_s"][0]),
                            "--steady-stop", str(scenario["steady_window_s"][1]),
                        ])
                else:
                    runner = config["runner"]
                    cmd = [executable, work_wfs, str(runner["t_stop_s"]), str(runner["step_ns"])]
                with stdout_path.open("w", encoding="utf-8") as stream:
                    subprocess.run(cmd, cwd=work, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                   check=True, timeout=300)
                if spec["runner"]["kind"] == "mna_demo":
                    _check_mna_settings(stdout_path, config["simulation"])
                work_wfs.replace(wfs_path)
                if config.get("fra", {}).get("enabled", False):
                    fra_csv = scenario_dir / "fra.csv"
                    _run(_fra_command(executable, config_path, config, fra_csv, fra_workers), work, env, timeout=600)
                convergence_check = None
                reference_wfs = None
                if reference_rtol is not None:
                    mna = spec["runner"]["kind"] == "mna_demo"
                    simulation = dict(config["simulation"], rtol=reference_rtol)
                    step = simulation.get("max_step_s", 5e-6 if mna else None)
                    if step is not None and not any(
                        _touches_locked(("simulation", "max_step_s"), _path_parts(key))
                        for key in spec["locked_hardware"]
                    ):
                        simulation["max_step_s"] = step * 0.5
                    reference = {**config, "simulation": simulation}
                    config_path.write_text(compact_json(reference), encoding="utf-8")
                    try:
                        # The nominal waveform has already moved out of the runner's work directory.
                        with (work / "convergence_stdout.txt").open("w", encoding="utf-8") as stream:
                            subprocess.run(cmd, cwd=work, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                           check=True, timeout=300)
                        if mna:
                            _check_mna_settings(work / "convergence_stdout.txt", simulation)
                        if not work_wfs.is_file():
                            raise FileNotFoundError("Reference solver produced no WFS")
                        reference_wfs = work_wfs
                    except (OSError, subprocess.SubprocessError) as exc:
                        print(f"{scenario['id']}: convergence replay failed: {exc}", file=sys.stderr)
                        convergence_check = {"tolerance_v": CONVERGENCE_VOUT_V}
                diagnosis = diagnose_run(spec, scenario["id"], wfs_path, run_id, fra_csv=fra_csv,
                                         stdout_text=stdout_path, config=config, convergence_check=convergence_check,
                                         convergence_wfs=reference_wfs)
                if reference_wfs is not None:
                    # diagnose_run rejects missing deltas, excessive drift and untrusted replays.
                    convergence_status = "FAILED" if diagnosis["solver_trust"]["status"] == "UNTRUSTED" else "VERIFIED"
        except (OSError, ValueError, KeyError, BadZipFile, subprocess.SubprocessError) as exc:
            print(f"{scenario['id']}: {exc}", file=sys.stderr)
            diagnosis = _execution_failure(spec, scenario["id"], run_id, wfs_path, f"Runner or analysis failed: {exc}")
    (scenario_dir / "diagnosis.json").write_text(compact_json(diagnosis), encoding="utf-8")
    return {
        "scenario_id": scenario["id"],
        "verdict": diagnosis["verdict"],
        "worst_hard_margin": min((a["margin"] for a in diagnosis["assertions"] if a["severity"] == "hard"), default=None),
        "diagnosis_path": str(scenario_dir / "diagnosis.json"),
        "convergence_checked": convergence_status in ("VERIFIED", "FAILED"),
        "convergence_status": convergence_status,
    }


@contextmanager
def _ledger_lock(stream):
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def _append_ledger(ledger: Path, summary: dict) -> None:
    def score(record: dict) -> float:
        margin = record["worst_hard_margin"]
        return float("-inf") if margin is None else margin

    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a+", encoding="utf-8", newline="\n") as stream, _ledger_lock(stream):
        stream.seek(0)
        best = float("-inf")
        needs_newline = False
        for line in stream:
            needs_newline = not line.endswith("\n")
            if not line.strip():
                continue
            record = json.loads(line)
            if record["project_name"] == summary["project_name"] and record["verdict"] == "PASS":
                best = max(best, score(record))
        summary["is_best"] = summary["verdict"] == "PASS" and score(summary) >= best
        stream.write(("\n" if needs_newline else "") + compact_json(summary) + "\n")
        stream.flush()

def _collect_provenance(spec_path: Path, spec: dict, config_path: str | Path | None) -> dict:
    source_hashes: dict[str, str] = {}
    candidates: list[Path] = [spec_path.resolve()]
    runner = spec.get("runner", {})
    for rel in (runner.get("entrypoint"), config_path):
        if rel:
            p = (ROOT / rel).resolve()
            candidates.append(p)
            if p.parent.is_dir():
                for extra in ("02_user_controller.h", "03_user_plant.c"):
                    ep = p.parent / extra
                    if ep.is_file():
                        candidates.append(ep)
    for path in candidates:
        if path.is_file():
            try:
                key = path.relative_to(ROOT).as_posix()
            except ValueError:
                key = path.name
            source_hashes[key] = sha256(path.read_bytes()).hexdigest()
    locked_blob = compact_json(spec.get("locked_hardware", {})).encode("utf-8")
    git_rev = None
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=5)
        if proc.returncode == 0:
            git_rev = proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "spec_path": str(spec_path),
        "config_path": str(config_path) if config_path else None,
        "runner_kind": runner.get("kind"),
        "entrypoint": runner.get("entrypoint"),
        "locked_hardware_count": len(spec.get("locked_hardware", {})),
        "locked_hardware_sha256": sha256(locked_blob).hexdigest(),
        "source_files_sha256": source_hashes,
        "git_revision": git_rev,
    }


def run_matrix(spec_path: Path, *, scenarios: list[str] | None = None, workers: int | None = None,
               out_dir: Path | None = None, ledger: Path = Path("runs/ledger.jsonl"),
               run_id: str | None = None, verify_convergence: bool = False,
               generate_report: bool = False) -> dict:
    """Validate, run the selected scenarios in spec order and record the overall result."""
    errors, _ = validate_sim_spec_file(spec_path)
    if errors:
        raise ValueError("; ".join(errors))
    spec_bytes = spec_path.read_bytes()
    spec = json.loads(spec_bytes, object_pairs_hook=_object_with_unique_keys)
    errors, _ = validate_sim_spec_dict(spec)
    if errors:
        raise ValueError("; ".join(errors))
    runner = spec["runner"]
    if runner["kind"] not in ("user_config", "ucc28180_c", "mna_demo"):
        raise ValueError(f"Unsupported runner.kind {runner['kind']!r}")
    known_ids = {scenario["id"] for scenario in spec["scenarios"]}
    selected = known_ids if scenarios is None else set(scenarios)
    if not selected or selected - known_ids:
        raise ValueError(f"Invalid scenario selection: {', '.join(sorted(selected - known_ids))}")
    cases = [scenario for scenario in spec["scenarios"] if scenario["id"] in selected]

    run_id = run_id or uuid4().hex
    # Scenario IDs become immediate child directories of the output directory.
    directory_names = [case["id"] for case in cases]
    if out_dir is None:
        directory_names.append(run_id)
        out_dir = Path("runs") / run_id
    for name in directory_names:
        if Path(name).name != name or name in {".", ".."} or any(c in name for c in "\\:\x00"):
            raise ValueError(f"Invalid run or scenario directory name {name!r}")
    if any(case["id"].lower() in {"bin", "lib", "matrix_summary.json", "ledger.jsonl"} for case in cases):
        raise ValueError("Scenario ID conflicts with a matrix output path")
    if len({case["id"].lower() for case in cases}) != len(cases):
        raise ValueError("Selected scenario IDs must have distinct directory names")
    if workers is not None and workers < 1:
        raise ValueError("--workers must be positive")
    worker_limit = workers or (os.cpu_count() or 1)
    case_workers = min(worker_limit, len(cases))

    config_path = runner.get("config_path")
    if runner["kind"] == "user_config" and config_path is None:
        config_path = Path(runner["entrypoint"]).with_name("01_sim_config.json")
    if config_path:
        config_bytes = (ROOT / config_path).read_bytes()
        base_config = json.loads(config_bytes)
    else:
        base_config = {"runner": {"step_ns": 25.0, "t_stop_s": 1.0}}
    configs = [_scenario_config(runner["kind"], base_config, case, spec["locked_hardware"]) for case in cases]
    if not config_path:
        config_bytes = compact_json(dict(zip((case["id"] for case in cases), configs))).encode("utf-8")

    reference_rtols = {}
    if verify_convergence:
        if runner["kind"] not in ("user_config", "mna_demo"):
            raise ValueError("--verify-convergence requires a user_config or mna_demo runner with adjustable rtol")
        if any(_touches_locked(("simulation", "rtol"), _path_parts(name)) for name in spec["locked_hardware"]):
            raise ValueError("--verify-convergence cannot change locked simulation.rtol")
        transients = [(case["id"], config) for case, config in zip(cases, configs)
                      if not config.get("fra", {}).get("enabled", False)]
        if not transients:
            raise ValueError("--verify-convergence requires a selected transient scenario without FRA")
        nominal_id, nominal = next((item for item in transients if item[0] == "nominal_load_step"), transients[0])
        rtol = nominal.get("simulation", {}).get("rtol", 1e-5 if runner["kind"] == "mna_demo" else None)
        if not _finite(rtol) or rtol * 0.1 <= 0:
            raise ValueError(f"{nominal_id}: --verify-convergence requires a positive simulation.rtol")
        reference_rtols[nominal_id] = rtol * 0.1

    out_dir = out_dir.resolve()
    executable, env, build_error = None, None, ""
    try:
        executable, env = _compile_runner(spec, out_dir)
    except (OSError, ValueError, AttributeError, RuntimeError, subprocess.SubprocessError) as exc:
        build_error = f"Runner build failed: {exc}"
        print(build_error, file=sys.stderr)

    with ThreadPoolExecutor(max_workers=case_workers) as pool:
        futures = [pool.submit(_run_scenario, spec, case, config, run_id, out_dir,
                               executable, env, build_error, max(1, worker_limit // case_workers),
                               reference_rtols.get(case["id"]))
                   for case, config in zip(cases, configs)]
        results = [future.result() for future in futures]
    severity = ("FAIL_SOLVER", "FAIL_SAFETY", "FAIL_SPEC", "PASS")
    verdict = min((result["verdict"] for result in results), key=severity.index)
    convergence_candidates = [
        result for result, config in zip(results, configs)
        if not config.get("fra", {}).get("enabled", False)
    ]
    convergence_checked = [result for result in convergence_candidates if result.get("convergence_checked")]
    statuses = {r["convergence_status"] for r in convergence_candidates}
    if not verify_convergence:
        convergence_status = "DISABLED"
    elif "FAILED" in statuses:
        convergence_status = "FAILED"
    elif "INCONCLUSIVE" in statuses:
        convergence_status = "INCONCLUSIVE"
    elif statuses == {"VERIFIED"}:
        convergence_status = "VERIFIED"
    else:
        convergence_status = "PARTIAL"
    summary = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "project_name": spec["project_name"],
        "spec_sha256": sha256(spec_bytes).hexdigest(),
        "config_sha256": sha256(config_bytes).hexdigest(),
        "verify_convergence": verify_convergence,
        "convergence_status": convergence_status,
        "convergence_checked_count": len(convergence_checked),
        "convergence_candidate_count": len(convergence_candidates),
        "convergence_unchecked_scenarios": [r["scenario_id"] for r in convergence_candidates if not r.get("convergence_checked")],
        "provenance": _collect_provenance(spec_path, spec, config_path),
        "verdict": verdict,
        "passed_count": sum(result["verdict"] == "PASS" for result in results),
        "total_count": len(results),
        "worst_hard_margin": min((result["worst_hard_margin"] for result in results
                                  if result["worst_hard_margin"] is not None), default=None),
        "scenarios": results,
    }
    _append_ledger(ledger, summary)
    (out_dir / "matrix_summary.json").write_text(compact_json(summary), encoding="utf-8")
    if generate_report:
        from tools.glassbox_report import generate_glassbox_report
        report_path = out_dir / "glassbox_signoff.html"
        generate_glassbox_report(out_dir, out_html=report_path, spec_path=spec_path)
        summary["report_html"] = str(report_path)
        (out_dir / "matrix_summary.json").write_text(compact_json(summary), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--scenarios", help="Comma-separated scenario IDs (default: all)")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--ledger", type=Path, default=Path("runs/ledger.jsonl"))
    parser.add_argument("--run-id")
    parser.add_argument("--verify-convergence", action="store_true",
                        help="Replay the nominal transient (or first selected transient) at one tenth the relative tolerance")
    parser.add_argument("--report", action="store_true",
                        help="Also generate a self-contained glassbox_signoff.html evidence report in out-dir")
    args = parser.parse_args(argv)
    try:
        summary = run_matrix(args.spec, scenarios=[item.strip() for item in args.scenarios.split(",")]
                             if args.scenarios is not None else None, workers=args.workers,
                             out_dir=args.out_dir, ledger=args.ledger, run_id=args.run_id,
                             verify_convergence=args.verify_convergence, generate_report=args.report)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Matrix failed: {exc}", file=sys.stderr)
        return 1
    print(compact_json(summary))
    return 0 if summary["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
