"""Model-agnostic System SIL exploration, boundary search, and counterexample shrinking."""

from __future__ import annotations

import concurrent.futures
import copy
import html
import json
import math
import tempfile
import uuid
from pathlib import Path
from typing import Any

import project as proj
import run_life as life
import project_analysis as pa
import project_scan as scan


def _norm_val(value: float) -> int | float:
    if isinstance(value, bool):
        raise ValueError("axis value cannot be bool")
    if isinstance(value, int) or abs(value - round(value)) < 1e-9:
        return int(round(value))
    return round(float(value), 9)


def _frange(lo: float, hi: float, step: float) -> list[int | float]:
    if step <= 0:
        raise ValueError("step must be positive")
    if hi < lo:
        raise ValueError("axis max must be >= min")
    vals: list[int | float] = []
    k = 0
    while True:
        v = lo + k * step
        if v > hi + 1e-9:
            break
        vals.append(_norm_val(min(hi, v)))
        k += 1
        if k > 512:
            raise ValueError("axis grid exceeds 512 points")
    if vals and vals[-1] < hi - 1e-9:
        vals.append(_norm_val(hi))
    return list(dict.fromkeys(vals))


def _find_input_indices(inputs: list[list[Any]], axis: dict[str, Any]) -> list[int]:
    if "input_index" in axis:
        idx = int(axis["input_index"])
        if not 0 <= idx < len(inputs):
            raise ValueError(f"input_index {idx} out of range")
        return [idx]
    key = axis.get("event_key")
    occ = int(axis.get("occurrence", 1))
    if not key or occ < 1:
        raise ValueError("axis requires input_index or event_key + occurrence >= 1")
    matches = [i for i, item in enumerate(inputs) if item[1] == key]
    if occ > len(matches):
        raise ValueError(f"event_key {key!r} occurrence {occ} not found in base_case inputs")
    return [matches[occ - 1]]


def mutate_case(base_case: dict[str, Any], axes: list[dict[str, Any]], values: tuple[Any, ...]) -> dict[str, Any]:
    """Return a deep-copied case mutated deterministically along one or more axes."""
    case = copy.deepcopy(base_case)
    inputs = case["inputs"]
    for axis, val in zip(axes, values):
        target = axis["target"]
        if target == "input_time_ns":
            for idx in _find_input_indices(inputs, axis):
                inputs[idx][0] = int(round(val))
        elif target == "input_value":
            for idx in _find_input_indices(inputs, axis):
                inputs[idx][2] = _norm_val(val)
        elif target == "pulse_width_ns":
            idxs = _find_input_indices(inputs, axis)
            i0 = idxs[0]
            key = inputs[i0][1]
            t_start = int(inputs[i0][0])
            partner = next(
                (j for j in range(i0 + 1, len(inputs)) if inputs[j][1] == key and inputs[j][2] != inputs[i0][2]),
                None,
            )
            if partner is None:
                raise ValueError("pulse_width_ns requires a matching opposite-edge input after start")
            inputs[partner][0] = int(t_start + round(val))
        elif target == "restart_gap_ns":
            idxs = _find_input_indices(inputs, axis)
            i0 = idxs[0]
            t_off = int(inputs[i0][0])
            partner = next(
                (j for j in range(i0 + 1, len(inputs)) if inputs[j][1] == "request" and inputs[j][2] == 1),
                None,
            )
            if partner is None:
                raise ValueError("restart_gap_ns requires a subsequent request=1 input")
            inputs[partner][0] = int(t_off + round(val))
        elif target == "ms":
            case["ms"] = int(round(val))
        else:
            raise ValueError(f"unsupported axis target: {target}")
    inputs.sort(key=lambda item: (int(item[0]), str(item[1])))
    max_t = max((int(item[0]) for item in inputs), default=0)
    if max_t >= int(case["ms"]) * 1_000_000:
        case["ms"] = max(int(case["ms"]), int(math.ceil((max_t + 5_000_000) / 1_000_000)))
    return case


def _failure_signature(report: dict[str, Any]) -> tuple[str, ...]:
    if report["status"] == "PASS":
        return ("PASS",)
    ev = [
        f"EV:{item['risk']}:{item['id']}:{item['status']}"
        for item in report.get("event_evidence", [])
        if item.get("status") != "PASS"
    ]
    if ev:
        return tuple(sorted(ev))
    errs = [err.split(" trace.csv")[0] for err in report.get("errors", [])]
    return tuple(sorted(set(errs))) or (report["status"],)


def _eval_metric(trace_dir: Path, metric: dict[str, Any] | None) -> float | None:
    if not metric:
        return None
    col = metric["column"]
    agg = metric.get("agg", "max")
    win = metric.get("window_ns")
    vals: list[float] = []
    for row in life.read(trace_dir):
        if win is not None and not (win[0] <= row["ns"] <= win[1]):
            continue
        if col not in row:
            raise ValueError(f"metric column {col!r} absent in trace")
        vals.append(float(row[col]))
    if not vals:
        return None
    return max(vals) if agg == "max" else min(vals)


def _trial_runner(
    cfg: dict[str, Any],
    exe: Path,
    trials_dir: Path,
    trial_id: str,
    case: dict[str, Any],
    metric: dict[str, Any] | None,
) -> dict[str, Any]:
    dest = trials_dir / trial_id
    try:
        report = proj.run_case(cfg, case, exe, dest, compare=False)
        metric_val = _eval_metric(dest, metric)
    except Exception as exc:
        report = {
            "title": case.get("title", trial_id),
            "status": "BLOCKED",
            "errors": [str(exc)],
            "states": [],
            "event_evidence": [],
            "first_deviation": None,
            "trace_sha256": None,
        }
        metric_val = None
    edges = [list(e) for e in sorted(set(zip(report.get("states", []), report.get("states", [])[1:])))]
    return {
        "trial_id": trial_id,
        "case": case,
        "status": report["status"],
        "signature": list(_failure_signature(report)),
        "errors": report.get("errors", []),
        "states": report.get("states", []),
        "edges": edges,
        "metric_value": metric_val,
        "first_deviation": report.get("first_deviation"),
        "trace_sha256": report.get("trace_sha256"),
        "report": report,
    }


def _shrink_counterexample(
    cfg: dict[str, Any],
    exe: Path,
    trials_dir: Path,
    trial: dict[str, Any],
    metric: dict[str, Any] | None,
    budget: list[int],
) -> dict[str, Any] | None:
    if trial["status"] == "PASS":
        return None
    target_sig = tuple(trial["signature"])
    best_case = copy.deepcopy(trial["case"])
    best_trial = trial

    def check_candidate(cand: dict[str, Any], tag: str) -> bool:
        if budget[0] <= 0:
            return False
        budget[0] -= 1
        res = _trial_runner(cfg, exe, trials_dir, f"shrink_{tag}_{uuid.uuid4().hex[:6]}", cand, metric)
        if tuple(res["signature"]) == target_sig:
            nonlocal best_case, best_trial
            best_case = cand
            best_trial = res
            return True
        return False

    # 1. Drop non-essential inputs from earliest to latest (preserve index 0 if needed for startup).
    changed = True
    while changed and len(best_case["inputs"]) > 1 and budget[0] > 0:
        changed = False
        for i in range(len(best_case["inputs"]) - 1, -1, -1):
            if budget[0] <= 0:
                break
            cand = copy.deepcopy(best_case)
            cand["inputs"].pop(i)
            if not cand["inputs"]:
                continue
            if check_candidate(cand, f"drop{i}"):
                changed = True
                break

    # 2. Trim trailing duration ms after first deviation / last input.
    dev = best_trial.get("first_deviation")
    last_in_ns = max((int(x[0]) for x in best_case["inputs"]), default=0)
    anchor_ns = int(dev["ns"]) if dev and dev.get("ns") is not None else last_in_ns
    target_ms = max(10, int(math.ceil((max(anchor_ns, last_in_ns) + 50_000_000) / 1_000_000)))
    if target_ms < int(best_case["ms"]) and budget[0] > 0:
        cand = copy.deepcopy(best_case)
        # Keep only checks/holds/responses within trimmed window.
        end_ns = target_ms * 1_000_000
        cand["ms"] = target_ms
        if "checks" in cand:
            cand["checks"] = [c for c in cand["checks"] if c[0] <= end_ns]
        if "holds" in cand:
            cand["holds"] = [[a, min(b, end_ns), q] for a, b, q in cand["holds"] if a < end_ns]
        check_candidate(cand, "trim")

    return {
        "source_trial_id": trial["trial_id"],
        "signature": list(target_sig),
        "original_inputs": len(trial["case"]["inputs"]),
        "shrunk_inputs": len(best_case["inputs"]),
        "original_ms": trial["case"]["ms"],
        "shrunk_ms": best_case["ms"],
        "trace_sha256": best_trial["trace_sha256"],
        "case": best_case,
        "trial": best_trial,
    }


def _coverage_candidates(
    base_case: dict[str, Any],
    base_report: dict[str, Any],
    declared_edges: set[tuple[int, int]],
    observed_edges: set[tuple[int, int]],
) -> list[tuple[str, dict[str, Any]]]:
    """Generate state-phase targeted perturbations to hit uncovered state transitions."""
    uncovered = declared_edges - observed_edges
    if not uncovered:
        return []
    # Find timestamps when the base run enters each state.
    state_windows: dict[int, int] = {}
    for tr in base_report.get("transitions", []):
        t_ns = int(round(float(tr[0]) * 1_000_000))
        st = int(tr[1])
        state_windows.setdefault(st, t_ns)
    candidates: list[tuple[str, dict[str, Any]]] = []
    for src_st, dst_st in sorted(uncovered):
        if src_st not in state_windows:
            continue
        t_enter = state_windows[src_st]
        t_inj = t_enter + 2_000_000
        cand = copy.deepcopy(base_case)
        # Keep clean inputs up to t_enter, then inject transition-targeting stimulus.
        base_inputs = [x for x in cand["inputs"] if x[0] <= t_enter]
        if dst_st == 90:
            base_inputs.extend([[t_inj, "pin", 1], [t_inj + 1_000_000, "pin", 0]])
        elif dst_st == 0:
            if src_st == 90:
                base_inputs.extend([[t_inj, "request", 0], [t_inj + 5_000_000, "reset", 1]])
            else:
                base_inputs.append([t_inj, "request", 0])
        else:
            continue
        base_inputs.sort(key=lambda item: (int(item[0]), str(item[1])))
        cand["inputs"] = base_inputs
        end_ms = max(40, int(math.ceil((t_inj + 40_000_000) / 1_000_000)))
        cand["ms"] = min(int(cand["ms"]), end_ms)
        # Drop checks from base_case that assumed full trajectory; keep non-empty path for verify().
        for key in ("checks", "holds", "responses", "event_checks"):
            cand.pop(key, None)
        cand["path"] = base_case.get("path") or [0]
        cand["title"] = f"覆盖迁移 {src_st}→{dst_st}"
        candidates.append((f"cov_{src_st}_{dst_st}", cand))
    return candidates


def _render_html(out: Path, summary: dict[str, Any]) -> None:
    rows_html = []
    for item in summary["selected_summaries"]:
        mval = "" if item["metric_value"] is None else f"{item['metric_value']:.6g}"
        rows_html.append(
            f"<tr><td>{html.escape(item['case_id'])}</td>"
            f"<td>{html.escape(item['status'])}</td>"
            f"<td>{html.escape(','.join(map(str, item['states'])))}</td>"
            f"<td>{mval}</td>"
            f"<td>{html.escape('; '.join(item['errors']) or '—')}</td></tr>"
        )
    body = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>SIM YS · 自动化探索报告 ({html.escape(summary['strategy'])})</title>
<style>body{{font:14px/1.6 system-ui,sans-serif;max-width:1040px;margin:24px auto;padding:0 16px;color:#14232d}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}th,td{{border:1px solid #d5e0e6;padding:6px 10px;text-align:left}}
th{{background:#f2f6f8}}.card{{background:#f7fafb;border:1px solid #dce6eb;border-radius:8px;padding:12px 16px;margin:12px 0}}</style></head>
<body><h1>SIM YS · System SIL 自动探索报告</h1>
<div class="card"><b>模型</b>: {html.escape(summary['model'])} · <b>策略</b>: {html.escape(summary['strategy'])} ·
<b>总试跑</b>: {summary['total_runs']} (PASS {summary['pass_count']} / FAIL {summary['fail_count']}) ·
<b>状态迁移覆盖</b>: {summary['covered_edges']} / {summary['declared_edges']}</div>
<h2>精选边界 / 极值 / 缩减反例</h2>
<table><thead><tr><th>Case ID</th><th>状态</th><th>路径</th><th>指标</th><th>说明</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table>
<p><small>binary_sha256: {html.escape(summary['binary_sha256'])}</small></p></body></html>"""
    (out / "explore_report.html").write_text(body, encoding="utf8")


def run_explore(
    folder: Path,
    spec: dict[str, Any],
    out: Path,
    *,
    audit: bool = False,
    compare_selected: bool | None = None,
    workers: int | None = None,
) -> tuple[int, dict[str, Any]]:
    folder = folder.resolve()
    out = out.resolve()
    cfg = proj.read(folder / "project.json")
    root = (folder / cfg["firmware"]).resolve()
    if out.is_relative_to(root):
        raise ValueError("探索输出目录不能放在固件目录中")
    if cfg["model"] not in proj.MODELS:
        raise ValueError("通用 explore.py 当前支持声明式/上下文模型 (pfc_dab, buck)")
    out.mkdir(parents=True)

    cases_path = folder / "cases.json"
    all_cases = proj.read(cases_path) if cases_path.is_file() else {}
    base_spec = spec.get("base_case")
    if isinstance(base_spec, str):
        if base_spec not in all_cases:
            raise ValueError(f"base_case {base_spec!r} not in cases.json")
        base_case = copy.deepcopy(all_cases[base_spec])
    elif isinstance(base_spec, dict):
        base_case = copy.deepcopy(base_spec)
    else:
        raise ValueError("spec requires base_case (name or dict)")

    strategy = spec["strategy"]
    if strategy not in ("bracket", "coarse_to_fine", "coverage"):
        raise ValueError("strategy must be bracket, coarse_to_fine, or coverage")
    axes = spec.get("axes", [])
    if strategy in ("bracket", "coarse_to_fine") and not axes:
        raise ValueError(f"{strategy} requires non-empty axes")
    if len(axes) > 3:
        raise ValueError("at most 3 axes supported")

    metric = spec.get("metric")
    max_runs = int(spec.get("max_runs", 48))
    if not 1 <= max_runs <= 256:
        raise ValueError("max_runs must be in 1..256")
    do_shrink = bool(spec.get("shrink", True))
    do_compare = bool(spec.get("compare_selected", True)) if compare_selected is None else bool(compare_selected)
    pool_workers = max(1, min(4, int(workers or spec.get("workers", 4))))

    prior = proj.read(folder / "scan.json") if (folder / "scan.json").is_file() else {}
    current = scan.inspect(root, prior.get("database"))
    current["missing"] = prior.get("missing", [])

    trials_dir = out / "trials"
    trials_dir.mkdir()
    trials: list[dict[str, Any]] = []
    brackets: list[dict[str, Any]] = []
    replay_cases: dict[str, dict[str, Any]] = {}
    shrunk_list: list[dict[str, Any]] = []
    comparisons: dict[str, Any] = {}

    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / ("sil_explore.exe" if proj.os.name == "nt" else "sil_explore")
        receipt = proj.build(folder, cfg, exe, out, audit, current)
        if audit:
            analysis = pa.analyze(exe.parent.glob("*.i"), root, Path.cwd(), cfg, receipt["sources"], "host")
            analysis["binary_sha256"] = receipt["binary_sha256"]
            analysis["profiles"] = receipt["effective_units"]
            proj.write_analysis(out, analysis, model=cfg["model"])
            if analysis["incomplete"]:
                raise ValueError("分析未完成，请看 analysis.json")
            proj.host.check_schedule(cfg, current, analysis)

        budget = [max_runs]

        def run_batch(items: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
            take = items[: budget[0]]
            if not take:
                return []
            budget[0] -= len(take)
            if pool_workers == 1 or len(take) == 1:
                res = [_trial_runner(cfg, exe, trials_dir, tid, c, metric) for tid, c in take]
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as pool:
                    res = list(pool.map(lambda it: _trial_runner(cfg, exe, trials_dir, it[0], it[1], metric), take))
            trials.extend(res)
            return res

        if strategy == "bracket":
            ax = axes[0]
            grid_vals = _frange(float(ax["min"]), float(ax["max"]), float(ax["coarse_step"]))
            coarse_items = [(f"c_{i:03d}", mutate_case(base_case, [ax], (v,))) for i, v in enumerate(grid_vals)]
            coarse_res = run_batch(coarse_items)
            pairs: list[tuple[float, float, dict[str, Any], dict[str, Any]]] = []
            for (v0, r0), (v1, r1) in zip(zip(grid_vals, coarse_res), zip(grid_vals[1:], coarse_res[1:])):
                if r0["signature"] != r1["signature"]:
                    pairs.append((float(v0), float(v1), r0, r1))
            tol = float(ax.get("tolerance", 1000.0))
            step_b = 0
            for lo_v, hi_v, lo_r, hi_r in pairs:
                while (hi_v - lo_v) > tol and budget[0] > 0:
                    mid = _norm_val((lo_v + hi_v) / 2.0)
                    if mid == lo_v or mid == hi_v:
                        break
                    step_b += 1
                    mid_r = run_batch([(f"b_{step_b:03d}", mutate_case(base_case, [ax], (mid,)))])[0]
                    if mid_r["signature"] != lo_r["signature"]:
                        hi_v, hi_r = float(mid), mid_r
                    else:
                        lo_v, lo_r = float(mid), mid_r
                brackets.append({
                    "axis": ax["name"],
                    "low_value": _norm_val(lo_v),
                    "high_value": _norm_val(hi_v),
                    "low_trial": lo_r["trial_id"],
                    "high_trial": hi_r["trial_id"],
                    "low_signature": lo_r["signature"],
                    "high_signature": hi_r["signature"],
                })
                replay_cases[lo_r["trial_id"]] = lo_r["case"]
                replay_cases[hi_r["trial_id"]] = hi_r["case"]

        elif strategy == "coarse_to_fine":
            import itertools
            grids = [_frange(float(a["min"]), float(a["max"]), float(a["coarse_step"])) for a in axes]
            combos = list(itertools.product(*grids))
            coarse_items = [(f"c_{i:03d}", mutate_case(base_case, axes, vals)) for i, vals in enumerate(combos)]
            coarse_res = run_batch(coarse_items)
            coarse_vals_map = {r["trial_id"]: vals for r, vals in zip(coarse_res, combos)}

            # Rank top-2 coarse candidates by metric (or failures first).
            agg = metric.get("agg", "max") if metric else "max"
            scored = [r for r in coarse_res if r["metric_value"] is not None]
            if scored:
                scored.sort(key=lambda r: r["metric_value"], reverse=(agg == "max"))
                seeds = scored[:2]
            else:
                seeds = [r for r in coarse_res if r["status"] != "PASS"][:2]

            seen_combos = set(combos)
            fine_items: list[tuple[str, dict[str, Any]]] = []
            for seed in seeds:
                base_vals = coarse_vals_map[seed["trial_id"]]
                ax_lists = []
                for ax, bv in zip(axes, base_vals):
                    fstep = float(ax.get("fine_step") or max(1.0, float(ax["coarse_step"]) / 5.0))
                    cstep = float(ax["coarse_step"])
                    lo = max(float(ax["min"]), float(bv) - cstep)
                    hi = min(float(ax["max"]), float(bv) + cstep)
                    ax_lists.append(_frange(lo, hi, fstep))
                for fvals in itertools.product(*ax_lists):
                    if fvals not in seen_combos:
                        seen_combos.add(fvals)
                        fine_items.append((f"f_{len(fine_items):03d}", mutate_case(base_case, axes, fvals)))
            run_batch(fine_items)

        else:  # coverage
            base_res = run_batch([("base", base_case)])[0]
            declared = {tuple(e) for e in cfg.get("edges", [])}
            observed = {tuple(e) for e in base_res["edges"]}
            cands = _coverage_candidates(base_case, base_res["report"], declared, observed)
            cov_res = run_batch(cands)
            seen_cov_edges: set[tuple[int, int]] = set(observed)
            for cr in cov_res:
                new_edges = {tuple(e) for e in cr["edges"]} - seen_cov_edges
                if new_edges:
                    seen_cov_edges.update(new_edges)
                    cr["case"]["path"] = cr["report"]["states"]
                    replay_cases[cr["trial_id"]] = cr["case"]

        # Pick top extreme(s) & failing representatives.
        if metric:
            agg = metric.get("agg", "max")
            with_m = [r for r in trials if r["metric_value"] is not None]
            if with_m:
                best_ext = max(with_m, key=lambda r: r["metric_value"]) if agg == "max" else min(with_m, key=lambda r: r["metric_value"])
                replay_cases[best_ext["trial_id"]] = best_ext["case"]

        # Distinct failing signatures -> shrink if enabled.
        seen_sigs: set[tuple[str, ...]] = set()
        fail_reps: list[dict[str, Any]] = []
        for r in trials:
            sig = tuple(r["signature"])
            if r["status"] != "PASS" and sig not in seen_sigs:
                seen_sigs.add(sig)
                fail_reps.append(r)
        for rep in fail_reps[:4]:
            replay_cases[rep["trial_id"]] = rep["case"]
            if do_shrink and budget[0] > 0:
                shr = _shrink_counterexample(cfg, exe, trials_dir, rep, metric, budget)
                if shr:
                    shrunk_id = f"shrunk_{rep['trial_id']}"
                    shr["shrunk_case_id"] = shrunk_id
                    shrunk_list.append({k: v for k, v in shr.items() if k != "trial"})
                    replay_cases[shrunk_id] = shr["case"]

        # Ensure at least one PASS baseline in replay_cases if present.
        first_pass = next((r for r in trials if r["status"] == "PASS"), None)
        if first_pass:
            replay_cases.setdefault(first_pass["trial_id"], first_pass["case"])

        # Materialize clean final results/risk_evidence for selected replay_cases + selective compare.
        selected_results: dict[str, Any] = {}
        selected_evidence: dict[str, Any] = {}
        compare_disagreement = False
        for cid, case in replay_cases.items():
            dest = out / cid
            rep = proj.run_case(cfg, case, exe, dest, compare=do_compare)
            selected_results[cid] = rep
            if rep.get("event_evidence"):
                selected_evidence[cid] = rep["event_evidence"]
            if do_compare and rep.get("comparison") is not None:
                comparisons[cid] = rep["comparison"]
            if rep["status"] == "BLOCKED":
                compare_disagreement = True

    declared_edges = {tuple(e) for e in cfg.get("edges", [])}
    observed_edges: set[tuple[int, int]] = set()
    for r in trials:
        observed_edges.update(tuple(e) for e in r["edges"])

    extremes = []
    if metric:
        agg = metric.get("agg", "max")
        with_m = [r for r in trials if r["metric_value"] is not None]
        with_m.sort(key=lambda r: r["metric_value"], reverse=(agg == "max"))
        extremes = [
            {"trial_id": r["trial_id"], "metric": metric["column"], "value": r["metric_value"], "status": r["status"]}
            for r in with_m[:5]
        ]

    pass_count = sum(1 for r in trials if r["status"] == "PASS")
    fail_count = sum(1 for r in trials if r["status"] != "PASS")
    uncovered = sorted(list(e) for e in (declared_edges - observed_edges))

    selected_summaries = [
        {
            "case_id": cid,
            "status": rep["status"],
            "states": rep["states"],
            "errors": rep["errors"],
            "metric_value": _eval_metric(out / cid, metric),
        }
        for cid, rep in selected_results.items()
    ]

    proj.save(out / "replay_cases.json", replay_cases)
    suite_sha = proj.digest(out / "replay_cases.json")
    if selected_evidence:
        proj.save(out / "risk_evidence.json", {
            "binary_sha256": receipt["binary_sha256"],
            "suite_sha256": suite_sha,
            "traces": {k: selected_results[k]["trace_sha256"] for k in selected_evidence},
            "cases": selected_evidence,
        })
    proj.save(out / "results.json", {
        "model": cfg["model"],
        "names": cfg.get("names", {}),
        "results": selected_results,
        "observed": sorted(list(e) for e in observed_edges),
        "missed": uncovered,
        "suite_sha256": suite_sha,
        "build": receipt,
    })

    summary = {
        "schema": "sil_explore.v1",
        "model": cfg["model"],
        "strategy": strategy,
        "binary_sha256": receipt["binary_sha256"],
        "total_runs": len(trials),
        "pass_count": pass_count,
        "fail_count": fail_count,
        "brackets": brackets,
        "extremes": extremes,
        "shrunk_cases": shrunk_list,
        "comparisons": comparisons,
        "compare_disagreement": compare_disagreement,
        "declared_edges": len(declared_edges),
        "covered_edges": len(declared_edges & observed_edges),
        "uncovered_transitions": uncovered[:32],
        "transitions_truncated": len(uncovered) > 32,
        "replay_case_ids": list(replay_cases),
        "selected_summaries": selected_summaries,
    }
    proj.save(out / "explore_summary.json", summary)
    _render_html(out, summary)
    return (1 if compare_disagreement else 0), summary
