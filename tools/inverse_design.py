#!/usr/bin/env python3
"""S8: Multi-Objective NSGA-II Inverse Design Optimizer.

Searches feasible control/design parameters subject to hard safety constraints
and locked-hardware protection, evaluates generations in parallel via
SimDaemonPool, independently re-verifies top-3 Pareto candidates from `t=0`, and
reports BOTH improved and degraded metrics versus baseline.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import random
import sys
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.adversarial_hunt import _params_to_intervention
from tools.sim_daemon import SimDaemonPool, probe_map

SCHEMA = "sim_ys.inverse_design.v1"


def _eval_expr(res: dict[str, Any], spec: dict[str, Any]) -> float:
    metric = str(spec.get("metric", "p2p"))
    if metric in ("recovery_time_s", "shoot_through", "isr_overruns"):
        val = res.get(metric)
    else:
        sig = str(spec.get("signal", "vout_v"))
        st = probe_map(res).get(sig)
        val = st.get(metric) if st else None
    if not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        return 1e9
    return float(val)


def _dominates(a: list[float], ca: float, b: list[float], cb: float) -> bool:
    if ca == 0.0 and cb > 0.0:
        return True
    if ca > 0.0 and cb == 0.0:
        return False
    if ca > 0.0 and cb > 0.0:
        return ca < cb
    better_or_eq = all(x <= y for x, y in zip(a, b))
    strictly_better = any(x < y for x, y in zip(a, b))
    return better_or_eq and strictly_better


def _fast_nondominated_sort(objs: list[list[float]], cvs: list[float]) -> list[list[int]]:
    n = len(objs)
    dom_sets: list[list[int]] = [[] for _ in range(n)]
    dom_counts = [0] * n
    fronts: list[list[int]] = [[]]
    for p in range(n):
        for q in range(n):
            if p == q:
                continue
            if _dominates(objs[p], cvs[p], objs[q], cvs[q]):
                dom_sets[p].append(q)
            elif _dominates(objs[q], cvs[q], objs[p], cvs[p]):
                dom_counts[p] += 1
        if dom_counts[p] == 0:
            fronts[0].append(p)
    i = 0
    while i < len(fronts) and fronts[i]:
        nxt: list[int] = []
        for p in fronts[i]:
            for q in dom_sets[p]:
                dom_counts[q] -= 1
                if dom_counts[q] == 0:
                    nxt.append(q)
        i += 1
        if nxt:
            fronts.append(nxt)
    return [f for f in fronts if f]


def _crowding_distance(front: list[int], objs: list[list[float]]) -> dict[int, float]:
    dist = {idx: 0.0 for idx in front}
    if len(front) <= 2:
        for idx in front:
            dist[idx] = float("inf")
        return dist
    m = len(objs[0])
    for k in range(m):
        ordered = sorted(front, key=lambda idx: objs[idx][k])
        dist[ordered[0]] = float("inf")
        dist[ordered[-1]] = float("inf")
        span = objs[ordered[-1]][k] - objs[ordered[0]][k]
        if span <= 1e-12:
            continue
        for pos in range(1, len(ordered) - 1):
            dist[ordered[pos]] += (objs[ordered[pos + 1]][k] - objs[ordered[pos - 1]][k]) / span
    return dist


def run_inverse_design(
    netlist_path: str | Path,
    design_vars: dict[str, list[float] | tuple[float, float]],
    objectives: list[dict[str, Any]],
    constraints: list[dict[str, Any]] | None = None,
    *,
    locked_hardware: list[str] | None = None,
    pop_size: int = 12,
    generations: int = 3,
    t_fork_s: float | None = None,
    t_stop_s: float | None = None,
    seed: int = 7,
    pool: SimDaemonPool | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    nl_doc = json.loads(nl.read_text(encoding="utf-8"))
    locked = set(locked_hardware or [])
    for k in design_vars:
        elem_prefix = k.split(".", 1)[0]
        if k in locked or elem_prefix in locked:
            return {
                "schema": SCHEMA,
                "ok": False,
                "error_code": "LOCKED_HARDWARE_VIOLATION",
                "error": f"Design variable '{k}' overlaps locked_hardware {sorted(locked)}",
            }
    if not design_vars or not objectives:
        raise ValueError("design_vars and objectives must be non-empty")

    keys = sorted(design_vars.keys())
    bounds = [(float(design_vars[k][0]), float(design_vars[k][1])) for k in keys]
    rng = random.Random(seed)
    active_cons = list(constraints or [])

    def _score(res: dict[str, Any]) -> tuple[list[float], float, dict[str, float]]:
        raw_metrics: dict[str, float] = {}
        ov: list[float] = []
        for obj in objectives:
            val = _eval_expr(res, obj)
            lbl = obj.get("name") or f"{obj.get('signal', '')}.{obj.get('metric', '')}".strip(".")
            raw_metrics[lbl] = round(val, 9)
            direction = str(obj.get("direction", "min")).lower()
            ov.append(val if direction == "min" else -val)
        cv = 0.0
        if not res.get("ok") or not res.get("finite", True):
            cv += 1e6
        cv += 1e4 * float(res.get("shoot_through", 0))
        cv += 1e3 * float(res.get("isr_overruns", 0))
        for c in active_cons:
            val = _eval_expr(res, c)
            if "max" in c and val > float(c["max"]):
                cv += val - float(c["max"])
            if "min" in c and val < float(c["min"]):
                cv += float(c["min"]) - val
        return ov, cv, raw_metrics

    def _rand_ind() -> list[float]:
        return [rng.uniform(lo, hi) for lo, hi in bounds]

    def _crossover_mut(p1: list[float], p2: list[float]) -> list[float]:
        child: list[float] = []
        for j, (lo, hi) in enumerate(bounds):
            u = rng.random()
            val = u * p1[j] + (1.0 - u) * p2[j]
            if rng.random() < 0.35:
                val += rng.gauss(0.0, 0.12 * (hi - lo))
            child.append(min(hi, max(lo, val)))
        return child

    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=workers)
    eval_count = 0
    try:
        mid = active_pool.load_model(nl)["model_id"]
        use_fork = t_fork_s is not None and float(t_fork_s) > 0.0
        snap_id = active_pool.capture_prefix(mid, float(t_fork_s))["snap_id"] if use_fork else None

        def _evaluate(pop: list[list[float]], tag: str) -> list[dict[str, Any]]:
            nonlocal eval_count
            if use_fork and snap_id is not None:
                branches = [
                    {"id": f"{tag}_{i}", "intervention": _params_to_intervention({keys[j]: ind[j] for j in range(len(keys))}, nl_doc)}
                    for i, ind in enumerate(pop)
                ]
                results = active_pool.fork_batch(snap_id, branches, t_stop_s=t_stop_s, steady_start_s=t_fork_s, steady_stop_s=t_stop_s)["branches"]
            else:
                jobs = [
                    {"id": f"{tag}_{i}", "intervention": _params_to_intervention({keys[j]: ind[j] for j in range(len(keys))}, nl_doc)}
                    for i, ind in enumerate(pop)
                ]
                results = active_pool.run_cold_batch(mid, jobs, t_stop_s=t_stop_s)
            eval_count += len(pop)
            records: list[dict[str, Any]] = []
            for ind, res in zip(pop, results):
                ov, cv, metrics = _score(res)
                records.append({
                    "x": ind,
                    "params": {keys[j]: round(float(ind[j]), 9) for j in range(len(keys))},
                    "objs": ov,
                    "cv": cv,
                    "feasible": cv == 0.0,
                    "metrics": metrics,
                    "ok": bool(res.get("ok")),
                })
            return records

        # Baseline evaluation
        base_res = (
            active_pool.fork_batch(snap_id, [{"id": "baseline", "intervention": {}}], t_stop_s=t_stop_s, steady_start_s=t_fork_s, steady_stop_s=t_stop_s)["branches"][0]
            if (use_fork and snap_id is not None)
            else active_pool.run_cold(mid, t_stop_s=t_stop_s)
        )
        eval_count += 1
        base_ov, base_cv, base_metrics = _score(base_res)

        pop_recs = _evaluate([_rand_ind() for _ in range(pop_size)], "g0")
        for g in range(1, max(1, generations)):
            fronts = _fast_nondominated_sort([r["objs"] for r in pop_recs], [r["cv"] for r in pop_recs])
            parents = [pop_recs[idx]["x"] for idx in fronts[0]] if fronts else [r["x"] for r in pop_recs]
            if len(parents) < 2:
                parents = [r["x"] for r in pop_recs[: max(2, len(pop_recs))]]
            offspring = [_crossover_mut(rng.choice(parents), rng.choice(parents)) for _ in range(pop_size)]
            off_recs = _evaluate(offspring, f"g{g}")
            combined = pop_recs + off_recs
            c_fronts = _fast_nondominated_sort([r["objs"] for r in combined], [r["cv"] for r in combined])
            next_pop: list[dict[str, Any]] = []
            for f in c_fronts:
                if len(next_pop) + len(f) <= pop_size:
                    next_pop.extend(combined[idx] for idx in f)
                else:
                    cd = _crowding_distance(f, [r["objs"] for r in combined])
                    f_sorted = sorted(f, key=lambda idx: cd[idx], reverse=True)
                    next_pop.extend(combined[idx] for idx in f_sorted[: pop_size - len(next_pop)])
                    break
            pop_recs = next_pop

        fronts = _fast_nondominated_sort([r["objs"] for r in pop_recs], [r["cv"] for r in pop_recs])
        pareto_raw = [pop_recs[idx] for idx in (fronts[0] if fronts else [])]

        # Independently re-verify top-3 Pareto candidates from t=0
        pareto_out: list[dict[str, Any]] = []
        for rank, cand in enumerate(pareto_raw[: max(1, min(6, len(pareto_raw)))]):
            cold_verified = False
            cold_metrics = cand["metrics"]
            cold_feasible = cand["feasible"]
            if rank < 3:
                iv = _params_to_intervention(cand["params"], nl_doc)
                cres = active_pool.run_cold(mid, t_stop_s=t_stop_s, intervention=iv)
                eval_count += 1
                _, c_cv, c_met = _score(cres)
                cold_verified = True
                cold_metrics = c_met
                cold_feasible = c_cv == 0.0
            improved: dict[str, float] = {}
            degraded: dict[str, float] = {}
            for obj in objectives:
                lbl = obj.get("name") or f"{obj.get('signal', '')}.{obj.get('metric', '')}".strip(".")
                bval = base_metrics.get(lbl, 0.0)
                cval = cold_metrics.get(lbl, bval)
                delta = cval - bval
                direction = str(obj.get("direction", "min")).lower()
                better = (delta < -1e-9) if direction == "min" else (delta > 1e-9)
                worse = (delta > 1e-9) if direction == "min" else (delta < -1e-9)
                if better:
                    improved[lbl] = round(delta, 9)
                elif worse:
                    degraded[lbl] = round(delta, 9)
            pareto_out.append({
                "params": cand["params"],
                "metrics": cold_metrics,
                "feasible": cold_feasible,
                "cold_verified": cold_verified,
                "improved_vs_baseline": improved,
                "degraded_vs_baseline": degraded,
            })

        return {
            "schema": SCHEMA,
            "ok": True,
            "netlist": str(nl),
            "eval_count": eval_count,
            "baseline": {"metrics": base_metrics, "feasible": base_cv == 0.0, "objs": base_ov},
            "locked_hardware": sorted(locked),
            "pareto_front": pareto_out,
            "evidence_grade": "INFERRED",
        }
    finally:
        if own_pool:
            active_pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS NSGA-II multi-objective inverse design")
    parser.add_argument("netlist")
    parser.add_argument("--vars-json", required=True)
    parser.add_argument("--objectives-json", required=True)
    parser.add_argument("--constraints-json", default="[]")
    parser.add_argument("--locked-hardware", default="")
    parser.add_argument("--pop-size", type=int, default=12)
    parser.add_argument("--generations", type=int, default=3)
    parser.add_argument("--t-fork", type=float, default=None)
    parser.add_argument("--t-stop", type=float, default=None)
    args = parser.parse_args(argv)
    dvars = json.loads(Path(args.vars_json).read_text(encoding="utf-8")) if Path(args.vars_json).is_file() else json.loads(args.vars_json)
    objs = json.loads(Path(args.objectives_json).read_text(encoding="utf-8")) if Path(args.objectives_json).is_file() else json.loads(args.objectives_json)
    cons = json.loads(Path(args.constraints_json).read_text(encoding="utf-8")) if Path(args.constraints_json).is_file() else json.loads(args.constraints_json)
    locked = [s.strip() for s in args.locked_hardware.split(",") if s.strip()]
    rep = run_inverse_design(
        args.netlist, dvars, objs, cons, locked_hardware=locked,
        pop_size=args.pop_size, generations=args.generations,
        t_fork_s=args.t_fork, t_stop_s=args.t_stop,
    )
    print(json.dumps(rep, indent=2))
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
