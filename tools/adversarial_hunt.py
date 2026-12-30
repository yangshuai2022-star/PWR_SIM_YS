#!/usr/bin/env python3
"""S4: Adversarial Failure Hunter.

Three-stage worst-case search over bounded parameter & disturbance spaces:
  Stage 1: Sobol / Latin Hypercube wide exploration (`scipy.stats.qmc`).
  Stage 2: Continuous violation-margin guided Differential Evolution / boundary
           refinement around the worst candidates.
  Stage 3: Independent `t=0` cold re-verification (`run_cold`), binary delta-debug
           shrink to minimal offending deviation from nominal, and permanent
           regression JSON emission.

Never claims global safety (`global_safety_claimed=False`).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random
import sys
from typing import Any

import numpy as np
from scipy.stats import qmc

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.sim_daemon import SimDaemonPool, probe_map

SCHEMA = "sim_ys.adversarial_hunt.v1"
REGRESSION_SCHEMA = "sim_ys.adversarial_regression.v1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _params_to_intervention(params: dict[str, float], netlist_doc: dict[str, Any]) -> dict[str, Any]:
    """Map human-readable bounded param keys to runner intervention JSON."""
    iv: dict[str, Any] = {}
    eos: list[dict[str, Any]] = []
    elems = {e.get("name"): e for e in netlist_doc.get("elements", []) if isinstance(e, dict) and e.get("name")}
    mutate_mode = "keep_flux_charge"

    for key, val in params.items():
        v = float(val)
        if key in ("exec_delay_s", "driver_delay_s", "adc_offset_v", "adc_gain_scale",
                   "adc_noise_rms_v", "adc_filter_tau_s", "kp", "ki", "kp_scale", "ki_scale",
                   "ref_v", "dac_slew_limit"):
            iv[key] = v
        elif key == "deadband_counts":
            cnt = max(0, int(round(v)))
            iv["deadband"] = {"mod_ch": 0, "red_counts": cnt, "fed_counts": cnt}
        elif "." in key:
            ename, pname = key.split(".", 1)
            if ename in elems:
                if pname.endswith("_scale"):
                    base_p = pname[:-6]
                    base_val = elems[ename].get(base_p)
                    if isinstance(base_val, (int, float)):
                        eos.append({"elem": ename, "param": base_p, "value": float(base_val) * v, "mode": mutate_mode})
                else:
                    eos.append({"elem": ename, "param": pname, "value": v, "mode": mutate_mode})
        elif key.endswith("_scale"):
            # Fallback for common aliases like rload_scale, vin_scale, lr_scale, cr_scale, lm_scale
            alias = {
                "vin_scale": ("Vin", "v"),
                "rload_scale": ("Rload", "r"),
                "rload_step_scale": ("Rload", "r_step"),
                "lf_scale": ("Lf", "l"),
                "lr_scale": ("Lr", "l"),
                "cr_scale": ("Cr", "c"),
                "cout_scale": ("Cout", "c"),
                "lm_scale": ("T1", "l_mag"),
            }.get(key.lower())
            if alias and alias[0] in elems:
                base_val = elems[alias[0]].get(alias[1])
                if isinstance(base_val, (int, float)):
                    eos.append({"elem": alias[0], "param": alias[1], "value": float(base_val) * v, "mode": mutate_mode})
    if eos:
        iv["mutate_mode"] = mutate_mode
        iv["elem_overrides"] = eos
    return iv


def _violation_margin(run_res: dict[str, Any], failure_spec: dict[str, Any]) -> tuple[float, float | None, bool, str]:
    """Return (margin, observed_value, failed, reason). margin > 0 means violation."""
    if not run_res.get("ok") or not run_res.get("finite", True):
        return 1e6, None, True, str(run_res.get("error") or "solver_or_nonfinite")
    if int(run_res.get("shoot_through", 0)) > 0 and failure_spec.get("forbid_shoot_through", True):
        return 1e5 + float(run_res["shoot_through"]), float(run_res["shoot_through"]), True, "shoot_through"
    if int(run_res.get("isr_overruns", 0)) > 0 and failure_spec.get("forbid_isr_overrun", True):
        return 1e4 + float(run_res["isr_overruns"]), float(run_res["isr_overruns"]), True, "isr_overrun"

    sig = str(failure_spec.get("signal", "vout_v"))
    metric = str(failure_spec.get("metric", "max"))
    if metric == "recovery_time_s":
        obs = run_res.get(metric)
    else:
        pm = probe_map(run_res)
        st = pm.get(sig)
        obs = st.get(metric) if st else None
    if not isinstance(obs, (int, float)) or not math.isfinite(float(obs)):
        return 1e3, None, True, f"missing_metric_{sig}.{metric}"
    obs_f = float(obs)

    if "max_limit" in failure_spec:
        lim = float(failure_spec["max_limit"])
        margin = obs_f - lim
        return margin, obs_f, margin > 0.0, f"{sig}.{metric}={obs_f:.6g} > {lim:.6g}"
    if "min_limit" in failure_spec:
        lim = float(failure_spec["min_limit"])
        margin = lim - obs_f
        return margin, obs_f, margin > 0.0, f"{sig}.{metric}={obs_f:.6g} < {lim:.6g}"
    # Maximize mode (find worst-case peak / ripple without fixed threshold)
    direction = str(failure_spec.get("direction", "max"))
    score = obs_f if direction == "max" else -obs_f
    return score, obs_f, False, f"{sig}.{metric}={obs_f:.6g}"


def _sample_bounds(keys: list[str], bounds: list[tuple[float, float]], n: int, seed: int) -> list[dict[str, float]]:
    if n <= 0 or not keys:
        return []
    dim = len(keys)
    sampler = qmc.LatinHypercube(d=dim, seed=seed)
    unit = sampler.random(n=n)
    lo = np.array([b[0] for b in bounds], dtype=float)
    hi = np.array([b[1] for b in bounds], dtype=float)
    pts = qmc.scale(unit, lo, hi)
    return [{keys[j]: float(pts[i, j]) for j in range(dim)} for i in range(n)]


def hunt_worst_case(
    netlist_path: str | Path,
    param_bounds: dict[str, list[float] | tuple[float, float]],
    failure_spec: dict[str, Any],
    *,
    t_fork_s: float | None = None,
    t_stop_s: float | None = None,
    n_initial: int = 24,
    n_refine: int = 16,
    seed: int = 42,
    out_dir: str | Path | None = None,
    pool: SimDaemonPool | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    nl_doc = json.loads(nl.read_text(encoding="utf-8"))
    if not param_bounds:
        raise ValueError("param_bounds must be non-empty")

    keys = sorted(param_bounds.keys())
    bounds = [(float(param_bounds[k][0]), float(param_bounds[k][1])) for k in keys]
    for k, (lo, hi) in zip(keys, bounds):
        if hi < lo:
            raise ValueError(f"Invalid bound for {k}: [{lo}, {hi}]")
    nominal = {k: 0.5 * (lo + hi) for k, (lo, hi) in zip(keys, bounds)}

    dest = Path(out_dir).resolve() if out_dir is not None else None
    if dest is not None:
        dest.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed)
    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=workers)
    eval_count = 0
    history: list[dict[str, Any]] = []
    try:
        mid = active_pool.load_model(nl)["model_id"]
        use_fork = t_fork_s is not None and float(t_fork_s) > 0.0
        snap_id = None
        if use_fork:
            snap_id = active_pool.capture_prefix(mid, float(t_fork_s))["snap_id"]

        def _eval_batch(param_list: list[dict[str, float]], tag: str) -> list[dict[str, Any]]:
            nonlocal eval_count
            if not param_list:
                return []
            if use_fork and snap_id is not None:
                branches = [
                    {"id": f"{tag}_{i}", "intervention": _params_to_intervention(p, nl_doc)}
                    for i, p in enumerate(param_list)
                ]
                batch = active_pool.fork_batch(
                    snap_id, branches, t_stop_s=t_stop_s,
                    steady_start_s=t_fork_s, steady_stop_s=t_stop_s,
                )
                results = batch["branches"]
            else:
                jobs = [
                    {"id": f"{tag}_{i}", "intervention": _params_to_intervention(p, nl_doc)}
                    for i, p in enumerate(param_list)
                ]
                results = active_pool.run_cold_batch(mid, jobs, t_stop_s=t_stop_s)
            eval_count += len(param_list)
            out: list[dict[str, Any]] = []
            for p, res in zip(param_list, results):
                margin, obs, failed, reason = _violation_margin(res, failure_spec)
                rec = {
                    "id": res.get("id"),
                    "params": {k: round(float(v), 9) for k, v in p.items()},
                    "intervention": _params_to_intervention(p, nl_doc),
                    "margin": round(margin, 9),
                    "observed": round(obs, 9) if obs is not None else None,
                    "failed": failed,
                    "reason": reason,
                    "ok": bool(res.get("ok")),
                }
                out.append(rec)
                history.append(rec)
            return out

        # Stage 1: Space-filling LHS exploration (+ corners on small dim)
        init_pts = _sample_bounds(keys, bounds, n_initial, seed)
        if len(keys) <= 3:
            init_pts.append({k: lo for k, (lo, _) in zip(keys, bounds)})
            init_pts.append({k: hi for k, (_, hi) in zip(keys, bounds)})
        stage1 = _eval_batch(init_pts, "s1")
        stage1.sort(key=lambda r: r["margin"], reverse=True)

        # Stage 2: Differential Evolution / cliff refinement around elites
        elites = stage1[: max(3, min(6, len(stage1)))]
        refine_pts: list[dict[str, float]] = []
        for idx in range(n_refine):
            if len(elites) >= 3:
                a, b, c = rng.sample(elites, 3)
                F = 0.65
                cand: dict[str, float] = {}
                for k, (lo, hi) in zip(keys, bounds):
                    trial = a["params"][k] + F * (b["params"][k] - c["params"][k])
                    cand[k] = min(hi, max(lo, trial))
            else:
                base = elites[idx % len(elites)]["params"]
                cand = {
                    k: min(hi, max(lo, base[k] + rng.uniform(-0.15, 0.15) * (hi - lo)))
                    for k, (lo, hi) in zip(keys, bounds)
                }
            refine_pts.append(cand)
        _eval_batch(refine_pts, "s2")

        history.sort(key=lambda r: r["margin"], reverse=True)
        worst = history[0]

        # Stage 3: Independent t=0 cold re-verification + delta-debug shrink if failed
        cold_res = active_pool.run_cold(mid, t_stop_s=t_stop_s, intervention=worst["intervention"])
        eval_count += 1
        c_margin, c_obs, c_failed, c_reason = _violation_margin(cold_res, failure_spec)
        worst_verified = {
            **worst,
            "cold_verified": True,
            "cold_ok": bool(cold_res.get("ok")),
            "cold_margin": round(c_margin, 9),
            "cold_observed": round(c_obs, 9) if c_obs is not None else None,
            "cold_failed": c_failed,
            "cold_reason": c_reason,
        }

        shrunk_params = dict(worst["params"])
        if c_failed:
            # Binary shrink toward nominal while preserving failure
            lo_a, hi_a = 0.0, 1.0
            for _ in range(5):
                mid_a = 0.5 * (lo_a + hi_a)
                trial = {k: nominal[k] + mid_a * (worst["params"][k] - nominal[k]) for k in keys}
                t_res = active_pool.run_cold(mid, t_stop_s=t_stop_s, intervention=_params_to_intervention(trial, nl_doc))
                eval_count += 1
                _, _, t_fail, _ = _violation_margin(t_res, failure_spec)
                if t_fail:
                    shrunk_params = {k: round(v, 9) for k, v in trial.items()}
                    hi_a = mid_a
                else:
                    lo_a = mid_a

        reg_path: str | None = None
        if c_failed and dest is not None:
            reg_doc = {
                "schema": REGRESSION_SCHEMA,
                "created_at": _now_iso(),
                "netlist": str(nl),
                "failure_spec": failure_spec,
                "minimal_params": shrunk_params,
                "minimal_intervention": _params_to_intervention(shrunk_params, nl_doc),
                "worst_candidate": worst_verified,
                "evidence_grade": "INFERRED",
                "replay_cmd": "tools/adversarial_hunt.py",
            }
            rf = dest / "adversarial_regression.json"
            rf.write_text(json.dumps(reg_doc, indent=2) + "\n", encoding="utf-8")
            reg_path = str(rf)

        report = {
            "schema": SCHEMA,
            "created_at": _now_iso(),
            "netlist": str(nl),
            "explored_bounds": {k: [lo, hi] for k, (lo, hi) in zip(keys, bounds)},
            "failure_spec": failure_spec,
            "eval_count": eval_count,
            "counterexample_found": bool(c_failed),
            "global_safety_claimed": False,
            "worst_candidate": worst_verified,
            "minimal_reproducer": shrunk_params if c_failed else None,
            "regression_case_path": reg_path,
            "top_candidates": history[:5],
            "unverified_region_note": (
                "No search proves global safety. Unsampled corners, unmodeled parasitics, "
                "nonlinear magnetics, and hardware tolerances outside explored_bounds remain unknown."
            ),
        }
        if dest is not None:
            (dest / "adversarial_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report
    finally:
        if own_pool:
            active_pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS adversarial worst-case failure hunter")
    parser.add_argument("netlist")
    parser.add_argument("--bounds-json", required=True)
    parser.add_argument("--failure-json", required=True)
    parser.add_argument("--t-fork", type=float, default=None)
    parser.add_argument("--t-stop", type=float, default=None)
    parser.add_argument("--n-initial", type=int, default=24)
    parser.add_argument("--n-refine", type=int, default=16)
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)
    bounds = json.loads(Path(args.bounds_json).read_text(encoding="utf-8")) if Path(args.bounds_json).is_file() else json.loads(args.bounds_json)
    fspec = json.loads(Path(args.failure_json).read_text(encoding="utf-8")) if Path(args.failure_json).is_file() else json.loads(args.failure_json)
    rep = hunt_worst_case(
        args.netlist, bounds, fspec, t_fork_s=args.t_fork, t_stop_s=args.t_stop,
        n_initial=args.n_initial, n_refine=args.n_refine, out_dir=args.out_dir,
    )
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
