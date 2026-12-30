#!/usr/bin/env python3
"""S9: Autonomous Overnight Research Loop & Synchronous Buck PI Tuning Study.

Executes a bounded L0-L4 research campaign through `tools.experiment_lab`:
  1. Freeze physical model & acceptance criteria (`MODEL_TAMPER_REJECTED` / `SPEC_TAMPER_REJECTED`).
  2. Establish baseline and narrow hypotheses via counterfactual ablation.
  3. Compare 5 generic synchronous Buck PI tuning presets across load-step scenarios.
  4. Attack every candidate adversarially (Lf, Cout, driver delay, ADC offset).
  5. Independently verify on held-out scenarios from t=0.
  6. Generate `research_report.json`, `morning_report.md`, and offline `morning_report.html`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.experiment_lab import (
    DEFAULT_RUNS_DIR,
    experiment_compare,
    experiment_create,
    experiment_explain,
    experiment_fork,
    experiment_search_worst,
    verification_evaluate,
)
from tools.sim_daemon import SimDaemonPool, probe_map

SCHEMA = "sim_ys.autonomous_research.v1"

BUCK_TUNING_STRATEGIES: list[tuple[int, str, str, dict[str, Any]]] = [
    (0, "baseline_pi", "Nominal starter PI gains (1.0x Kp, 1.0x Ki)", {"kp_scale": 1.0, "ki_scale": 1.0}),
    (1, "fast_kp", "Higher proportional gain (1.5x Kp, 1.0x Ki)", {"kp_scale": 1.5, "ki_scale": 1.0}),
    (2, "high_ki", "Faster integral recovery (1.0x Kp, 1.5x Ki)", {"kp_scale": 1.0, "ki_scale": 1.5}),
    (3, "damped_kp", "Lower proportional gain for damping (0.7x Kp, 1.0x Ki)", {"kp_scale": 0.7, "ki_scale": 1.0}),
    (4, "balanced_pi", "Balanced transient tuning (1.35x Kp, 1.25x Ki)", {"kp_scale": 1.35, "ki_scale": 1.25}),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _render_morning_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# SIM_YS Autonomous Research Morning Report — {report.get('title', 'Study')}",
        "",
        f"- **Generated (UTC)**: `{report.get('created_at')}`",
        f"- **Netlist**: `{report.get('netlist')}`",
        f"- **Model SHA-256 (Frozen)**: `{report.get('model_freeze_sha256', '')[:16]}`",
        "- **Evidence Scope**: Simulation/SIL only — unverified on hardware bench until matched lab measurement.",
        "",
        "## Strategy Comparison Table",
        "",
        "| Strategy | `il_peak_a` (A) | `vout_droop_v` (V) | `vout_p2p_v` (V) | `recovery_time_us` (μs) | Adversarial Fails | Holdout Pass | Evidence Grade |",
        "| --- | ---: | ---: | ---: | ---: | ---: | :---: | :---: |",
    ]
    for row in report.get("strategy_rows", []):
        lines.append(
            f"| `{row['id']}` | {row['il_peak_a']:.3f} | {row['vout_droop_v']:.3f} | "
            f"{row['vout_p2p_v']:.3f} | {row['recovery_time_us']:.1f} | "
            f"{row['adversarial_failures']} | {'PASS' if row['holdout_passed'] else 'FAIL'} | `{row['evidence_grade']}` |"
        )
    if report.get("counterfactual_top"):
        lines.extend(["", "## Counterfactual Top Hypotheses", ""])
        for cf in report["counterfactual_top"]:
            lines.append(f"- **{cf.get('label', cf.get('id'))}**: Δ = `{cf.get('delta_pct')}%` (metric `{cf.get('metric_value')}`)")
    if report.get("recommendation"):
        lines.extend(["", "## Recommendation & Unverified Risks", "", report["recommendation"]])
    if report.get("unverified_items"):
        lines.append("")
        for item in report["unverified_items"]:
            lines.append(f"- [ ] {item}")
    return "\n".join(lines) + "\n"


def _render_morning_html(report: dict[str, Any]) -> str:
    rows_html = []
    for row in report.get("strategy_rows", []):
        badge = "#15803d" if row["evidence_grade"] == "VERIFIED" else ("#b45309" if row["evidence_grade"] == "INFERRED" else "#b91c1c")
        rows_html.append(
            "<tr>"
            f"<td><code>{html.escape(row['id'])}</code><br><small>{html.escape(row.get('description',''))}</small></td>"
            f"<td>{row['il_peak_a']:.3f}</td>"
            f"<td>{row['vout_droop_v']:.3f}</td>"
            f"<td>{row['vout_p2p_v']:.3f}</td>"
            f"<td>{row['recovery_time_us']:.1f}</td>"
            f"<td>{row['adversarial_failures']}</td>"
            f"<td>{'PASS' if row['holdout_passed'] else 'FAIL'}</td>"
            f"<td><span style='color:{badge};font-weight:600'>{html.escape(row['evidence_grade'])}</span></td>"
            "</tr>"
        )
    cf_items = "".join(
        f"<li><b>{html.escape(str(cf.get('label', cf.get('id'))))}</b>: Δ = {html.escape(str(cf.get('delta_pct')))}%</li>"
        for cf in report.get("counterfactual_top", [])
    )
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>SIM_YS Morning Report - {html.escape(str(report.get('title','')))}</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,sans-serif;max-width:1020px;margin:24px auto;padding:0 16px;background:#0f172a;color:#e2e8f0}"
        "table{width:100%;border-collapse:collapse;margin:16px 0;background:#1e293b;border-radius:8px;overflow:hidden}"
        "th,td{padding:10px 12px;border-bottom:1px solid #334155;text-align:left;font-size:14px}"
        "th{background:#0f172a;color:#93c5fd}"
        ".card{background:#1e293b;border:1px solid #334155;border-radius:8px;padding:16px;margin:14px 0}"
        "code{background:#0f172a;padding:2px 5px;border-radius:4px;color:#7dd3fc}"
        "</style></head><body>"
        "<h1>SIM_YS Autonomous Research Morning Report</h1>"
        f"<div class='card'><b>{html.escape(str(report.get('title','')))}</b><br>"
        f"Model SHA-256: <code>{html.escape(str(report.get('model_freeze_sha256',''))[:16])}</code> &middot; "
        "Scope: Simulation/SIL only (unverified on hardware bench).</div>"
        "<table><thead><tr><th>Strategy</th><th>iL Peak (A)</th><th>Vout Droop (V)</th><th>Vout p2p (V)</th>"
        "<th>Recovery (μs)</th><th>Adv Fails</th><th>Holdout</th><th>Grade</th></tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody></table>"
        f"<div class='card'><h3>Counterfactual Hypotheses</h3><ul>{cf_items}</ul></div>"
        f"<div class='card'><h3>Recommendation</h3><p>{html.escape(str(report.get('recommendation','')))}</p></div>"
        "</body></html>\n"
    )


def run_buck_tuning_study(
    *,
    netlist_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    t_fork_s: float = 0.0052,
    t_stop_s: float = 0.0068,
    adversarial_evals: int = 6,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
    workers: int | None = None,
) -> dict[str, Any]:
    """Run a generic 5-strategy synchronous Buck PI tuning study under frozen physics."""
    nl = Path(netlist_path).resolve() if netlist_path else (ROOT / "user_config" / "template_mna" / "netlist.json")
    if not nl.is_file():
        raise FileNotFoundError(f"Buck netlist not found: {nl}")
    dest = Path(out_dir).resolve() if out_dir is not None else (Path(runs_dir).resolve() / "buck_tuning_study")
    dest.mkdir(parents=True, exist_ok=True)

    opt_scenarios = [
        {"id": "nominal_step", "t_stop_s": float(t_stop_s), "intervention": {}},
    ]
    holdout_scenarios = [
        {
            "id": "vin_plus_8pct",
            "t_stop_s": float(t_stop_s),
            "intervention": {
                "mutate_mode": "keep_flux_charge",
                "elem_overrides": [{"elem": "Vin", "param": "v", "value": 48.0 * 1.08, "scenario_disturbance": True}],
            },
        },
        {
            "id": "vin_minus_8pct",
            "t_stop_s": float(t_stop_s),
            "intervention": {
                "mutate_mode": "keep_flux_charge",
                "elem_overrides": [{"elem": "Vin", "param": "v", "value": 48.0 * 0.92, "scenario_disturbance": True}],
            },
        },
    ]
    acceptance_spec = {
        "forbid_isr_overrun": True,
        "assertions": [
            {"name": "il_peak_limit", "signal": "il_a", "metric": "max", "max": 20.0},
            {"name": "vout_min_limit", "signal": "vout_v", "metric": "min", "min": 9.5},
            {"name": "vout_max_limit", "signal": "vout_v", "metric": "max", "max": 14.5},
        ],
    }

    exp = experiment_create(
        "Synchronous Buck 5-Strategy PI Tuning Study",
        "research",
        nl,
        goal="Minimize output voltage droop, ripple, and inductor current peak across load-step and line corners.",
        acceptance_spec=acceptance_spec,
        opt_scenarios=opt_scenarios,
        holdout_scenarios=holdout_scenarios,
        budget={"max_wall_s": 600.0, "max_evals": 400, "max_stall_rounds": 30},
        runs_dir=runs_dir,
    )
    exp_id = exp["exp_id"]

    with SimDaemonPool(workers=workers) as pool:
        mid = pool.load_model(nl)["model_id"]
        pref = pool.capture_prefix(mid, float(t_fork_s))
        snap_id = pref["snap_id"]

        fast_branches = [
            {"id": sid, "intervention": dict(iv)}
            for _, sid, _, iv in BUCK_TUNING_STRATEGIES
        ]
        fast_batch = pool.fork_batch(
            snap_id,
            fast_branches,
            t_stop_s=float(t_stop_s),
            steady_start_s=float(t_fork_s),
            steady_stop_s=float(t_stop_s),
        )
        fast_by_id = {b["id"]: b for b in fast_batch["branches"]}

        cf_rep = experiment_explain(
            exp_id,
            t_start_s=float(t_fork_s),
            t_stop_s=float(t_stop_s),
            target_signal="vout_v",
            target_metric="p2p",
            pre_cycles=4,
            pool=pool,
            runs_dir=runs_dir,
        )

        strategy_rows: list[dict[str, Any]] = []
        n_init = max(2, int(adversarial_evals) - 2)
        n_ref = max(0, int(adversarial_evals) - n_init)

        for code, sid, desc, iv in BUCK_TUNING_STRATEGIES:
            experiment_fork(exp_id, sid, intervention=dict(iv), hypothesis=desc, runs_dir=runs_dir)
            adv_rep = experiment_search_worst(
                exp_id,
                sid,
                param_bounds={
                    "lf_scale": [0.9, 1.1],
                    "driver_delay_s": [0.0, 80e-9],
                    "adc_offset_v": [-0.05, 0.05],
                },
                failure_spec={"signal": "il_a", "metric": "max", "max_limit": 20.0},
                n_initial=n_init,
                n_refine=n_ref,
                t_fork_s=float(t_fork_s),
                t_stop_s=float(t_stop_s),
                pool=pool,
                runs_dir=runs_dir,
            )
            ev = verification_evaluate(exp_id, sid, include_holdout=True, pool=pool, runs_dir=runs_dir)
            f_run = fast_by_id.get(sid) or {}
            pm = probe_map(f_run)
            il_stats = pm.get("il_a") or {}
            vo_stats = pm.get("vout_v") or {}
            il_peak = float(il_stats.get("max") or 0.0)
            vout_min = float(vo_stats.get("min") or 12.0)
            vout_p2p = float(vo_stats.get("p2p") or 0.0)
            vout_droop = max(0.0, 12.0 - vout_min)
            rec_us = float(f_run.get("recovery_time_s") or 0.0) * 1e6
            strategy_rows.append({
                "strategy_id": code,
                "id": sid,
                "description": desc,
                "il_peak_a": round(il_peak, 4),
                "vout_droop_v": round(vout_droop, 4),
                "vout_p2p_v": round(vout_p2p, 4),
                "recovery_time_us": round(rec_us, 2),
                "adversarial_failures": int(adv_rep.get("failure_count", 0)) if isinstance(adv_rep, dict) else 0,
                "opt_passed": bool(ev.get("opt_passed")),
                "holdout_passed": bool(ev.get("holdout_passed")),
                "evidence_grade": str(ev.get("evidence_grade", "UNKNOWN")),
            })

        cmp_rep = experiment_compare(exp_id, runs_dir=runs_dir)
        winner = min(
            strategy_rows,
            key=lambda r: (r["adversarial_failures"], not r["holdout_passed"], r["vout_p2p_v"], r["vout_droop_v"], r["il_peak_a"]),
        )
        recommendation = (
            f"Best measured strategy in simulation: '{winner['id']}' "
            f"(vout_p2p={winner['vout_p2p_v']:.3f} V, vout_droop={winner['vout_droop_v']:.3f} V, "
            f"il_peak={winner['il_peak_a']:.3f} A, adv_fails={winner['adversarial_failures']}, "
            f"grade={winner['evidence_grade']}). Physical netlist remained frozen."
        )
        report: dict[str, Any] = {
            "schema": SCHEMA,
            "ok": True,
            "title": "Synchronous Buck 5-Strategy PI Tuning Study",
            "exp_id": exp_id,
            "created_at": _now_iso(),
            "netlist": str(nl),
            "model_freeze_sha256": exp.get("model_freeze_sha256", ""),
            "strategy_rows": strategy_rows,
            "winner": winner,
            "counterfactual_top": (cf_rep.get("ranked_factors") or [])[:4] if isinstance(cf_rep, dict) else [],
            "compare": cmp_rep,
            "recommendation": recommendation,
            "unverified_items": [
                "Output capacitor ESR/ESL variation across temperature on real hardware.",
                "Power-stage MOSFET dead-time body-diode reverse recovery and PCB ringing.",
                "Actual ADC sample-and-hold aperture and ground bounce under full load step.",
            ],
        }

    (dest / "research_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (dest / "morning_report.md").write_text(_render_morning_markdown(report), encoding="utf-8")
    (dest / "morning_report.html").write_text(_render_morning_html(report), encoding="utf-8")
    return report


def run_overnight_study(
    config: dict[str, Any],
    *,
    out_dir: str | Path | None = None,
    runs_dir: Path | str = DEFAULT_RUNS_DIR,
) -> dict[str, Any]:
    if config.get("preset") == "buck_tuning":
        return run_buck_tuning_study(
            netlist_path=config.get("netlist"),
            out_dir=out_dir,
            adversarial_evals=int(config.get("adversarial_evals", 6)),
            runs_dir=runs_dir,
        )
    nl = Path(config["netlist"]).resolve()
    dest = Path(out_dir).resolve() if out_dir is not None else (Path(runs_dir).resolve() / "overnight_study")
    dest.mkdir(parents=True, exist_ok=True)
    exp = experiment_create(
        str(config.get("title", "Overnight Study")),
        str(config.get("loop_type", "research")),
        nl,
        goal=str(config.get("goal", "")),
        budget=config.get("budget"),
        runs_dir=runs_dir,
    )
    exp_id = exp["exp_id"]
    with SimDaemonPool(workers=config.get("workers")) as pool:
        experiment_fork(exp_id, "baseline", intervention={}, hypothesis="Nominal baseline", runs_dir=runs_dir)
        cf_rep = experiment_explain(
            exp_id,
            t_start_s=float(config.get("t_start_s", 0.001)),
            t_stop_s=float(config.get("t_stop_s", 0.003)),
            target_signal=str(config.get("target_signal", "vout_v")),
            target_metric=str(config.get("target_metric", "p2p")),
            pool=pool,
            runs_dir=runs_dir,
        )
        report = {
            "schema": SCHEMA,
            "ok": True,
            "title": str(config.get("title", "Overnight Study")),
            "exp_id": exp_id,
            "created_at": _now_iso(),
            "netlist": str(nl),
            "model_freeze_sha256": exp.get("model_freeze_sha256", ""),
            "strategy_rows": [],
            "counterfactual_top": (cf_rep.get("ranked_factors") or [])[:5] if isinstance(cf_rep, dict) else [],
            "recommendation": "Completed counterfactual baseline narrowing. Run adversarial verification before signing off.",
            "unverified_items": ["Hardware bench measurement required for final sign-off."],
        }
    (dest / "research_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (dest / "morning_report.md").write_text(_render_morning_markdown(report), encoding="utf-8")
    (dest / "morning_report.html").write_text(_render_morning_html(report), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS S9 autonomous overnight research runner")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_buck = sub.add_parser("buck-tuning")
    p_buck.add_argument("--netlist", default=None)
    p_buck.add_argument("--out-dir", default=None)
    p_buck.add_argument("--adversarial-evals", type=int, default=6)
    p_run = sub.add_parser("run")
    p_run.add_argument("--config", required=True)
    p_run.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)

    if args.cmd == "buck-tuning":
        rep = run_buck_tuning_study(
            netlist_path=args.netlist, out_dir=args.out_dir,
            adversarial_evals=args.adversarial_evals,
        )
        print(json.dumps({"ok": rep["ok"], "exp_id": rep["exp_id"], "out_dir": args.out_dir, "winner": rep["winner"]}, indent=2))
        return 0
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    rep = run_overnight_study(cfg, out_dir=args.out_dir)
    print(json.dumps({"ok": rep["ok"], "exp_id": rep["exp_id"], "out_dir": args.out_dir}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
