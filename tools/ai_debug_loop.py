"""Bounded, isolated candidate evaluation for software-only SIM_YS debugging."""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any
from uuid import uuid4

SCHEMA = "sim_ys.ai_debug_loop.v1"
SIGN_OFF_BOUNDARY = "Software/Model PASS != Hardware/Bench Sign-Off"
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
_IGNORED_NAMES = {
    ".git", ".pytest_cache", ".mypy_cache", "__pycache__", "build", "build_cmake",
    "dist", "out", "runs",
}
_FORBIDDEN_PARTS = {".git", ".hg", ".svn", "build", "build_cmake", "dist", "out", "runs"}
_NON_SIMULATION_ROOTS = {".github", "DC", "mcu_adapters"}

_RUN_HELPER = r"""
import json
from pathlib import Path
import sys

checkout, project, spec, scenario, run_out, result_path = sys.argv[1:]
sys.path.insert(0, checkout)
from mcp.sim_ys_mcp.tools_impl import sim_run
from tools.diagnose_run import compact_json

result = sim_run(project, scenario, spec_path=spec, out_dir=run_out)
Path(result_path).write_text(compact_json(result), encoding="utf-8")
"""


class DebugLoopError(ValueError):
    """A candidate or loop input violated the bounded debug-loop contract."""


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _hash_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _hash_file(path: Path) -> str:
    return _hash_bytes(path.read_bytes())


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _source_path(repo: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise DebugLoopError("patch path must be a nonempty repository-relative string")
    relative = Path(value)
    if (".." in relative.parts or any(part in _FORBIDDEN_PARTS for part in relative.parts)
            or relative.parts[0] in _NON_SIMULATION_ROOTS
            or any("sdk" in part.lower() for part in relative.parts)):
        raise DebugLoopError(f"patch path is outside the software source boundary: {value!r}")
    path = (repo / relative).resolve()
    if not _inside(path, repo) or not path.is_file() or path.is_symlink():
        raise DebugLoopError(f"patch target must be an existing regular file: {value!r}")
    return path


def _validate_candidates(repo: Path, candidates: Any) -> list[dict[str, Any]]:
    if not isinstance(candidates, (list, tuple)) or not candidates:
        raise DebugLoopError("candidates must be a nonempty sequence")
    checked: list[dict[str, Any]] = []
    ids: set[str] = set()
    for raw in candidates:
        if not isinstance(raw, dict):
            raise DebugLoopError("each candidate must be an object")
        candidate_id = raw.get("id")
        if not isinstance(candidate_id, str) or not _ID_RE.fullmatch(candidate_id):
            raise DebugLoopError("candidate id must be a safe 1-64 character identifier")
        if candidate_id in ids:
            raise DebugLoopError(f"duplicate candidate id: {candidate_id}")
        ids.add(candidate_id)
        hypothesis = raw.get("hypothesis")
        evidence = raw.get("evidence")
        patch = raw.get("patch")
        if not isinstance(hypothesis, str) or not hypothesis.strip():
            raise DebugLoopError(f"{candidate_id}: hypothesis must be nonempty")
        if (not isinstance(evidence, list) or not evidence
                or any(not isinstance(item, str) or not item.strip() for item in evidence)):
            raise DebugLoopError(f"{candidate_id}: evidence must contain nonempty strings")
        if not isinstance(patch, list) or not patch:
            raise DebugLoopError(f"{candidate_id}: patch must contain at least one file")
        paths: set[str] = set()
        normalized = []
        for edit in patch:
            if not isinstance(edit, dict):
                raise DebugLoopError(f"{candidate_id}: patch entries must be objects")
            path = _source_path(repo, edit.get("path"))
            rel = path.relative_to(repo).as_posix()
            if rel in paths:
                raise DebugLoopError(f"{candidate_id}: duplicate patch path {rel}")
            paths.add(rel)
            expected = edit.get("expected_sha256")
            replacements = edit.get("replacements")
            if not isinstance(expected, str) or not _HASH_RE.fullmatch(expected):
                raise DebugLoopError(f"{candidate_id}: invalid expected_sha256 for {rel}")
            if not isinstance(replacements, list) or not replacements:
                raise DebugLoopError(f"{candidate_id}: replacements required for {rel}")
            clean_replacements = []
            for replacement in replacements:
                if not isinstance(replacement, dict):
                    raise DebugLoopError(f"{candidate_id}: replacement must be an object")
                find = replacement.get("find")
                replace = replacement.get("replace")
                count = replacement.get("count")
                if (not isinstance(find, str) or not find or not isinstance(replace, str)
                        or type(count) is not int or count < 1):
                    raise DebugLoopError(
                        f"{candidate_id}: replacement needs nonempty find, string replace, count >= 1")
                clean_replacements.append({"find": find, "replace": replace, "count": count})
            normalized.append({"path": rel, "expected_sha256": expected,
                               "replacements": clean_replacements})
        checked.append({"id": candidate_id, "hypothesis": hypothesis.strip(),
                        "evidence": list(evidence), "patch": normalized})
    return checked


def _ignore_copy(source: Path, output: Path):
    def ignore(directory: str, names: list[str]) -> set[str]:
        base = Path(directory)
        ignored = {name for name in names if name in _IGNORED_NAMES or name.endswith(".pyc")}
        for name in names:
            path = (base / name).resolve()
            if (base / name).is_symlink():
                ignored.add(name)
            if path == output or _inside(output, path):
                ignored.add(name)
        return ignored
    return ignore


def _copy_repo(source: Path, destination: Path, output: Path,
               deadline: float | None = None) -> None:
    def copy_file(src: str, dst: str) -> str:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("debug-loop wall budget exhausted during source isolation")
        return shutil.copy2(src, dst)

    shutil.copytree(source, destination, symlinks=False,
                    ignore=_ignore_copy(source, output), copy_function=copy_file)


def _apply_candidate(checkout: Path, candidate: dict[str, Any], diff_path: Path) -> list[dict[str, str]]:
    diff_lines: list[str] = []
    hashes = []
    for edit in candidate["patch"]:
        path = _source_path(checkout, edit["path"])
        before = path.read_bytes()
        before_hash = _hash_bytes(before)
        if before_hash != edit["expected_sha256"]:
            raise DebugLoopError(
                f"{candidate['id']}: hash guard failed for {edit['path']}: "
                f"expected {edit['expected_sha256']}, found {before_hash}")
        try:
            text = before.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DebugLoopError(f"{candidate['id']}: patch target is not UTF-8: {edit['path']}") from exc
        updated = text
        for replacement in edit["replacements"]:
            found = updated.count(replacement["find"])
            if found != replacement["count"]:
                raise DebugLoopError(
                    f"{candidate['id']}: {edit['path']} expected {replacement['count']} exact "
                    f"matches, found {found}")
            updated = updated.replace(replacement["find"], replacement["replace"],
                                      replacement["count"])
        after = updated.encode("utf-8")
        if after == before:
            raise DebugLoopError(f"{candidate['id']}: patch makes no byte change to {edit['path']}")
        path.write_bytes(after)
        after_hash = _hash_bytes(after)
        hashes.append({"path": edit["path"], "before_sha256": before_hash,
                       "after_sha256": after_hash})
        diff_lines.extend(difflib.unified_diff(
            text.splitlines(keepends=True), updated.splitlines(keepends=True),
            fromfile=f"a/{edit['path']}", tofile=f"b/{edit['path']}"))
    diff_path.parent.mkdir(parents=True, exist_ok=True)
    diff_path.write_text("".join(diff_lines), encoding="utf-8")
    return hashes


def _run_sim(checkout: Path, spec_relative: Path, scenario: str, run_dir: Path,
             deadline: float) -> tuple[dict[str, Any], dict[str, Any]]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("debug-loop wall budget exhausted")
    project = checkout / spec_relative.parent
    spec = checkout / spec_relative
    result_path = run_dir / "diagnosis.json"
    run_output = run_dir / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    if result_path.exists() or run_output.exists():
        raise RuntimeError(f"simulation output already exists: {run_dir}")
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(checkout)
    command = [sys.executable, "-c", _RUN_HELPER, str(checkout), str(project), str(spec),
               scenario, str(run_output), str(result_path)]
    started = time.monotonic()
    try:
        completed = subprocess.run(command, cwd=checkout, env=env, text=True,
                                   capture_output=True,
                                   timeout=remaining, check=False)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("debug-loop wall budget exhausted during simulation") from exc
    execution = {"returncode": completed.returncode,
                 "elapsed_s": round(time.monotonic() - started, 6),
                 "stdout_tail": completed.stdout[-2000:], "stderr_tail": completed.stderr[-4000:]}
    if completed.returncode != 0 or not result_path.is_file():
        raise RuntimeError(f"isolated SIM_YS runner failed: {execution}")
    diagnosis = json.loads(result_path.read_text(encoding="utf-8"))
    return diagnosis, execution


def _compare(repo: Path, baseline_path: Path, candidate_path: Path) -> dict[str, Any]:
    root = str(repo)
    if root not in sys.path:
        sys.path.insert(0, root)
    from mcp.sim_ys_mcp.tools_impl import sim_compare
    return sim_compare(str(baseline_path), str(candidate_path))


def _artifact_wfs(diagnosis: dict[str, Any], diagnosis_path: Path) -> Path | None:
    value = diagnosis.get("artifacts", {}).get("wfs_path")
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = diagnosis_path.parent / path
    return path.resolve()


def _acceptance(diagnosis: dict[str, Any], diagnosis_path: Path,
                comparison: dict[str, Any]) -> tuple[bool, list[str]]:
    failures = []
    if diagnosis.get("verdict") != "PASS":
        failures.append(f"candidate verdict is {diagnosis.get('verdict')!r}, not PASS")
    if diagnosis.get("solver_trust", {}).get("status") == "UNTRUSTED":
        failures.append("solver trust is UNTRUSTED")
    if any(item.get("severity") == "hard" and not item.get("passed")
           for item in diagnosis.get("assertions", [])):
        failures.append("one or more frozen hard assertions failed")
    wfs = _artifact_wfs(diagnosis, diagnosis_path)
    if wfs is None or not wfs.is_file():
        failures.append("fresh WFS artifact is missing")
    for regression in comparison.get("regressions", []):
        if (regression.get("reason") in {"scenario_removed", "assertion_removed", "new_failed_assertion"}
                or regression.get("passed_a") is True and regression.get("passed_b") is False):
            failures.append(f"hard comparison regression: {regression.get('reason')}")
    return not failures, failures


def run_debug_loop(repo_root: os.PathLike[str] | str, spec: os.PathLike[str] | str,
                   scenario: str, candidates: Any, output_dir: os.PathLike[str] | str, *,
                   max_iterations: int = 3, budget_s: float = 300.0,
                   diagnostics: dict[str, Any] | None = None) -> dict[str, Any]:
    """Evaluate evidence-linked patches in disposable copies of a software simulation repo."""
    repo = Path(repo_root).expanduser().resolve()
    output = Path(output_dir).expanduser().resolve()
    if not repo.is_dir():
        raise DebugLoopError("repo_root must be an existing directory")
    if output == repo:
        raise DebugLoopError("output_dir cannot be repo_root")
    spec_path = Path(spec)
    spec_path = (repo / spec_path).resolve() if not spec_path.is_absolute() else spec_path.resolve()
    if not _inside(spec_path, repo) or not spec_path.is_file() or spec_path.is_symlink():
        raise DebugLoopError("spec must be an existing regular file inside repo_root")
    if not isinstance(scenario, str) or not scenario:
        raise DebugLoopError("scenario must be a nonempty string")
    if type(max_iterations) is not int or not 1 <= max_iterations <= 32:
        raise DebugLoopError("max_iterations must be an integer in [1, 32]")
    if (type(budget_s) not in (int, float) or not math.isfinite(budget_s)
            or budget_s <= 0.0):
        raise DebugLoopError("budget_s must be a positive finite number")
    checked = _validate_candidates(repo, candidates)
    spec_relative = spec_path.relative_to(repo)
    if any(edit["path"] == spec_relative.as_posix()
           for candidate in checked for edit in candidate["patch"]):
        raise DebugLoopError("candidate patches cannot change the frozen acceptance specification")
    guarded_paths = sorted({edit["path"] for candidate in checked for edit in candidate["patch"]}
                           | {spec_relative.as_posix()})
    before_guard = {rel: _hash_file(repo / rel) for rel in guarded_paths}
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "report.json"
    if report_path.exists():
        raise DebugLoopError(f"output_dir already contains a debug-loop report: {report_path}")

    started = time.monotonic()
    deadline = started + float(budget_s)
    report: dict[str, Any] = {
        "schema": SCHEMA, "loop_id": uuid4().hex, "status": "RUNNING",
        "scenario": scenario, "spec": spec_relative.as_posix(),
        "spec_sha256": before_guard[spec_relative.as_posix()],
        "max_iterations": max_iterations, "budget_s": float(budget_s),
        "sign_off_boundary": SIGN_OFF_BOUNDARY, "baseline": None, "iterations": [],
        "accepted_candidate": None,
        "original_guard": {"before": before_guard, "after": None, "unchanged": None},
    }
    if diagnostics is not None:
        report["diagnostics"] = diagnostics
    try:
        with TemporaryDirectory(prefix="sim-ys-ai-debug-", dir=output) as work_value:
            work = Path(work_value)
            if time.monotonic() >= deadline:
                report["status"] = "BUDGET_EXHAUSTED"
                return report
            baseline_checkout = work / "baseline"
            _copy_repo(repo, baseline_checkout, output, deadline)
            baseline_dir = output / "baseline"
            baseline_diag, baseline_exec = _run_sim(
                baseline_checkout, spec_relative, scenario, baseline_dir, deadline)
            baseline_path = baseline_dir / "diagnosis.json"
            baseline_wfs = _artifact_wfs(baseline_diag, baseline_path)
            report["baseline"] = {
                "diagnosis_path": str(baseline_path), "verdict": baseline_diag.get("verdict"),
                "solver_trust": baseline_diag.get("solver_trust", {}).get("status"),
                "wfs_path": str(baseline_wfs) if baseline_wfs is not None else None,
                "execution": baseline_exec,
            }
            for index, candidate in enumerate(checked[:max_iterations], start=1):
                if time.monotonic() >= deadline:
                    report["status"] = "BUDGET_EXHAUSTED"
                    break
                iteration_dir = output / f"iteration-{index:02d}-{candidate['id']}"
                checkout = work / f"candidate-{index:02d}"
                entry: dict[str, Any] = {
                    "iteration": index, "candidate_id": candidate["id"],
                    "hypothesis": candidate["hypothesis"], "evidence": candidate["evidence"],
                    "status": "RUNNING", "acceptance_failures": [],
                }
                report["iterations"].append(entry)
                try:
                    _copy_repo(repo, checkout, output, deadline)
                    diff_path = iteration_dir / "candidate.diff"
                    hashes = _apply_candidate(checkout, candidate, diff_path)
                    diagnosis, execution = _run_sim(
                        checkout, spec_relative, scenario, iteration_dir, deadline)
                    diagnosis_path = iteration_dir / "diagnosis.json"
                    comparison = _compare(repo, baseline_path, diagnosis_path)
                    accepted, failures = _acceptance(diagnosis, diagnosis_path, comparison)
                    wfs = _artifact_wfs(diagnosis, diagnosis_path)
                    entry.update({
                        "status": "ACCEPTED" if accepted else "REJECTED",
                        "diagnosis_path": str(diagnosis_path), "verdict": diagnosis.get("verdict"),
                        "solver_trust": diagnosis.get("solver_trust", {}).get("status"),
                        "wfs_path": str(wfs) if wfs is not None else None,
                        "diff_path": str(diff_path), "changed_files": hashes,
                        "comparison": comparison, "acceptance_failures": failures,
                        "execution": execution,
                    })
                    if accepted:
                        report["accepted_candidate"] = candidate["id"]
                        report["status"] = "PASS"
                        break
                except TimeoutError as exc:
                    entry.update({"status": "BUDGET_EXHAUSTED", "error": str(exc)})
                    report["status"] = "BUDGET_EXHAUSTED"
                    break
                except (DebugLoopError, RuntimeError, OSError, ValueError, KeyError) as exc:
                    entry.update({"status": "REJECTED", "error": str(exc)})
            if report["status"] == "RUNNING":
                report["status"] = "NO_ACCEPTED_CANDIDATE"
    except TimeoutError as exc:
        report.update({"status": "BUDGET_EXHAUSTED", "error": str(exc)})
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        report.update({"status": "BASELINE_ERROR", "error": str(exc)})
    finally:
        after_guard = {rel: _hash_file(repo / rel) for rel in guarded_paths}
        report["original_guard"]["after"] = after_guard
        report["original_guard"]["unchanged"] = before_guard == after_guard
        report["elapsed_s"] = round(time.monotonic() - started, 6)
        _atomic_json(report_path, report)
    return report


__all__ = ["DebugLoopError", "run_debug_loop"]
