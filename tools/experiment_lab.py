#!/usr/bin/env python3
"""Agent Loop Experiment Engine (`experiment.*` L0-L4 Substrate).

Implements all 12 standardized APIs, 6 loop types, and 5 ironclad guardrails so
external AI Agents (Codex, Claude Code, etc.) can run rigorous, reproducible,
falsification-first power-electronics experiments without modifying physics or
lowering acceptance criteria:

  6 Loop Types:
    debug, optimization, research, adversarial, design, calibration

  12 APIs:
    P0: experiment_create, experiment_fork, simulation_batch,
        simulation_checkpoint, simulation_restore, waveform_measure,
        verification_evaluate, experiment_compare
    P1: experiment_search_worst, experiment_optimize,
        experiment_explain, experiment_archive

  5 Ironclad Guardrails:
    1. Frozen physical model (`model_freeze_sha256` -> MODEL_TAMPER_REJECTED)
    2. Frozen acceptance criteria (`spec_freeze_sha256` -> SPEC_TAMPER_REJECTED)
    3. Held-out independent validation set (`opt_scenarios` vs `holdout_scenarios`)
    4. Counterexample-first verification (caps evidence_grade at INFERRED until searched)
    5. Resource & doom-loop budget guard (`max_wall_s`, `max_evals`, `max_stall_rounds`)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.adversarial_hunt import hunt_worst_case
from tools.counterfactual_lab import run_counterfactual_ablation
from tools.inverse_design import run_inverse_design
from tools.knowledge_base import DEFAULT_KB_DIR, add_case
from tools.sim_daemon import SimDaemonPool, probe_map

SCHEMA_MANIFEST = "sim_ys.experiment_manifest.v1"
VALID_LOOP_TYPES = ("debug", "optimization", "research", "adversarial", "design", "calibration")
DEFAULT_RUNS_DIR = ROOT / "runs" / "experiments"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _exp_dir(exp_id: str, root_dir: Path | str = DEFAULT_RUNS_DIR) -> Path:
    return Path(root_dir).resolve() / exp_id


def _load_manifest(exp_id: str, root_dir: Path | str = DEFAULT_RUNS_DIR) -> tuple[Path, dict[str, Any]]:
    edir = _exp_dir(exp_id, root_dir)
    mp = edir / "manifest.json"
    if not mp.is_file():
        raise FileNotFoundError(f"Experiment not found: {exp_id}")
    return edir, json.loads(mp.read_text(encoding="utf-8"))


def _save_manifest(edir: Path, manifest: dict[str, Any]) -> None:
    tmp = edir / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(edir / "manifest.json")


def _append_ledger(edir: Path, event: str, payload: dict[str, Any]) -> None:
    entry = {"timestamp": _now_iso(), "event": event, **payload}
    with (edir / "ledger.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _check_model_integrity(manifest: dict[str, Any], intervention: dict[str, Any] | None = None) -> dict[str, Any] | None:
    nl = Path(manifest["netlist_path"])
    if not nl.is_file():
        return {"ok": False, "error_code": "MODEL_TAMPER_REJECTED", "error": f"Frozen netlist missing: {nl}"}
    cur_sha = _file_sha256(nl)
    if cur_sha != manifest["model_freeze_sha256"]:
        return {
            "ok": False,
            "error_code": "MODEL_TAMPER_REJECTED",
            "error": f"Netlist SHA-256 changed ({cur_sha[:12]} != {manifest['model_freeze_sha256'][:12]})",
        }
    # In non-design loops, forbid element overrides touching physical/locked hardware
    if intervention and manifest["loop_type"] != "design":
        eos = intervention.get("elem_overrides") or []
        locked = set(manifest.get("locked_hardware") or [])
        for eo in eos:
            ename = str(eo.get("elem", ""))
            # Load-step sweeps on Rload/Vin allowed only when explicitly flagged as scenario disturbances
            if eo.get("scenario_disturbance"):
                continue
            if not locked or ename in locked:
                return {
                    "ok": False,
                    "error_code": "MODEL_TAMPER_REJECTED",
                    "error": f"Non-design loop '{manifest['loop_type']}' cannot mutate physical element '{ename}'",
                }
    return None


def _check_spec_integrity(manifest: dict[str, Any], override_spec: dict[str, Any] | None = None) -> dict[str, Any] | None:
    spec_sha = _canonical_sha256(manifest["acceptance_spec"])
    if spec_sha != manifest["spec_freeze_sha256"]:
        return {
            "ok": False,
            "error_code": "SPEC_TAMPER_REJECTED",
            "error": "Stored acceptance_spec hash mismatch",
        }
    if override_spec is not None and _canonical_sha256(override_spec) != manifest["spec_freeze_sha256"]:
        return {
            "ok": False,
            "error_code": "SPEC_TAMPER_REJECTED",
            "error": "Attempted to modify, relax, or drop frozen acceptance_spec assertions",
        }
    return None


def _check_budget(manifest: dict[str, Any], extra_evals: int = 0) -> dict[str, Any] | None:
    budget = manifest.get("budget") or {}
    usage = manifest.get("usage") or {}
    elapsed = time.time() - float(manifest.get("created_epoch", time.time()))
    max_wall = float(budget.get("max_wall_s", 3600.0))
    max_evals = int(budget.get("max_evals", 5000))
    max_stall = int(budget.get("max_stall_rounds", 20))
    if elapsed > max_wall:
        return {"ok": False, "status": "BUDGET_EXHAUSTED", "error_code": "BUDGET_EXHAUSTED", "error": f"Wall-time budget exceeded ({elapsed:.1f}s > {max_wall:.1f}s)"}
    if int(usage.get("evals", 0)) + extra_evals > max_evals:
        return {"ok": False, "status": "BUDGET_EXHAUSTED", "error_code": "BUDGET_EXHAUSTED", "error": f"Eval budget exceeded ({usage.get('evals', 0)}+{extra_evals} > {max_evals})"}
    if int(usage.get("stall_rounds", 0)) >= max_stall:
        return {"ok": False, "status": "STALL_STOPPED", "error_code": "STALL_STOPPED", "error": f"Consecutive stall rounds reached {max_stall}"}
    return None


def _eval_assertions(res: dict[str, Any], spec: dict[str, Any]) -> tuple[bool, list[dict[str, Any]], float]:
    assertions = spec.get("assertions") or []
    pm = probe_map(res)
    checks: list[dict[str, Any]] = []
    all_ok = bool(res.get("ok")) and bool(res.get("finite", True))
    if int(res.get("shoot_through", 0)) > 0:
        all_ok = False
        checks.append({"name": "shoot_through", "pass": False, "actual": res.get("shoot_through"), "limit": "==0"})
    if int(res.get("isr_overruns", 0)) > 0 and spec.get("forbid_isr_overrun", True):
        all_ok = False
        checks.append({"name": "isr_overruns", "pass": False, "actual": res.get("isr_overruns"), "limit": "==0"})
    penalty = 0.0 if all_ok else 100.0
    for rule in assertions:
        metric = str(rule.get("metric", "mean"))
        sig = str(rule.get("signal", "vout_v"))
        if metric in ("recovery_time_s", "shoot_through", "isr_overruns"):
            val = res.get(metric)
        else:
            st = pm.get(sig)
            val = st.get(metric) if st else None
        ok = isinstance(val, (int, float))
        if ok:
            vf = float(val)
            if "min" in rule and vf < float(rule["min"]):
                ok = False
                penalty += float(rule["min"]) - vf
            if "max" in rule and vf > float(rule["max"]):
                ok = False
                penalty += vf - float(rule["max"])
        else:
            penalty += 50.0
        if not ok:
            all_ok = False
        checks.append({
            "name": rule.get("name") or f"{sig}.{metric}",
            "pass": ok,
            "actual": val,
            "min": rule.get("min"),
            "max": rule.get("max"),
        })
    return all_ok, checks, penalty


# ---- P0 APIs (1..8) ----

def experiment_create(
    title: str,
    loop_type: str,
    netlist_path: str | Path,
    *,
    goal: str = "",
    acceptance_spec: dict[str, Any] | None = None,
    opt_scenarios: list[dict[str, Any]] | None = None,
    holdout_scenarios: list[dict[str, Any]] | None = None,
    locked_hardware: list[str] | None = None,
    budget: dict[str, Any] | None = None,
    exp_id: str | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 1: Create a frozen, guarded experiment workspace."""
    if loop_type not in VALID_LOOP_TYPES:
        raise ValueError(f"Unsupported loop_type '{loop_type}'; must be one of {VALID_LOOP_TYPES}")
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    nl_doc = json.loads(nl.read_text(encoding="utf-8"))
    eid = exp_id or f"exp_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    edir = _exp_dir(eid, runs_dir)
    (edir / "branches").mkdir(parents=True, exist_ok=True)
    (edir / "verdicts").mkdir(parents=True, exist_ok=True)
    (edir / "checkpoints").mkdir(parents=True, exist_ok=True)

    spec = dict(acceptance_spec or {"forbid_isr_overrun": True, "assertions": []})
    locked = list(locked_hardware or [e["name"] for e in nl_doc.get("elements", []) if isinstance(e, dict) and e.get("name")])
    manifest: dict[str, Any] = {
        "schema": SCHEMA_MANIFEST,
        "exp_id": eid,
        "title": title,
        "goal": goal,
        "loop_type": loop_type,
        "status": "ACTIVE",
        "created_at": _now_iso(),
        "created_epoch": time.time(),
        "netlist_path": str(nl),
        "model_freeze_sha256": _file_sha256(nl),
        "acceptance_spec": spec,
        "spec_freeze_sha256": _canonical_sha256(spec),
        "locked_hardware": locked,
        "opt_scenarios": list(opt_scenarios or [{"id": "nominal", "intervention": {}}]),
        "holdout_scenarios": list(holdout_scenarios or [{"id": "holdout_nominal", "intervention": {}}]),
        "budget": {
            "max_wall_s": float((budget or {}).get("max_wall_s", 1800.0)),
            "max_evals": int((budget or {}).get("max_evals", 500)),
            "max_stall_rounds": int((budget or {}).get("max_stall_rounds", 8)),
        },
        "usage": {
            "evals": 0,
            "stall_rounds": 0,
            "best_score": None,
        },
        "branches": {},
        "adversarial_checked": {},
        "checkpoints": {},
    }
    _save_manifest(edir, manifest)
    _append_ledger(edir, "create", {"title": title, "loop_type": loop_type, "model_sha": manifest["model_freeze_sha256"][:12]})
    return {"ok": True, "exp_id": eid, "exp_dir": str(edir), "manifest": manifest}


def experiment_fork(
    exp_id: str,
    branch_id: str,
    *,
    parent_id: str | None = None,
    intervention: dict[str, Any] | None = None,
    hypothesis: str = "",
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 2: Fork a new candidate strategy/intervention branch under guardrails."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    iv = dict(intervention or {})
    err = _check_model_integrity(manifest, iv) or _check_spec_integrity(manifest)
    if err:
        _append_ledger(edir, "guardrail_reject", {"branch_id": branch_id, **err})
        return err
    parent_iv: dict[str, Any] = {}
    if parent_id and parent_id in manifest["branches"]:
        parent_iv = dict(manifest["branches"][parent_id].get("intervention") or {})
    merged = {**parent_iv, **iv}
    bdir = edir / "branches" / branch_id
    bdir.mkdir(parents=True, exist_ok=True)
    branch_rec = {
        "branch_id": branch_id,
        "parent_id": parent_id,
        "hypothesis": hypothesis,
        "intervention": merged,
        "created_at": _now_iso(),
        "last_verdict": None,
    }
    manifest["branches"][branch_id] = branch_rec
    _save_manifest(edir, manifest)
    _append_ledger(edir, "fork", {"branch_id": branch_id, "parent_id": parent_id, "hypothesis": hypothesis})
    return {"ok": True, "exp_id": exp_id, "branch": branch_rec}


def simulation_batch(
    exp_id: str,
    branches: list[dict[str, Any]],
    *,
    t_fork_s: float | None = None,
    t_stop_s: float | None = None,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 3: Execute a batch of deterministic simulations inside budget & integrity guards."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_model_integrity(manifest) or _check_spec_integrity(manifest) or _check_budget(manifest, len(branches))
    if err:
        manifest["status"] = err.get("status", manifest["status"])
        _save_manifest(edir, manifest)
        return err
    for b in branches:
        berr = _check_model_integrity(manifest, b.get("intervention"))
        if berr:
            _append_ledger(edir, "guardrail_reject", {"branch_id": b.get("id"), **berr})
            return berr

    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool()
    try:
        mid = active_pool.load_model(manifest["netlist_path"])["model_id"]
        if t_fork_s is not None and float(t_fork_s) > 0.0:
            snap = active_pool.capture_prefix(mid, float(t_fork_s))
            res = active_pool.fork_batch(snap["snap_id"], branches, t_stop_s=t_stop_s, steady_start_s=t_fork_s, steady_stop_s=t_stop_s)
            results = res["branches"]
        else:
            results = active_pool.run_cold_batch(mid, branches, t_stop_s=t_stop_s)
    finally:
        if own_pool:
            active_pool.close()

    manifest["usage"]["evals"] = int(manifest["usage"].get("evals", 0)) + len(branches)
    _save_manifest(edir, manifest)
    _append_ledger(edir, "simulation_batch", {"count": len(branches), "total_evals": manifest["usage"]["evals"]})
    return {"ok": True, "exp_id": exp_id, "count": len(results), "results": results, "total_evals": manifest["usage"]["evals"]}


def simulation_checkpoint(
    exp_id: str,
    ckpt_id: str,
    t_s: float,
    *,
    intervention: dict[str, Any] | None = None,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 4: Capture an atomic SYTT1 checkpoint inside the experiment workspace."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_model_integrity(manifest, intervention) or _check_budget(manifest, 1)
    if err:
        return err
    bundle_path = edir / "checkpoints" / f"{ckpt_id}.sytt1"
    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=1)
    try:
        mid = active_pool.load_model(manifest["netlist_path"])["model_id"]
        meta = active_pool.capture_prefix(mid, float(t_s), intervention=intervention, save_tt=bundle_path, use_cache=False)
    finally:
        if own_pool:
            active_pool.close()
    manifest["checkpoints"][ckpt_id] = {"time_s": float(meta["t_fork_s"]), "bundle_path": str(bundle_path), "created_at": _now_iso()}
    manifest["usage"]["evals"] = int(manifest["usage"].get("evals", 0)) + 1
    _save_manifest(edir, manifest)
    _append_ledger(edir, "checkpoint", {"ckpt_id": ckpt_id, "time_s": meta["t_fork_s"]})
    return {"ok": True, "ckpt_id": ckpt_id, "bundle_path": str(bundle_path), "t_fork_s": meta["t_fork_s"]}


def simulation_restore(
    exp_id: str,
    ckpt_id: str,
    t_stop_s: float,
    *,
    intervention: dict[str, Any] | None = None,
    wfs_out: str | Path | None = None,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 5: Restore a saved SYTT1 checkpoint and resume forward with optional intervention."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_model_integrity(manifest, intervention) or _check_budget(manifest, 1)
    if err:
        return err
    ckpt = manifest.get("checkpoints", {}).get(ckpt_id)
    if not ckpt or not Path(ckpt["bundle_path"]).is_file():
        raise FileNotFoundError(f"Checkpoint '{ckpt_id}' not found in experiment {exp_id}")
    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=1)
    try:
        mid = active_pool.load_model(manifest["netlist_path"])["model_id"]
        meta = active_pool.load_tt_snap(mid, ckpt["bundle_path"])
        branch = {"id": f"restore_{ckpt_id}", "intervention": intervention or {}}
        if wfs_out is not None:
            branch["wfs_out"] = str(Path(wfs_out).resolve())
        batch = active_pool.fork_batch(meta["snap_id"], [branch], t_stop_s=float(t_stop_s))
    finally:
        if own_pool:
            active_pool.close()
    manifest["usage"]["evals"] = int(manifest["usage"].get("evals", 0)) + 1
    _save_manifest(edir, manifest)
    return {"ok": bool(batch["ok"]), "exp_id": exp_id, "ckpt_id": ckpt_id, "result": batch["branches"][0]}


def waveform_measure(
    run_or_wfs: dict[str, Any] | str | Path,
    signal_id: str,
    *,
    t_start_s: float | None = None,
    t_stop_s: float | None = None,
) -> dict[str, Any]:
    """API 6: Extract deterministic engineering metrics from a run summary or WFS archive."""
    if isinstance(run_or_wfs, dict):
        pm = probe_map(run_or_wfs)
        st = pm.get(signal_id)
        if not st:
            return {"ok": False, "error": f"Signal '{signal_id}' not found"}
        return {"ok": True, "source": "run_summary", "signal": signal_id, "metrics": st}
    wpath = Path(run_or_wfs).resolve()
    if not wpath.is_file():
        return {"ok": False, "error": f"WFS file not found: {wpath}"}
    scope_dir = ROOT / "scope"
    if str(scope_dir) not in sys.path:
        sys.path.insert(0, str(scope_dir))
    import numpy as np
    from waveform_scope.archive import archive_case, load_capture

    cap = load_capture(archive_case(wpath))
    if signal_id not in cap.signals:
        return {"ok": False, "error": f"Signal '{signal_id}' not found in {wpath}"}
    sig = cap.signals[signal_id]
    t = np.asarray(sig.time, dtype=float)
    y = np.asarray(sig.value, dtype=float)
    mask = np.ones(len(t), dtype=bool)
    if t_start_s is not None:
        mask &= (t >= float(t_start_s))
    if t_stop_s is not None:
        mask &= (t <= float(t_stop_s))
    ys = y[mask]
    if len(ys) == 0:
        return {"ok": False, "error": "No samples in requested window"}
    return {
        "ok": True,
        "source": str(wpath),
        "signal": signal_id,
        "metrics": {
            "samples": int(len(ys)),
            "min": float(np.min(ys)),
            "max": float(np.max(ys)),
            "mean": float(np.mean(ys)),
            "p2p": float(np.max(ys) - np.min(ys)),
            "rms": float(np.sqrt(np.mean(ys ** 2))),
        },
    }


def verification_evaluate(
    exp_id: str,
    branch_id: str,
    *,
    include_holdout: bool = True,
    acceptance_spec_override: dict[str, Any] | None = None,
    t_stop_s: float | None = None,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 7: Deterministic acceptance verification with frozen spec, holdout & counterexample check."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_spec_integrity(manifest, acceptance_spec_override) or _check_model_integrity(manifest)
    if err:
        _append_ledger(edir, "guardrail_reject", {"branch_id": branch_id, **err})
        return err
    branch = manifest["branches"].get(branch_id)
    if not branch:
        raise KeyError(f"Branch '{branch_id}' not found in experiment {exp_id}")
    err_iv = _check_model_integrity(manifest, branch.get("intervention"))
    if err_iv:
        return err_iv

    opt_sc = manifest.get("opt_scenarios") or []
    hold_sc = (manifest.get("holdout_scenarios") or []) if include_holdout else []
    n_needed = len(opt_sc) + len(hold_sc)
    berr = _check_budget(manifest, n_needed)
    if berr:
        manifest["status"] = berr.get("status", manifest["status"])
        _save_manifest(edir, manifest)
        return berr

    def _merge_iv(sc_iv: dict[str, Any] | None, br_iv: dict[str, Any] | None) -> dict[str, Any]:
        out = dict(sc_iv or {})
        for k, v in (br_iv or {}).items():
            if k == "elem_overrides" and "elem_overrides" in out:
                out["elem_overrides"] = list(out["elem_overrides"]) + list(v)
            else:
                out[k] = v
        return out

    all_jobs = [
        {"id": f"opt_{s.get('id', i)}", "t_stop_s": s.get("t_stop_s", t_stop_s), "intervention": _merge_iv(s.get("intervention"), branch.get("intervention"))}
        for i, s in enumerate(opt_sc)
    ] + [
        {"id": f"hold_{s.get('id', i)}", "t_stop_s": s.get("t_stop_s", t_stop_s), "intervention": _merge_iv(s.get("intervention"), branch.get("intervention"))}
        for i, s in enumerate(hold_sc)
    ]

    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool()
    try:
        mid = active_pool.load_model(manifest["netlist_path"])["model_id"]
        results = active_pool.run_cold_batch(mid, all_jobs, t_stop_s=t_stop_s)
    finally:
        if own_pool:
            active_pool.close()

    opt_res = results[: len(opt_sc)]
    hold_res = results[len(opt_sc) :]
    spec = manifest["acceptance_spec"]
    opt_checks = []
    opt_pass = True
    total_penalty = 0.0
    for sc, rr in zip(opt_sc, opt_res):
        ok_s, chks, pen = _eval_assertions(rr, spec)
        opt_pass = opt_pass and ok_s
        total_penalty += pen
        opt_checks.append({"scenario": sc.get("id"), "pass": ok_s, "checks": chks, "run": rr})

    hold_checks = []
    hold_pass = True if include_holdout else None
    for sc, rr in zip(hold_sc, hold_res):
        ok_s, chks, pen = _eval_assertions(rr, spec)
        hold_pass = bool(hold_pass) and ok_s
        total_penalty += pen
        hold_checks.append({"scenario": sc.get("id"), "pass": ok_s, "checks": chks, "run": rr})

    adv_info = manifest.get("adversarial_checked", {}).get(branch_id)
    counterexample_searched = bool(adv_info is not None)
    counterexample_found = bool(adv_info.get("counterexample_found")) if adv_info else False

    all_passed = opt_pass and (hold_pass is True if include_holdout else True) and not counterexample_found
    if all_passed and counterexample_searched and include_holdout:
        grade = "VERIFIED"
        grade_reason = "Passed frozen acceptance spec on opt & holdout sets with adversarial search finding no counterexample."
    elif all_passed:
        grade = "INFERRED"
        grade_reason = "counterexample_search_pending" if not counterexample_searched else "holdout_not_evaluated"
    else:
        grade = "INFERRED" if opt_pass else "UNKNOWN"
        grade_reason = "failed_holdout_or_counterexample" if opt_pass else "failed_opt_assertions"

    # Update stall / best_score tracking
    manifest["usage"]["evals"] = int(manifest["usage"].get("evals", 0)) + n_needed
    prev_best = manifest["usage"].get("best_score")
    if prev_best is None or total_penalty < float(prev_best) - 1e-6:
        manifest["usage"]["best_score"] = total_penalty
        manifest["usage"]["stall_rounds"] = 0
    else:
        manifest["usage"]["stall_rounds"] = int(manifest["usage"].get("stall_rounds", 0)) + 1

    verdict = {
        "ok": True,
        "exp_id": exp_id,
        "branch_id": branch_id,
        "passed": all_passed,
        "opt_passed": opt_pass,
        "holdout_passed": hold_pass,
        "counterexample_searched": counterexample_searched,
        "counterexample_found": counterexample_found,
        "evidence_grade": grade,
        "grade_reason": grade_reason,
        "penalty_score": round(total_penalty, 6),
        "opt_checks": opt_checks,
        "holdout_checks": hold_checks,
        "evaluated_at": _now_iso(),
    }
    branch["last_verdict"] = {
        k: verdict[k] for k in ("passed", "opt_passed", "holdout_passed", "evidence_grade", "grade_reason", "penalty_score", "evaluated_at")
    }
    (edir / "verdicts" / f"{branch_id}.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
    _save_manifest(edir, manifest)
    _append_ledger(edir, "evaluate", {"branch_id": branch_id, "passed": all_passed, "grade": grade, "penalty": total_penalty})
    return verdict


def experiment_compare(exp_id: str, branch_ids: list[str] | None = None, *, runs_dir: Path | str = DEFAULT_RUNS_DIR) -> dict[str, Any]:
    """API 8: Compare verdicts & measured metrics across branches."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    ids = branch_ids or sorted(manifest.get("branches", {}).keys())
    rows: list[dict[str, Any]] = []
    for bid in ids:
        brec = manifest["branches"].get(bid)
        if not brec:
            continue
        vp = edir / "verdicts" / f"{bid}.json"
        metrics: dict[str, Any] = {}
        if vp.is_file():
            vdoc = json.loads(vp.read_text(encoding="utf-8"))
            if vdoc.get("opt_checks"):
                rr = vdoc["opt_checks"][0].get("run") or {}
                pm = probe_map(rr)
                metrics = {
                    "vout_p2p": pm.get("vout_v", {}).get("p2p"),
                    "ir_max": (pm.get("ir_a") or pm.get("il_a") or {}).get("max"),
                    "recovery_time_s": rr.get("recovery_time_s"),
                }
        rows.append({
            "branch_id": bid,
            "hypothesis": brec.get("hypothesis", ""),
            "last_verdict": brec.get("last_verdict"),
            "metrics": metrics,
        })
    rows.sort(key=lambda r: (r["last_verdict"]["penalty_score"] if r["last_verdict"] else 1e9))
    return {"ok": True, "exp_id": exp_id, "loop_type": manifest["loop_type"], "rows": rows}


# ---- P1 APIs (9..12) ----

def experiment_search_worst(
    exp_id: str,
    branch_id: str,
    param_bounds: dict[str, list[float]],
    failure_spec: dict[str, Any],
    *,
    n_initial: int = 12,
    n_refine: int = 8,
    t_fork_s: float | None = None,
    t_stop_s: float | None = None,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 9: Counterexample-first adversarial search on a candidate branch."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_model_integrity(manifest) or _check_budget(manifest, n_initial + n_refine)
    if err:
        return err
    brec = manifest["branches"].get(branch_id)
    if not brec:
        raise KeyError(f"Branch '{branch_id}' not found")
    rep = hunt_worst_case(
        manifest["netlist_path"],
        param_bounds,
        failure_spec,
        t_fork_s=t_fork_s,
        t_stop_s=t_stop_s,
        n_initial=n_initial,
        n_refine=n_refine,
        out_dir=edir / "branches" / branch_id,
        pool=pool,
    )
    manifest["adversarial_checked"][branch_id] = {
        "counterexample_found": rep["counterexample_found"],
        "eval_count": rep["eval_count"],
        "worst_margin": rep["worst_candidate"]["cold_margin"],
        "checked_at": _now_iso(),
    }
    manifest["usage"]["evals"] = int(manifest["usage"].get("evals", 0)) + int(rep["eval_count"])
    _save_manifest(edir, manifest)
    _append_ledger(edir, "search_worst", {"branch_id": branch_id, "counterexample_found": rep["counterexample_found"]})
    return {"ok": True, "exp_id": exp_id, "branch_id": branch_id, "report": rep}


def experiment_optimize(
    exp_id: str,
    design_vars: dict[str, list[float]],
    objectives: list[dict[str, Any]],
    constraints: list[dict[str, Any]] | None = None,
    *,
    pop_size: int = 8,
    generations: int = 2,
    t_fork_s: float | None = None,
    t_stop_s: float | None = None,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 10: Guarded NSGA-II multi-objective parameter optimization."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_model_integrity(manifest) or _check_spec_integrity(manifest) or _check_budget(manifest, pop_size * generations)
    if err:
        return err
    locked = manifest["locked_hardware"] if manifest["loop_type"] != "design" else []
    rep = run_inverse_design(
        manifest["netlist_path"],
        design_vars,
        objectives,
        constraints,
        locked_hardware=locked,
        pop_size=pop_size,
        generations=generations,
        t_fork_s=t_fork_s,
        t_stop_s=t_stop_s,
        pool=pool,
    )
    if not rep.get("ok"):
        return rep
    manifest["usage"]["evals"] = int(manifest["usage"].get("evals", 0)) + int(rep.get("eval_count", 0))
    _save_manifest(edir, manifest)
    _append_ledger(edir, "optimize", {"eval_count": rep.get("eval_count"), "pareto_size": len(rep.get("pareto_front", []))})
    return {"ok": True, "exp_id": exp_id, "report": rep}


def experiment_explain(
    exp_id: str,
    t_start_s: float,
    t_stop_s: float,
    target_signal: str,
    *,
    target_metric: str = "p2p",
    pre_cycles: int = 10,
    f_sw_hz: float = 100e3,
    pool: SimDaemonPool | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 11: Structured counterfactual causal evidence narrowing."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    err = _check_model_integrity(manifest)
    if err:
        return err
    rep = run_counterfactual_ablation(
        manifest["netlist_path"],
        t_start_s,
        t_stop_s,
        target_signal,
        target_metric,
        pre_cycles=pre_cycles,
        f_sw_hz=f_sw_hz,
        out_dir=edir / "explain",
        pool=pool,
    )
    _append_ledger(edir, "explain", {"signal": target_signal, "metric": target_metric, "top_factor": rep["rankings"][0]["id"] if rep["rankings"] else None})
    return {"ok": True, "exp_id": exp_id, "report": rep}


def experiment_archive(
    exp_id: str,
    *,
    domain: str = "general",
    root_cause: str = "UNKNOWN",
    fix_summary: str = "",
    tags: list[str] | None = None,
    kb_dir: Path | str = DEFAULT_KB_DIR,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    """API 12: Archive experiment evidence & verdict into S10 Knowledge Base."""
    edir, manifest = _load_manifest(exp_id, runs_dir)
    cmp_rep = experiment_compare(exp_id, runs_dir=runs_dir)
    best_row = cmp_rep["rows"][0] if cmp_rep["rows"] else None
    grade = (best_row["last_verdict"]["evidence_grade"] if best_row and best_row.get("last_verdict") else "UNKNOWN")
    case_doc = {
        "case_id": exp_id,
        "domain": domain,
        "title": manifest["title"],
        "topology": Path(manifest["netlist_path"]).parent.name,
        "tags": list(tags or [manifest["loop_type"], domain]),
        "problem": manifest.get("goal") or manifest["title"],
        "project_ref": manifest["netlist_path"],
        "root_cause": root_cause,
        "fix_summary": fix_summary,
        "evidence_grade": grade,
        "replay": {
            "netlist": manifest["netlist_path"],
        },
        "failure_signature": best_row.get("metrics", {}) if best_row else {},
    }
    saved = add_case(case_doc, kb_dir=kb_dir)
    manifest["status"] = "ARCHIVED"
    _save_manifest(edir, manifest)
    _append_ledger(edir, "archive", {"case_path": saved["path"], "evidence_grade": grade})
    return {"ok": True, "exp_id": exp_id, "archived_case_path": saved["path"], "evidence_grade": grade}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS Agent Loop Experiment Engine (12 APIs)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_c = sub.add_parser("create")
    p_c.add_argument("--title", required=True)
    p_c.add_argument("--loop", required=True, choices=VALID_LOOP_TYPES)
    p_c.add_argument("--netlist", required=True)
    p_c.add_argument("--goal", default="")
    p_f = sub.add_parser("fork")
    p_f.add_argument("exp_id")
    p_f.add_argument("branch_id")
    p_f.add_argument("--intervention", default="{}")
    p_f.add_argument("--hypothesis", default="")
    p_e = sub.add_parser("evaluate")
    p_e.add_argument("exp_id")
    p_e.add_argument("branch_id")
    p_cmp = sub.add_parser("compare")
    p_cmp.add_argument("exp_id")
    p_ar = sub.add_parser("archive")
    p_ar.add_argument("exp_id")
    p_ar.add_argument("--domain", default="general")
    p_ar.add_argument("--root-cause", default="UNKNOWN")
    p_ar.add_argument("--fix-summary", default="")
    args = parser.parse_args(argv)
    if args.cmd == "create":
        print(json.dumps(experiment_create(args.title, args.loop, args.netlist, goal=args.goal), indent=2))
    elif args.cmd == "fork":
        print(json.dumps(experiment_fork(args.exp_id, args.branch_id, intervention=json.loads(args.intervention), hypothesis=args.hypothesis), indent=2))
    elif args.cmd == "evaluate":
        print(json.dumps(verification_evaluate(args.exp_id, args.branch_id), indent=2))
    elif args.cmd == "compare":
        print(json.dumps(experiment_compare(args.exp_id), indent=2))
    elif args.cmd == "archive":
        print(json.dumps(experiment_archive(args.exp_id, domain=args.domain, root_cause=args.root_cause, fix_summary=args.fix_summary), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
