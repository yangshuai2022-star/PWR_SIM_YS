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
    if report["status"] == "BLOCKED":
        return ("BLOCKED", *sorted(set(report.get("errors", []))))
    ev = [
        f"EV:{item['risk']}:{item['id']}:{item['status']}"
        for item in report.get("event_evidence", [])
        if item.get("status") != "PASS"
    ]
    if ev:
        return tuple(sorted(ev))
    errs = [err.split(" trace.csv")[0] for err in report.get("errors", [])]
    return tuple(sorted(set(errs))) or (report["status"],)


def _failure_context(report: dict[str, Any]) -> dict[str, Any] | None:
    dev = report.get("first_deviation")
    rows = dev.get("rows", []) if isinstance(dev, dict) else []
    if not rows:
        return None
    current_pos = 0 if dev.get("index") == 0 else min(1, len(rows) - 1)
    current = rows[current_pos]
    previous = rows[max(0, current_pos - 1)]
    discrete = (
        "system", "stage", "fault", "gate", "latched", "request", "pin",
        "pfc_gate", "dab_gate", "permit",
    )

    def state(row: dict[str, Any]) -> dict[str, Any]:
        result = {key: row[key] for key in discrete if key in row}
        for key in ("bus_v", "output_v", "current_a"):
            if key in row:
                result[key] = round(float(row[key]), 9)
        return result

    return {
        "event": current.get("event"),
        "ns": current["ns"],
        "reason": dev["reason"].split(" trace.csv")[0],
        "before": state(previous),
        "at_failure": state(current),
        "violations": [
            {"id": rule["id"], "ns": rule["sample"]["ns"], "actual": rule["sample"]["actual"]}
            for rule in report.get("event_evidence", []) if rule["status"] == "FAIL"
        ],
    }


def _axis_observation(case: dict[str, Any], axis: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    inputs = case["inputs"]
    target = axis["target"]
    if target == "ms":
        return {"target": target, "value": int(case["ms"])}
    i0 = _find_input_indices(inputs, axis)[0]
    item = inputs[i0]
    observation: dict[str, Any] = {"target": target}
    if target == "pulse_width_ns":
        partner = next(
            (other for other in inputs[i0 + 1:] if other[1] == item[1] and other[2] != item[2]),
            None,
        )
        if partner is None:
            raise ValueError("pulse_width_ns requires a matching opposite-edge input after start")
        observation.update(start_ns=int(item[0]), end_ns=int(partner[0]), value=int(partner[0]) - int(item[0]))
    elif target == "restart_gap_ns":
        partner = next(
            (other for other in inputs[i0 + 1:] if other[1] == "request" and other[2] == 1),
            None,
        )
        if partner is None:
            raise ValueError("restart_gap_ns requires a subsequent request=1 input")
        observation.update(start_ns=int(item[0]), end_ns=int(partner[0]), value=int(partner[0]) - int(item[0]))
    elif target == "input_time_ns":
        observation.update(start_ns=int(item[0]), value=int(item[0]))
    elif target == "input_value":
        observation["value"] = item[2]
    else:
        raise ValueError(f"unsupported axis target: {target}")
    if "start_ns" in observation:
        period = int(cfg.get("periods_ns", {}).get("system", 0))
        if period > 0:
            observation["system_phase_ns"] = observation["start_ns"] % period
    return observation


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
    discovery: bool = False,
) -> dict[str, Any]:
    dest = trials_dir / trial_id
    try:
        report = proj.run_case(cfg, case, exe, dest, compare=False, discovery=discovery)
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
        "failure_context": _failure_context(report),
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
    if trial["status"] != "FAIL":
        return None
    target_sig = tuple(trial["signature"])
    best_case = copy.deepcopy(trial["case"])
    best_trial = trial
    target_context = trial.get("failure_context")
    if not target_context:
        return None
    trigger_ns = target_context["ns"]

    def check_candidate(cand: dict[str, Any], tag: str) -> bool:
        if budget[0] <= 0:
            return False
        budget[0] -= 1
        res = _trial_runner(cfg, exe, trials_dir, f"shrink_{tag}_{uuid.uuid4().hex[:6]}", cand, metric)
        if (
            res["status"] == "FAIL"
            and tuple(res["signature"]) == target_sig
            and res.get("failure_context") == target_context
        ):
            nonlocal best_case, best_trial
            best_case = cand
            best_trial = res
            return True
        return False

    # Keep the input history that established the first violation.
    changed = True
    while changed and len(best_case["inputs"]) > 1 and budget[0] > 0:
        changed = False
        for i in range(len(best_case["inputs"]) - 1, -1, -1):
            if budget[0] <= 0:
                break
            if best_case["inputs"][i][0] <= trigger_ns:
                continue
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
        "protected_inputs": sum(item[0] <= trigger_ns for item in best_case["inputs"]),
        "failure_context": target_context,
        "case": best_case,
        "trial": best_trial,
    }


def _coverage_candidates(
    base_case: dict[str, Any],
    base_report: dict[str, Any],
    uncovered: set[tuple[int, int]],
    period_ns: int,
) -> list[tuple[str, dict[str, Any]]]:
    """Probe the first usable dwell of each source state without assuming destination codes."""
    pending = {src for src, _ in uncovered}
    entries = []
    for tr in base_report.get("transitions", []):
        if not entries or tr[1] != entries[-1][1]:
            entries.append((round(tr[0] * 1_000_000), tr[1]))
    end = base_case["ms"] * 1_000_000
    candidates = []
    for (start, state), (stop, _) in zip(entries, entries[1:] + [(end, None)]):
        if state not in pending or stop - start < 2:
            continue
        pending.remove(state)
        at = start + min(period_ns, (stop - start) // 2)
        prefix = [x for x in base_case["inputs"] if x[0] < at]
        levels = {key: value for _, key, value in sorted(prefix)}
        actions = {}
        if not levels.get("pin") and at + period_ns < end:
            actions["pin"] = [[at, "pin", 1], [at + period_ns, "pin", 0]]
        if levels.get("request"):
            actions["stop"] = [[at, "request", 0]]
        for name, edges in actions.items():
            case = {"title": f"状态 {state} · {name}", "inputs": prefix + edges, "ms": base_case["ms"]}
            if "oc_a" in base_case:
                case["oc_a"] = base_case["oc_a"]
            candidates.append((f"cov_{len(candidates)}_{name}", case))
    return candidates


def _render_html(out: Path, summary: dict[str, Any]) -> None:
    boundaries = []
    for boundary in summary["brackets"]:
        title = "通过与失败的分界" if boundary["kind"] == "PASS_FAIL" else "两端均失败，违规规则发生变化"
        phase = boundary["low_observed"].get("system_phase_ns")
        detail = f" · 左端系统任务相位 {phase} ns" if phase is not None else ""
        boundaries.append(
            f"<p>{html.escape(boundary['axis'])} [{boundary['low_value']}, {boundary['high_value']}]"
            f" · {title}{detail} · {'已收敛' if boundary['converged'] else '未收敛'}</p>"
        )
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
<b>总试跑</b>: {summary['total_runs']} (PASS {summary['pass_count']} / FAIL {summary['fail_count']} / BLOCKED {summary['blocked_count']} / 仅观测 {summary['observed_only_count']}) ·
<b>状态迁移覆盖</b>: {summary['covered_edges']} / {summary['declared_edges']}</div>
<p>探索{'完成' if summary['search_complete'] else '未完成'} · 步长复核{'存在分歧' if summary['compare_disagreement'] else '无已知分歧'}</p>
{''.join(boundaries)}
{'<p>自动扰动仅检查已声明的非法转移与禁止组合。详见 coverage_observations.json，实测路径不作为验收期望。</p>' if summary["strategy"] == "coverage" else ""}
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
    if cfg["model"] == proj.LI_MODEL:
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
    if strategy == "bracket" and len(axes) != 1:
        raise ValueError("bracket requires exactly one axis")
    if len(axes) > 3:
        raise ValueError("at most 3 axes supported")

    metric = spec.get("metric")
    if metric:
        proj.require_observed_fields(cfg, {metric["column"]})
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
    search_complete = True
    discoveries = []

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

        def run_batch(items: list[tuple[str, dict[str, Any]]], *, discovery=False) -> list[dict[str, Any]]:
            take = items[: budget[0]]
            if not take:
                return []
            budget[0] -= len(take)
            if pool_workers == 1 or len(take) == 1:
                res = [_trial_runner(cfg, exe, trials_dir, tid, c, metric, discovery) for tid, c in take]
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as pool:
                    res = list(pool.map(lambda it: _trial_runner(cfg, exe, trials_dir, it[0], it[1], metric, discovery), take))
            (discoveries if discovery else trials).extend(res)
            return res

        if strategy == "bracket":
            ax = axes[0]
            grid_vals = _frange(float(ax["min"]), float(ax["max"]), float(ax["coarse_step"]))
            coarse_items = [(f"c_{i:03d}", mutate_case(base_case, [ax], (v,))) for i, v in enumerate(grid_vals)]
            coarse_res = run_batch(coarse_items)
            if len(coarse_res) != len(coarse_items):
                search_complete = False
            pairs: list[tuple[float, float, dict[str, Any], dict[str, Any]]] = []
            for (v0, r0), (v1, r1) in zip(zip(grid_vals, coarse_res), zip(grid_vals[1:], coarse_res[1:])):
                if "BLOCKED" not in (r0["status"], r1["status"]) and r0["signature"] != r1["signature"]:
                    pairs.append((float(v0), float(v1), r0, r1))
                elif "BLOCKED" in (r0["status"], r1["status"]):
                    search_complete = False
            tol = float(ax.get("tolerance", 1000.0))
            if tol <= 0:
                raise ValueError("bracket tolerance must be positive")
            step_b = 0
            for lo_v, hi_v, lo_r, hi_r in pairs:
                while (hi_v - lo_v) > tol and budget[0] > 0:
                    mid = _norm_val((lo_v + hi_v) / 2.0)
                    if mid == lo_v or mid == hi_v:
                        break
                    step_b += 1
                    mid_r = run_batch([(f"b_{step_b:03d}", mutate_case(base_case, [ax], (mid,)))])[0]
                    if mid_r["status"] == "BLOCKED":
                        search_complete = False
                        break
                    if mid_r["signature"] != lo_r["signature"]:
                        hi_v, hi_r = float(mid), mid_r
                    else:
                        lo_v, lo_r = float(mid), mid_r
                status_pair = {lo_r["status"], hi_r["status"]}
                boundary_kind = "PASS_FAIL" if status_pair == {"PASS", "FAIL"} else "FAILURE_SIGNATURE_CHANGE"
                low_observed = _axis_observation(lo_r["case"], ax, cfg)
                high_observed = _axis_observation(hi_r["case"], ax, cfg)
                converged = 0 < high_observed["value"] - low_observed["value"] <= tol
                if not converged:
                    search_complete = False
                brackets.append({
                    "axis": ax["name"],
                    "kind": boundary_kind,
                    "converged": converged,
                    "tolerance": _norm_val(tol),
                    "low_value": low_observed["value"],
                    "high_value": high_observed["value"],
                    "low_observed": low_observed,
                    "high_observed": high_observed,
                    "low_trial": lo_r["trial_id"],
                    "high_trial": hi_r["trial_id"],
                    "low_status": lo_r["status"],
                    "high_status": hi_r["status"],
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
            cands = _coverage_candidates(base_case, base_res["report"], declared - observed, cfg["periods_ns"]["system"])
            run_batch(cands, discovery=True)
            search_complete = len(discoveries) == len(cands)
            proj.save(out / "coverage_observations.json", [
                {k: r[k] for k in ("trial_id", "case", "states", "status", "errors", "first_deviation",
                                    "metric_value", "trace_sha256")} for r in discoveries
            ])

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
            if r["status"] == "FAIL" and sig not in seen_sigs:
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
    for r in trials + discoveries:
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

    all_trials = trials + discoveries
    pass_count = sum(1 for r in trials if r["status"] == "PASS")
    fail_count = sum(1 for r in all_trials if r["status"] == "FAIL")
    blocked_count = sum(1 for r in all_trials if r["status"] == "BLOCKED")
    search_complete = search_complete and blocked_count == 0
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
        "total_runs": len(all_trials),
        "observed_only_count": sum(r["status"] == "OBSERVED" for r in discoveries),
        "discovery_failures": [r["trial_id"] for r in discoveries if r["status"] == "FAIL"],
        "pass_count": pass_count,
        "fail_count": fail_count,
        "blocked_count": blocked_count,
        "search_complete": search_complete,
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
    return (1 if compare_disagreement or not search_complete else 0), summary
