#!/usr/bin/env python3
"""Declarative Mixed-Signal DFMEA Assertion Engine (`sim-ys ams assert`).

Evaluates 9 classes of mixed-signal (analog + digital + temporal) assertions
directly over `.wfs` or `.csv` captures:
    1. always           : condition holds at every sample (after optional arm_after_s)
    2. never            : condition never holds
    3. within           : after trigger rising edge, response holds within max_latency_s
    4. until            : after trigger rising edge, hold_cond remains true until release_cond
    5. sequence         : ordered list of trigger conditions occur within max_span_s
    6. pulse_count      : rising-edge pulse count of signal inside each active window matches [min, max]
    7. duration         : each high-level interval of condition satisfies [min_s, max_s]
    8. state_transition : discrete state signal never performs a forbidden (from -> to) jump
    9. coverage         : condition must become true at least min_hits times (else INCONCLUSIVE)
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import sys
from typing import Any, Mapping

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scope") not in sys.path:
    sys.path.insert(0, str(ROOT / "scope"))

from waveform_scope.scope_config import resolve_signal_key
from waveform_scope.scope_data import Signal, Store, file_case

SUPPORTED_KINDS = frozenset({
    "always",
    "never",
    "within",
    "until",
    "sequence",
    "pulse_count",
    "duration",
    "state_transition",
    "coverage",
})


def _align_signals(signals: Mapping[str, Signal]) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Align all capture signals onto a unified sorted physical time grid."""
    if not signals:
        raise ValueError("Capture contains no signals")
    # Use the union of time grids (deduplicated) if small, or primary finest grid
    primary = max(signals.values(), key=lambda s: s.time.size)
    base_t = np.asarray(primary.time, dtype=np.float64)
    aligned: dict[str, np.ndarray] = {}
    for key, sig in signals.items():
        t = np.asarray(sig.time, dtype=np.float64)
        v = np.asarray(sig.value, dtype=np.float64)
        if t.shape == base_t.shape and np.array_equal(t, base_t):
            aligned[key] = v
        elif sig.kind == "step":
            idx = np.clip(t.searchsorted(base_t, side="right") - 1, 0, len(v) - 1)
            aligned[key] = v[idx]
        else:
            aligned[key] = np.interp(base_t, t, v)
    return base_t, aligned


def _eval_expr_array(expr: str, aligned: Mapping[str, np.ndarray], n_samples: int) -> np.ndarray:
    """Safely evaluate a numeric/boolean expression over aligned signal arrays."""
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid assertion expression {expr!r}: {exc}") from exc

    avail_keys = list(aligned.keys())

    def _resolve(name: str) -> np.ndarray:
        matched = resolve_signal_key(name, avail_keys)
        if matched is None:
            raise ValueError(f"Unknown signal {name!r} in expression {expr!r}")
        return aligned[matched]

    def _eval(node: ast.AST):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return np.full(n_samples, node.value, dtype=bool)
            if isinstance(node.value, (int, float)):
                return float(node.value)
            raise ValueError(f"Unsupported constant {node.value!r}")
        if isinstance(node, ast.Name):
            return _resolve(node.id)
        if isinstance(node, ast.Attribute):
            parts = []
            cur: ast.AST = node
            while isinstance(cur, ast.Attribute):
                parts.append(cur.attr)
                cur = cur.value
            if isinstance(cur, ast.Name):
                parts.append(cur.id)
                return _resolve(".".join(reversed(parts)))
            raise ValueError("Unsupported attribute access")
        if isinstance(node, ast.UnaryOp):
            v = _eval(node.operand)
            if isinstance(node.op, ast.Not):
                return ~np.asarray(v, dtype=bool)
            if isinstance(node.op, ast.USub):
                return -np.asarray(v, dtype=np.float64)
            if isinstance(node.op, ast.UAdd):
                return +np.asarray(v, dtype=np.float64)
            raise ValueError(f"Unsupported unary op {type(node.op).__name__}")
        if isinstance(node, ast.BoolOp):
            vals = [np.asarray(_eval(v), dtype=bool) for v in node.values]
            acc = vals[0].copy()
            for nxt in vals[1:]:
                acc = (acc & nxt) if isinstance(node.op, ast.And) else (acc | nxt)
            return acc
        if isinstance(node, ast.BinOp):
            l = _eval(node.left)
            r = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return l + r
            if isinstance(node.op, ast.Sub):
                return l - r
            if isinstance(node.op, ast.Mult):
                return l * r
            if isinstance(node.op, ast.Div):
                with np.errstate(divide="ignore", invalid="ignore"):
                    return np.divide(l, r)
            raise ValueError(f"Unsupported binary op {type(node.op).__name__}")
        if isinstance(node, ast.Compare):
            left = _eval(node.left)
            acc = np.ones(n_samples, dtype=bool)
            for op, comp in zip(node.ops, node.comparators):
                right = _eval(comp)
                if isinstance(op, ast.Lt):
                    cur = left < right
                elif isinstance(op, ast.LtE):
                    cur = left <= right
                elif isinstance(op, ast.Gt):
                    cur = left > right
                elif isinstance(op, ast.GtE):
                    cur = left >= right
                elif isinstance(op, ast.Eq):
                    cur = np.isclose(left, right, rtol=0.0, atol=1e-9)
                elif isinstance(op, ast.NotEq):
                    cur = ~np.isclose(left, right, rtol=0.0, atol=1e-9)
                else:
                    raise ValueError(f"Unsupported comparison {type(op).__name__}")
                acc = acc & np.asarray(cur, dtype=bool)
                left = right
            return acc
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "abs":
            return np.abs(_eval(node.args[0]))
        raise ValueError(f"Unsupported AST node {type(node).__name__}")

    out = _eval(tree.body)
    return np.broadcast_to(np.asarray(out), (n_samples,))


def _eval_bool(expr: str, aligned: Mapping[str, np.ndarray], n_samples: int) -> np.ndarray:
    arr = _eval_expr_array(expr, aligned, n_samples)
    return arr.astype(bool) if arr.dtype == bool else (arr > 0.5)


def _rising_edges(cond: np.ndarray, mask: np.ndarray) -> np.ndarray:
    c = cond & mask
    prev = np.concatenate(([False], c[:-1]))
    return np.flatnonzero(c & ~prev)


def evaluate_rule(
    rule: dict[str, Any],
    time_s: np.ndarray,
    aligned: Mapping[str, np.ndarray],
) -> dict[str, Any]:
    name = str(rule.get("name", "unnamed"))
    kind = str(rule.get("kind", "")).strip().lower()
    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"Rule {name!r}: unsupported kind {kind!r}")
    arm_after_s = float(rule.get("arm_after_s", -np.inf))
    mask = time_s >= arm_after_s
    n = time_s.size

    if kind == "always":
        cond = _eval_bool(rule["condition"], aligned, n)
        bad = np.flatnonzero(mask & ~cond)
        if bad.size:
            i = int(bad[0])
            return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                    "first_violation_time_s": float(time_s[i]), "violation_count": int(bad.size)}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "violation_count": 0}

    if kind == "never":
        cond = _eval_bool(rule["condition"], aligned, n)
        bad = np.flatnonzero(mask & cond)
        if bad.size:
            i = int(bad[0])
            return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                    "first_violation_time_s": float(time_s[i]), "violation_count": int(bad.size)}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "violation_count": 0}

    if kind == "within":
        trig = _eval_bool(rule["trigger"], aligned, n)
        resp = _eval_bool(rule["response"], aligned, n)
        max_lat = float(rule["max_latency_s"])
        edges = _rising_edges(trig, mask)
        if edges.size == 0:
            if rule.get("require_trigger", False):
                return {"name": name, "kind": kind, "verdict": "INCONCLUSIVE", "passed": False,
                        "reason": "trigger never occurred"}
            return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "triggers": 0}
        for idx in edges:
            t0 = float(time_s[idx])
            end = int(time_s.searchsorted(t0 + max_lat, side="right"))
            win_resp = resp[idx:end]
            if not np.any(win_resp):
                return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                        "first_violation_time_s": t0, "max_latency_s": max_lat,
                        "reason": "response did not occur within max_latency_s"}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "triggers": int(edges.size)}

    if kind == "until":
        trig = _eval_bool(rule["trigger"], aligned, n)
        hold = _eval_bool(rule["hold"], aligned, n)
        release = _eval_bool(rule["release"], aligned, n)
        settle_s = float(rule.get("settle_s", 0.0))
        edges = _rising_edges(trig, mask)
        for idx in edges:
            t_start = float(time_s[idx]) + settle_s
            start_i = int(time_s.searchsorted(t_start, side="left"))
            for j in range(start_i, n):
                if release[j]:
                    break
                if not hold[j]:
                    return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                            "trigger_time_s": float(time_s[idx]),
                            "first_violation_time_s": float(time_s[j]),
                            "reason": "hold condition broken before release condition"}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "triggers": int(edges.size)}

    if kind == "sequence":
        steps = [_eval_bool(expr, aligned, n) for expr in rule["steps"]]
        max_span = float(rule.get("max_span_s", np.inf))
        cur_i = int(np.flatnonzero(mask)[0]) if np.any(mask) else n
        hit_times: list[float] = []
        for s_idx, cond in enumerate(steps):
            hits = np.flatnonzero(cond[cur_i:])
            if not hits.size:
                return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                        "failed_step": s_idx, "hit_times_s": hit_times,
                        "reason": f"sequence step {s_idx} never occurred after prior step"}
            cur_i = cur_i + int(hits[0])
            hit_times.append(float(time_s[cur_i]))
        if len(hit_times) >= 2 and (hit_times[-1] - hit_times[0]) > max_span:
            return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                    "hit_times_s": hit_times, "span_s": hit_times[-1] - hit_times[0],
                    "reason": "sequence exceeded max_span_s"}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "hit_times_s": hit_times}

    if kind == "pulse_count":
        win = _eval_bool(rule["window"], aligned, n) & mask
        pulse = _eval_bool(rule["pulse"], aligned, n)
        min_c = int(rule.get("min_count", rule.get("exact_count", 1)))
        max_c = int(rule.get("max_count", rule.get("exact_count", 10**9)))
        # Find contiguous True intervals of window
        padded = np.concatenate(([False], win, [False]))
        starts = np.flatnonzero(padded[1:] & ~padded[:-1])
        stops = np.flatnonzero(~padded[1:] & padded[:-1])
        counts: list[int] = []
        for a, b in zip(starts, stops):
            seg = pulse[a:b]
            p_edges = int(np.sum(seg & ~np.concatenate(([False], seg[:-1]))))
            counts.append(p_edges)
            if p_edges < min_c or p_edges > max_c:
                return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                        "first_violation_time_s": float(time_s[a]),
                        "measured_count": p_edges, "expected": [min_c, max_c]}
        if not counts and rule.get("require_window", False):
            return {"name": name, "kind": kind, "verdict": "INCONCLUSIVE", "passed": False,
                    "reason": "window never active"}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "window_counts": counts}

    if kind == "duration":
        cond = _eval_bool(rule["condition"], aligned, n) & mask
        min_s = float(rule.get("min_s", 0.0))
        max_s = float(rule.get("max_s", np.inf))
        padded = np.concatenate(([False], cond, [False]))
        starts = np.flatnonzero(padded[1:] & ~padded[:-1])
        stops = np.flatnonzero(~padded[1:] & padded[:-1])
        durations: list[float] = []
        for a, b in zip(starts, stops):
            # Ignore truncated intervals touching record boundaries if requested
            if rule.get("ignore_boundary", True) and (a == 0 or b >= n):
                continue
            dt = float(time_s[min(b, n - 1)] - time_s[a])
            durations.append(dt)
            if dt < min_s or dt > max_s:
                return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                        "first_violation_time_s": float(time_s[a]),
                        "measured_duration_s": dt, "expected_s": [min_s, max_s]}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "intervals": len(durations)}

    if kind == "state_transition":
        arr = np.rint(_eval_expr_array(rule["signal"], aligned, n)).astype(np.int64)
        forbidden = {(int(pair[0]), int(pair[1])) for pair in rule.get("forbidden", [])}
        allowed = {(int(pair[0]), int(pair[1])) for pair in rule.get("allowed", [])}
        idx_valid = np.flatnonzero(mask)
        for k in range(1, idx_valid.size):
            i0, i1 = int(idx_valid[k - 1]), int(idx_valid[k])
            s0, s1 = int(arr[i0]), int(arr[i1])
            if s0 == s1:
                continue
            if (s0, s1) in forbidden or (allowed and (s0, s1) not in allowed):
                return {"name": name, "kind": kind, "verdict": "FAIL", "passed": False,
                        "first_violation_time_s": float(time_s[i1]),
                        "transition": [s0, s1]}
        return {"name": name, "kind": kind, "verdict": "PASS", "passed": True}

    # coverage
    cond = _eval_bool(rule["condition"], aligned, n)
    min_hits = int(rule.get("min_hits", 1))
    edges = _rising_edges(cond, mask)
    if edges.size < min_hits:
        return {"name": name, "kind": kind, "verdict": "INCONCLUSIVE", "passed": False,
                "hits": int(edges.size), "min_hits": min_hits}
    return {"name": name, "kind": kind, "verdict": "PASS", "passed": True, "hits": int(edges.size)}


def evaluate_dfmea_rules(
    waveform_path: str | Path,
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    case = file_case(Path(waveform_path))
    store = Store({case.id: case})
    cap = store.get(case.id)
    time_s, aligned = _align_signals(cap.signals)
    results = [evaluate_rule(r, time_s, aligned) for r in rules]

    has_fail = any(r["verdict"] == "FAIL" for r in results)
    has_inc = any(r["verdict"] == "INCONCLUSIVE" for r in results)
    verdict = "FAIL" if has_fail else ("INCONCLUSIVE" if has_inc else "PASS")
    return {
        "schema": "sim_ys.ams_dfmea_report.v1",
        "waveform": str(Path(waveform_path).resolve()),
        "verdict": verdict,
        "passed": verdict == "PASS",
        "summary": {
            "total": len(results),
            "passed": sum(1 for r in results if r["verdict"] == "PASS"),
            "failed": sum(1 for r in results if r["verdict"] == "FAIL"),
            "inconclusive": sum(1 for r in results if r["verdict"] == "INCONCLUSIVE"),
        },
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate declarative mixed-signal DFMEA assertions on a WFS/CSV capture.")
    parser.add_argument("waveform", help="Path to .wfs or .csv waveform capture")
    parser.add_argument("--rules", required=True, help="Path to JSON rules file")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    parser.add_argument("--out", help="Optional path to write JSON report")
    args = parser.parse_args(argv)

    raw = json.loads(Path(args.rules).read_text(encoding="utf-8"))
    rules = raw["rules"] if isinstance(raw, dict) and "rules" in raw else raw
    rep = evaluate_dfmea_rules(args.waveform, rules)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        s = rep["summary"]
        print(f"=== SIM_YS Mixed-Signal DFMEA Assertions: {rep['verdict']} "
              f"({s['passed']}/{s['total']} PASS, {s['failed']} FAIL, {s['inconclusive']} INCONCLUSIVE) ===")
        for r in rep["results"]:
            extra = f" @ {r['first_violation_time_s']*1e3:.4f} ms" if "first_violation_time_s" in r else ""
            print(f"  [{r['verdict']:12s}] {r['name']} ({r['kind']}){extra}")
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
