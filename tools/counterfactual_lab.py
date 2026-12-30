#!/usr/bin/env python3
"""S5: Counterfactual Scope & Multi-Pass Causal Ablation Lab.

Rewinds to `pre_cycles` before a selected anomaly window, runs a parallel batch of
single-factor counterfactual branches (Pass 1), tests pairwise interactions among
the top-K factors (Pass 2), optionally exports top WFS overlays for Scope (Pass 3),
and identifies minimal safe fixes.

Scope caveat: outputs represent deterministic simulation counterfactuals
(`causal_scope="counterfactual_hypothesis_narrowing"`), not hardware bench proof.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.sim_daemon import SimDaemonPool, probe_map

SCHEMA = "sim_ys.counterfactual.v1"


def _merge_interventions(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for k, v in b.items():
        if k == "elem_overrides" and "elem_overrides" in out:
            merged_eos = list(out["elem_overrides"]) + list(v)
            out["elem_overrides"] = merged_eos
        else:
            out[k] = v
    return out


def _extract_metric(branch_res: dict[str, Any], signal_id: str, metric: str) -> float | None:
    if metric == "recovery_time_s":
        v = branch_res.get("recovery_time_s")
        return float(v) if isinstance(v, (int, float)) else None
    pm = probe_map(branch_res)
    stats = pm.get(signal_id)
    if not stats:
        return None
    v = stats.get(metric)
    return float(v) if isinstance(v, (int, float)) else None


def build_default_factors(netlist_doc: dict[str, Any]) -> list[dict[str, Any]]:
    elems = {e.get("name"): e for e in netlist_doc.get("elements", []) if isinstance(e, dict) and e.get("name")}
    factors: list[dict[str, Any]] = [
        {"id": "remove_deadband_delay", "label": "移除死区延迟 (RED=FED=0)", "intervention": {"deadband": {"mod_ch": 0, "red_counts": 0, "fed_counts": 0}}},
        {"id": "add_driver_delay_80ns", "label": "注入驱动延迟 (+80 ns)", "intervention": {"driver_delay_s": 80e-9}},
        {"id": "remove_exec_delay", "label": "消除 ISR 执行延迟 (0 s)", "intervention": {"exec_delay_s": 0.0}},
        {"id": "adc_filter_1us", "label": "加入 ADC RC 滤波 (τ=1 μs)", "intervention": {"adc_filter_tau_s": 1e-6}},
        {"id": "adc_noise_50mv", "label": "注入 ADC 噪声 (50 mV rms)", "intervention": {"adc_noise_rms_v": 0.05}},
        {"id": "freeze_controller", "label": "冻结控制指令输出", "intervention": {"freeze_ctrl": True}},
        {"id": "halve_ki", "label": "积分增益 Ki 减半", "intervention": {"ki_scale": 0.5}},
        {"id": "double_kp", "label": "比例增益 Kp 加倍", "intervention": {"kp_scale": 2.0}},
    ]
    for ind_name in ("Lf", "Lr"):
        el = elems.get(ind_name)
        if el and el.get("type") == "inductor" and isinstance(el.get("l"), (int, float)):
            factors.append({
                "id": f"ind_{ind_name}_plus_15pct",
                "label": f"{ind_name} +15% (磁链守恒)",
                "intervention": {
                    "mutate_mode": "keep_flux_charge",
                    "elem_overrides": [{"elem": ind_name, "param": "l", "value": float(el["l"]) * 1.15, "mode": "keep_flux_charge"}],
                },
            })
            break
    cout = elems.get("Cout")
    if cout and cout.get("type") == "capacitor" and isinstance(cout.get("r_esr"), (int, float)) and float(cout["r_esr"]) > 0.0:
        factors.append({
            "id": "cout_esr_x2",
            "label": "Cout ESR ×2",
            "intervention": {
                "elem_overrides": [{"elem": "Cout", "param": "r_esr", "value": float(cout["r_esr"]) * 2.0}],
            },
        })
    t1 = elems.get("T1")
    if t1 and t1.get("type") in ("transformer", "coupled_inductor") and isinstance(t1.get("l_mag"), (int, float)) and float(t1["l_mag"]) > 0.0:
        factors.append({
            "id": "t1_lmag_minus_15pct",
            "label": "T1 励磁电感 Lm -15% (磁链守恒)",
            "intervention": {
                "mutate_mode": "keep_flux_charge",
                "elem_overrides": [{"elem": "T1", "param": "l_mag", "value": float(t1["l_mag"]) * 0.85, "mode": "keep_flux_charge"}],
            },
        })
    return factors


def run_counterfactual_ablation(
    netlist_path: str | Path,
    t_start_s: float,
    t_stop_s: float,
    target_signal: str,
    target_metric: str = "p2p",
    *,
    pre_cycles: int = 10,
    f_sw_hz: float = 100e3,
    factors: list[dict[str, Any]] | None = None,
    top_k_interactions: int = 3,
    out_dir: str | Path | None = None,
    pool: SimDaemonPool | None = None,
    workers: int | None = None,
    prefer_lower: bool = True,
) -> dict[str, Any]:
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    nl_doc = json.loads(nl.read_text(encoding="utf-8"))
    if t_stop_s <= t_start_s:
        raise ValueError("t_stop_s must be greater than t_start_s")
    t_fork_s = max(0.0, float(t_start_s) - max(0, int(pre_cycles)) / max(1.0, float(f_sw_hz)))
    active_factors = factors if factors is not None else build_default_factors(nl_doc)

    dest = Path(out_dir).resolve() if out_dir is not None else None
    if dest is not None:
        dest.mkdir(parents=True, exist_ok=True)

    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=workers)
    try:
        mid = active_pool.load_model(nl)["model_id"]
        pref = active_pool.capture_prefix(mid, t_fork_s)
        snap_id = pref["snap_id"]

        # Pass 1: baseline + single-factor A/B branches in parallel
        pass1_branches = [{"id": "baseline", "intervention": {}}] + [
            {"id": f["id"], "intervention": f["intervention"]} for f in active_factors
        ]
        pass1_batch = active_pool.fork_batch(
            snap_id,
            pass1_branches,
            t_stop_s=t_stop_s,
            steady_start_s=t_start_s,
            steady_stop_s=t_stop_s,
        )
        base_res = pass1_batch["branches"][0]
        base_val = _extract_metric(base_res, target_signal, target_metric)
        if base_val is None:
            raise ValueError(f"Target metric '{target_signal}.{target_metric}' not found in baseline run")

        factor_map = {f["id"]: f for f in active_factors}
        rankings: list[dict[str, Any]] = []
        for br in pass1_batch["branches"][1:]:
            fid = br["id"]
            val = _extract_metric(br, target_signal, target_metric)
            if val is None or not br.get("ok"):
                rankings.append({
                    "id": fid,
                    "label": factor_map[fid].get("label", fid),
                    "ok": bool(br.get("ok")),
                    "error": br.get("error"),
                    "metric_value": val,
                    "delta": None,
                    "delta_pct": None,
                    "shoot_through": br.get("shoot_through", 0),
                    "isr_overruns": br.get("isr_overruns", 0),
                    "finite": bool(br.get("finite")),
                    "wfs_out": None,
                })
                continue
            delta = val - base_val
            denom = abs(base_val) if abs(base_val) > 1e-12 else 1.0
            delta_pct = (delta / denom) * 100.0
            rankings.append({
                "id": fid,
                "label": factor_map[fid].get("label", fid),
                "ok": True,
                "metric_value": round(val, 9),
                "delta": round(delta, 9),
                "delta_pct": round(delta_pct, 4),
                "shoot_through": br.get("shoot_through", 0),
                "isr_overruns": br.get("isr_overruns", 0),
                "finite": bool(br.get("finite")),
                "wfs_out": None,
            })

        rankings.sort(key=lambda r: abs(r["delta_pct"]) if isinstance(r["delta_pct"], (int, float)) else -1.0, reverse=True)

        # Pass 2: Pairwise interactions of Top-K factors
        valid_top = [r for r in rankings if r.get("ok") and isinstance(r.get("delta"), (int, float))][: max(0, int(top_k_interactions))]
        interactions: list[dict[str, Any]] = []
        pass2_branches: list[dict[str, Any]] = []
        pair_meta: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for i in range(len(valid_top)):
            for j in range(i + 1, len(valid_top)):
                a, b = valid_top[i], valid_top[j]
                pid = f"pair__{a['id']}__{b['id']}"
                pass2_branches.append({
                    "id": pid,
                    "intervention": _merge_interventions(factor_map[a["id"]]["intervention"], factor_map[b["id"]]["intervention"]),
                })
                pair_meta.append((a, b))
        if pass2_branches:
            pass2_batch = active_pool.fork_batch(
                snap_id,
                pass2_branches,
                t_stop_s=t_stop_s,
                steady_start_s=t_start_s,
                steady_stop_s=t_stop_s,
            )
            for (a, b), br in zip(pair_meta, pass2_batch["branches"]):
                pval = _extract_metric(br, target_signal, target_metric)
                if not br.get("ok") or pval is None:
                    continue
                actual_delta = pval - base_val
                expected_delta = float(a["delta"]) + float(b["delta"])
                synergy = actual_delta - expected_delta
                denom = abs(base_val) if abs(base_val) > 1e-12 else 1.0
                interactions.append({
                    "pair": [a["id"], b["id"]],
                    "labels": [a["label"], b["label"]],
                    "metric_value": round(pval, 9),
                    "actual_delta": round(actual_delta, 9),
                    "additive_expected_delta": round(expected_delta, 9),
                    "synergy_delta": round(synergy, 9),
                    "interaction_pct": round((synergy / denom) * 100.0, 4),
                    "non_additive": abs(synergy / denom) * 100.0 >= 1.0,
                })

        # Pass 3: Export WFS archives for baseline + top-2 causal candidates for Scope overlay
        wfs_exports: dict[str, str] = {}
        if dest is not None:
            exp_branches: list[dict[str, Any]] = [
                {"id": "baseline", "intervention": {}, "wfs_out": str(dest / "cf_baseline.wfs")}
            ]
            for r in valid_top[:2]:
                exp_branches.append({
                    "id": r["id"],
                    "intervention": factor_map[r["id"]]["intervention"],
                    "wfs_out": str(dest / f"cf_{r['id']}.wfs"),
                })
            pass3_batch = active_pool.fork_batch(
                snap_id,
                exp_branches,
                t_stop_s=t_stop_s,
                steady_start_s=t_start_s,
                steady_stop_s=t_stop_s,
            )
            for br in pass3_batch["branches"]:
                if br.get("ok") and br.get("wfs_out"):
                    wfs_exports[br["id"]] = br["wfs_out"]
            for r in rankings:
                if r["id"] in wfs_exports:
                    r["wfs_out"] = wfs_exports[r["id"]]

        # Minimal safe fixes: improve target metric while maintaining all safety invariants
        minimal_safe_fixes = [
            r for r in rankings
            if r.get("ok")
            and r.get("finite")
            and r.get("shoot_through", 0) == 0
            and r.get("isr_overruns", 0) == 0
            and isinstance(r.get("delta"), (int, float))
            and ((r["delta"] < 0.0) if prefer_lower else (r["delta"] > 0.0))
        ]
        minimal_safe_fixes.sort(key=lambda r: r["delta"], reverse=not prefer_lower)

        report = {
            "schema": SCHEMA,
            "netlist": str(nl),
            "target_signal": target_signal,
            "target_metric": target_metric,
            "window_s": [float(t_start_s), float(t_stop_s)],
            "t_fork_s": pref["t_fork_s"],
            "pre_cycles": int(pre_cycles),
            "f_sw_hz": float(f_sw_hz),
            "baseline_value": round(base_val, 9),
            "baseline_wfs": wfs_exports.get("baseline"),
            "rankings": rankings,
            "interactions": interactions,
            "minimal_safe_fixes": minimal_safe_fixes,
            "causal_scope": "counterfactual_hypothesis_narrowing",
            "evidence_grade": "INFERRED",
            "caveat": (
                "Deterministic simulation counterfactuals narrow candidate mechanisms inside the model; "
                "they do not prove hardware root cause without matched bench measurement."
            ),
            "timing_ms": {
                "prefix_ms": pref.get("prefix_ms"),
                "pass1_batch_ms": pass1_batch.get("wall_ms"),
            },
        }
        if dest is not None:
            (dest / "counterfactual_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return report
    finally:
        if own_pool:
            active_pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS counterfactual causal ablation lab")
    parser.add_argument("netlist")
    parser.add_argument("--t-start", type=float, required=True)
    parser.add_argument("--t-stop", type=float, required=True)
    parser.add_argument("--signal", required=True)
    parser.add_argument("--metric", default="p2p")
    parser.add_argument("--pre-cycles", type=int, default=10)
    parser.add_argument("--f-sw", type=float, default=100e3)
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)
    rep = run_counterfactual_ablation(
        args.netlist, args.t_start, args.t_stop, args.signal, args.metric,
        pre_cycles=args.pre_cycles, f_sw_hz=args.f_sw, out_dir=args.out_dir,
    )
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
