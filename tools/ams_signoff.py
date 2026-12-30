#!/usr/bin/env python3
"""Two-Stage Pre-Tapeout Verification & Strict Evidence Signoff Orchestrator (P0-01).

Stage 1 (Wide C99 Golden Exploration):
    Runs N PVT / fault corners in parallel via the fast pure-C99 Golden runner.
    Ranks corners by worst-case stress score / failure severity.

Stage 2 (Top-K RTL Shadow Lockstep Replay):
    Replays the Top-K critical corners through the Dual-Core C99 <-> RTL Shadow
    Lockstep runner and strictly validates execution evidence.

Strict Verdict State Machine (Zero False-PASS Guarantee):
    - INVALID_RESULT : Missing/malformed JSON output or missing required verdict keys.
    - NOT_RUN        : RTL was not actually executed (`rtl_executed != True`) or zero corners ran.
    - BLOCKED        : `total_checks <= 0`, or required modules not active/attached.
    - INCOMPLETE     : Required comparison fields missing from `checked_fields`.
    - INCONCLUSIVE   : Required operating modes not covered in `covered_modes`.
    - FAIL           : Real mismatch detected (`mismatch_count > 0`), `passed == False`, or non-zero exit.
    - PASS           : All required evidence present, complete, and clean.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any, Iterable

VALID_VERDICTS = (
    "PASS",
    "FAIL",
    "NOT_RUN",
    "BLOCKED",
    "INVALID_RESULT",
    "INCOMPLETE",
    "INCONCLUSIVE",
)

# Precedence when aggregating per-record verdicts into a signoff verdict
_VERDICT_SEVERITY = {
    "INVALID_RESULT": 6,
    "NOT_RUN": 5,
    "BLOCKED": 4,
    "FAIL": 3,
    "INCOMPLETE": 2,
    "INCONCLUSIVE": 1,
    "PASS": 0,
}


@dataclass(frozen=True)
class SignoffCorner:
    corner_id: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SignoffPolicy:
    """Evidence requirements that must be satisfied for a PASS verdict."""

    require_rtl_executed: bool = True
    min_total_checks: int = 1
    required_modules: tuple[str, ...] = ()
    required_fields: tuple[str, ...] = ()
    required_modes: tuple[str, ...] = ()


@dataclass
class C99ExploreRecord:
    corner: SignoffCorner
    returncode: int
    wall_s: float
    verdict: str
    passed: bool
    stress_score: float
    reason: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "corner_id": self.corner.corner_id,
            "params": self.corner.params,
            "returncode": self.returncode,
            "wall_s": self.wall_s,
            "verdict": self.verdict,
            "passed": self.passed,
            "reason": self.reason,
            "stress_score": self.stress_score,
            "metrics": self.metrics,
        }


@dataclass
class LockstepReplayRecord:
    corner: SignoffCorner
    returncode: int
    wall_s: float
    verdict: str
    passed: bool
    reason: str
    rtl_executed: bool
    total_checks: int
    mismatch_count: int
    first_mismatch_time_s: float | None = None
    first_mismatch_tick: int | None = None
    expected_l2e: int | None = None
    actual_l2e: int | None = None
    expected_fsm: int | None = None
    actual_fsm: int | None = None
    mismatch_fields: list[str] = field(default_factory=list)
    active_modules: list[str] = field(default_factory=list)
    checked_fields: list[str] = field(default_factory=list)
    covered_modes: list[str] = field(default_factory=list)
    wfs_path: str | None = None
    fst_path: str | None = None
    ckpt_path: str | None = None
    replay_path: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "corner_id": self.corner.corner_id,
            "params": self.corner.params,
            "returncode": self.returncode,
            "wall_s": self.wall_s,
            "verdict": self.verdict,
            "passed": self.passed,
            "reason": self.reason,
            "rtl_executed": self.rtl_executed,
            "total_checks": self.total_checks,
            "mismatch_count": self.mismatch_count,
            "first_mismatch_time_s": self.first_mismatch_time_s,
            "first_mismatch_tick": self.first_mismatch_tick,
            "expected_l2e": self.expected_l2e,
            "actual_l2e": self.actual_l2e,
            "expected_fsm": self.expected_fsm,
            "actual_fsm": self.actual_fsm,
            "mismatch_fields": self.mismatch_fields,
            "active_modules": self.active_modules,
            "checked_fields": self.checked_fields,
            "covered_modes": self.covered_modes,
            "evidence": {
                "wfs": self.wfs_path,
                "fst": self.fst_path,
                "syckpt2": self.ckpt_path,
                "replay": self.replay_path,
            },
            "metrics": self.metrics,
        }


def _parse_last_json(stdout: str) -> dict[str, Any] | None:
    """Return the last valid JSON object printed to stdout, or None if absent."""
    for line in reversed(stdout.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def _as_str_list(val: Any) -> list[str]:
    if isinstance(val, (list, tuple)):
        return [str(x) for x in val if isinstance(x, (str, int, float))]
    return []


def evaluate_c99_evidence(returncode: int, metrics: dict[str, Any] | None) -> tuple[str, bool, str, float]:
    """Strictly evaluate Stage-1 C99 runner output without silent false-PASS."""
    if metrics is None:
        return ("INVALID_RESULT", False, "missing valid JSON payload on stdout", 1e6)
    if "passed" not in metrics or not isinstance(metrics["passed"], bool):
        return ("INVALID_RESULT", False, "JSON missing boolean 'passed' field", 1e6)
    passed_flag = bool(metrics["passed"])
    if returncode != 0 or not passed_flag:
        stress = float(metrics.get("stress_score", 1e6))
        reason = f"runner exited {returncode}" if returncode != 0 else "runner reported passed=False"
        return ("FAIL", False, reason, stress)
    stress = float(metrics.get("stress_score", 0.0))
    return ("PASS", True, "ok", stress)


def evaluate_lockstep_evidence(
    returncode: int,
    metrics: dict[str, Any] | None,
    policy: SignoffPolicy,
) -> tuple[str, bool, str, bool, int, int]:
    """Strictly evaluate Stage-2 Lockstep evidence against ``policy``.

    Returns ``(verdict, passed, reason, rtl_executed, total_checks, mismatch_count)``.
    """
    if metrics is None:
        return ("INVALID_RESULT", False, "missing valid JSON payload on stdout", False, 0, -1)

    if "passed" not in metrics or not isinstance(metrics["passed"], bool):
        return ("INVALID_RESULT", False, "JSON missing boolean 'passed' field", False, 0, -1)
    if "mismatch_count" not in metrics or not isinstance(metrics["mismatch_count"], int) or isinstance(metrics["mismatch_count"], bool):
        return ("INVALID_RESULT", False, "JSON missing integer 'mismatch_count' field", False, 0, -1)

    mismatch_count = int(metrics["mismatch_count"])
    rtl_executed = bool(metrics.get("rtl_executed", False))
    raw_checks = metrics.get("total_checks")
    total_checks = int(raw_checks) if (isinstance(raw_checks, int) and not isinstance(raw_checks, bool)) else 0

    # Real mismatches / non-zero exit take immediate FAIL priority if RTL ran or mismatch reported
    if mismatch_count > 0:
        return ("FAIL", False, f"detected {mismatch_count} lockstep mismatch(es)", rtl_executed, total_checks, mismatch_count)
    if returncode != 0 or not bool(metrics["passed"]):
        reason = f"runner exited {returncode}" if returncode != 0 else "runner reported passed=False"
        return ("FAIL", False, reason, rtl_executed, total_checks, mismatch_count)

    # Evidence completeness gates (never allow silent PASS!)
    if policy.require_rtl_executed and not rtl_executed:
        return ("NOT_RUN", False, "RTL execution not confirmed (rtl_executed != true)", False, total_checks, mismatch_count)

    if total_checks < policy.min_total_checks:
        return (
            "BLOCKED",
            False,
            f"insufficient lockstep checks ({total_checks} < {policy.min_total_checks})",
            rtl_executed,
            total_checks,
            mismatch_count,
        )

    active_modules = set(_as_str_list(metrics.get("active_modules")))
    if policy.required_modules:
        missing_mods = sorted(set(policy.required_modules) - active_modules)
        if missing_mods:
            return (
                "BLOCKED",
                False,
                f"required module(s) not attached/active: {', '.join(missing_mods)}",
                rtl_executed,
                total_checks,
                mismatch_count,
            )

    checked_fields = set(_as_str_list(metrics.get("checked_fields")))
    if policy.required_fields:
        missing_fields = sorted(set(policy.required_fields) - checked_fields)
        if missing_fields:
            return (
                "INCOMPLETE",
                False,
                f"required lockstep field(s) not verified: {', '.join(missing_fields)}",
                rtl_executed,
                total_checks,
                mismatch_count,
            )

    covered_modes = set(_as_str_list(metrics.get("covered_modes")))
    if policy.required_modes:
        missing_modes = sorted(set(policy.required_modes) - covered_modes)
        if missing_modes:
            return (
                "INCONCLUSIVE",
                False,
                f"required operating mode(s) not covered: {', '.join(missing_modes)}",
                rtl_executed,
                total_checks,
                mismatch_count,
            )

    return ("PASS", True, "ok", rtl_executed, total_checks, mismatch_count)


def _worst_verdict(verdicts: Iterable[str]) -> str:
    worst = "PASS"
    for v in verdicts:
        if _VERDICT_SEVERITY.get(v, 99) > _VERDICT_SEVERITY.get(worst, 0):
            worst = v
    return worst


def _run_c99_one(cmd_prefix: list[str], corner: SignoffCorner, timeout_s: float) -> C99ExploreRecord:
    t0 = time.perf_counter()
    cmd = list(cmd_prefix) + [
        "--corner-id", corner.corner_id,
        "--params-json", json.dumps(corner.params, separators=(",", ":")),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
    dt = time.perf_counter() - t0
    metrics = _parse_last_json(res.stdout)
    verdict, passed, reason, stress = evaluate_c99_evidence(res.returncode, metrics)
    return C99ExploreRecord(
        corner=corner,
        returncode=res.returncode,
        wall_s=dt,
        verdict=verdict,
        passed=passed,
        stress_score=stress,
        reason=reason,
        metrics=metrics or {},
    )


def _run_lockstep_one(
    cmd_prefix: list[str],
    corner: SignoffCorner,
    evidence_dir: Path,
    timeout_s: float,
    policy: SignoffPolicy,
) -> LockstepReplayRecord:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    wfs_path = evidence_dir / f"{corner.corner_id}.wfs"
    fst_path = evidence_dir / f"{corner.corner_id}.fst"
    ckpt_path = evidence_dir / f"{corner.corner_id}.syckpt2"
    replay_path = evidence_dir / f"{corner.corner_id}.replay.jsonl"

    t0 = time.perf_counter()
    cmd = list(cmd_prefix) + [
        "--corner-id", corner.corner_id,
        "--params-json", json.dumps(corner.params, separators=(",", ":")),
        "--wfs-out", str(wfs_path),
        "--fst-out", str(fst_path),
        "--ckpt-out", str(ckpt_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
    dt = time.perf_counter() - t0
    metrics = _parse_last_json(res.stdout)

    verdict, passed, reason, rtl_executed, total_checks, mismatch_count = evaluate_lockstep_evidence(
        res.returncode, metrics, policy
    )
    m = metrics or {}
    return LockstepReplayRecord(
        corner=corner,
        returncode=res.returncode,
        wall_s=dt,
        verdict=verdict,
        passed=passed,
        reason=reason,
        rtl_executed=rtl_executed,
        total_checks=total_checks,
        mismatch_count=mismatch_count,
        first_mismatch_time_s=m.get("first_mismatch_time_s"),
        first_mismatch_tick=m.get("first_mismatch_tick"),
        expected_l2e=m.get("expected_l2e"),
        actual_l2e=m.get("actual_l2e"),
        expected_fsm=m.get("expected_fsm"),
        actual_fsm=m.get("actual_fsm"),
        mismatch_fields=_as_str_list(m.get("mismatch_fields")),
        active_modules=_as_str_list(m.get("active_modules")),
        checked_fields=_as_str_list(m.get("checked_fields")),
        covered_modes=_as_str_list(m.get("covered_modes")),
        wfs_path=str(wfs_path) if wfs_path.exists() else None,
        fst_path=str(fst_path) if fst_path.exists() else None,
        ckpt_path=str(ckpt_path) if ckpt_path.exists() else None,
        replay_path=str(replay_path) if replay_path.exists() else m.get("replay_path"),
        metrics=m,
    )


def generate_pvt_fault_corners(
    *,
    vin_values: list[float],
    load_values: list[float],
    comp_offset_mv: list[float] = (-10.0, 0.0, 10.0),
    clk_skew_pct: list[float] = (-3.0, 0.0, 3.0),
    fault_modes: list[str] = ("none",),
) -> list[SignoffCorner]:
    """Generate a structured PVT + fault corner matrix for Stage 1 C99 exploration."""
    corners: list[SignoffCorner] = []
    idx = 0
    for vin in vin_values:
        for load in load_values:
            for ofs in comp_offset_mv:
                for clk in clk_skew_pct:
                    for fm in fault_modes:
                        idx += 1
                        cid = f"c{idx:04d}_v{int(round(vin))}_ld{load:g}_o{int(round(ofs))}_ck{clk:g}_{fm}"
                        corners.append(SignoffCorner(
                            corner_id=cid,
                            params={
                                "vin_v": float(vin),
                                "load_a": float(load),
                                "comp_offset_mv": float(ofs),
                                "clk_skew_pct": float(clk),
                                "fault_mode": str(fm),
                            },
                        ))
    return corners


def run_two_stage_signoff(
    *,
    corners: list[SignoffCorner],
    c99_runner_cmd: list[str],
    lockstep_runner_cmd: list[str],
    out_dir: Path,
    top_k: int = 20,
    workers: int | None = None,
    timeout_s: float = 60.0,
    policy: SignoffPolicy | None = None,
) -> dict[str, Any]:
    """Execute Stage 1 (parallel C99 Golden exploration) -> Stage 2 (Top-K RTL Lockstep replay)."""
    eff_policy = policy or SignoffPolicy()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_root = out_dir / "lockstep_evidence"

    if not corners:
        report = {
            "schema": "sim_ys.ams_signoff_report.v2",
            "verdict": "NOT_RUN",
            "passed": False,
            "reason": "no corners supplied",
            "summary": {
                "total_c99_corners": 0,
                "c99_failed_corners": 0,
                "stage1_wall_s": 0.0,
                "top_k_replayed": 0,
                "lockstep_mismatches": 0,
                "total_lockstep_checks": 0,
                "stage2_wall_s": 0.0,
            },
            "top_k_corners": [],
            "lockstep_replays": [],
        }
        (out_dir / "signoff_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    max_workers = workers if (workers and workers > 0) else min(len(corners) or 1, os.cpu_count() or 4)

    # Stage 1: Fast parallel C99 Golden corner sweep
    t_s1_0 = time.perf_counter()
    c99_records: list[C99ExploreRecord] = []
    if max_workers == 1 or len(corners) <= 1:
        for c in corners:
            c99_records.append(_run_c99_one(c99_runner_cmd, c, timeout_s))
    else:
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_run_c99_one, c99_runner_cmd, c, timeout_s) for c in corners]
            for fut in as_completed(futs):
                c99_records.append(fut.result())
    stage1_wall_s = time.perf_counter() - t_s1_0

    # Rank: failing corners first, then descending stress_score, tie-break by corner_id
    c99_ranked = sorted(
        c99_records,
        key=lambda r: (0 if not r.passed else 1, -r.stress_score, r.corner.corner_id),
    )
    selected = c99_ranked[: max(1, min(int(top_k), len(c99_ranked)))] if c99_ranked else []

    # Stage 2: Replay Top-K critical corners in Dual-Core C99 <-> RTL Shadow Lockstep
    t_s2_0 = time.perf_counter()
    lockstep_records: list[LockstepReplayRecord] = []
    for rec in selected:
        ev_dir = evidence_root / rec.corner.corner_id
        lockstep_records.append(_run_lockstep_one(lockstep_runner_cmd, rec.corner, ev_dir, timeout_s, eff_policy))
    stage2_wall_s = time.perf_counter() - t_s2_0

    c99_failures = [r for r in c99_ranked if not r.passed]
    lockstep_failures = [r for r in lockstep_records if not r.passed]
    lockstep_mismatches = [r for r in lockstep_records if r.mismatch_count > 0]
    total_lockstep_checks = sum(max(0, r.total_checks) for r in lockstep_records)

    all_verdicts = [r.verdict for r in c99_ranked] + [r.verdict for r in lockstep_records]
    overall_verdict = _worst_verdict(all_verdicts)
    if not lockstep_records:
        overall_verdict = "NOT_RUN"
    signoff_passed = overall_verdict == "PASS"

    first_bad = next((r for r in lockstep_records if not r.passed), None) or next(
        (r for r in c99_ranked if not r.passed), None
    )

    report: dict[str, Any] = {
        "schema": "sim_ys.ams_signoff_report.v2",
        "verdict": overall_verdict,
        "passed": signoff_passed,
        "reason": "all evidence verified" if signoff_passed else (first_bad.reason if first_bad else overall_verdict),
        "policy": {
            "require_rtl_executed": eff_policy.require_rtl_executed,
            "min_total_checks": eff_policy.min_total_checks,
            "required_modules": list(eff_policy.required_modules),
            "required_fields": list(eff_policy.required_fields),
            "required_modes": list(eff_policy.required_modes),
        },
        "summary": {
            "total_c99_corners": len(c99_records),
            "c99_failed_corners": len(c99_failures),
            "stage1_wall_s": stage1_wall_s,
            "top_k_replayed": len(lockstep_records),
            "lockstep_failed_corners": len(lockstep_failures),
            "lockstep_mismatches": len(lockstep_mismatches),
            "total_lockstep_checks": total_lockstep_checks,
            "stage2_wall_s": stage2_wall_s,
        },
        "top_k_corners": [r.as_dict() for r in selected],
        "lockstep_replays": [r.as_dict() for r in lockstep_records],
    }

    report_path = out_dir / "signoff_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS 2-Stage Pre-Tapeout C99->RTL Lockstep Signoff")
    parser.add_argument("--corners-json", required=True, help="JSON list of {corner_id, params} objects")
    parser.add_argument("--c99-cmd", required=True, help="Fast C99 Golden runner executable path")
    parser.add_argument("--lockstep-cmd", required=True, help="Dual-Core C99<->RTL Lockstep runner executable path")
    parser.add_argument("--out-dir", required=True, help="Output directory for signoff_report.json and evidence")
    parser.add_argument("--top-k", type=int, default=20, help="Number of worst corners to replay in RTL Lockstep")
    parser.add_argument("--workers", type=int, default=0, help="Parallel workers for Stage 1 (0 = auto)")
    parser.add_argument("--min-checks", type=int, default=1, help="Minimum lockstep checks required per corner")
    parser.add_argument("--require-module", action="append", default=[], help="Module that must be active in RTL")
    parser.add_argument("--require-field", action="append", default=[], help="Output field that must be checked")
    parser.add_argument("--require-mode", action="append", default=[], help="Operating mode that must be covered")
    args = parser.parse_args(argv)

    raw = json.loads(Path(args.corners_json).read_text(encoding="utf-8"))
    corners = [SignoffCorner(c["corner_id"], c.get("params", {})) for c in raw]
    policy = SignoffPolicy(
        require_rtl_executed=True,
        min_total_checks=args.min_checks,
        required_modules=tuple(args.require_module),
        required_fields=tuple(args.require_field),
        required_modes=tuple(args.require_mode),
    )
    rep = run_two_stage_signoff(
        corners=corners,
        c99_runner_cmd=[args.c99_cmd],
        lockstep_runner_cmd=[args.lockstep_cmd],
        out_dir=Path(args.out_dir),
        top_k=args.top_k,
        workers=args.workers or None,
        policy=policy,
    )
    s = rep["summary"]
    print(f"=== SIM_YS Pre-Tapeout Lockstep Signoff: {rep['verdict']} ({rep['reason']}) ===")
    print(f"Stage 1 (C99 Golden) : {s['total_c99_corners']} corners in {s['stage1_wall_s']:.2f} s "
          f"(failed={s['c99_failed_corners']})")
    print(f"Stage 2 (RTL Lockstep): {s['top_k_replayed']} worst corners in {s['stage2_wall_s']:.2f} s "
          f"(checks={s['total_lockstep_checks']}, mismatches={s['lockstep_mismatches']})")
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
