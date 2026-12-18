#!/usr/bin/env python3
"""Parallel MNA Corner Sweep Matrix (Vin x Load x L/C tolerance -> traffic-light table + offline HTML report)."""

from __future__ import annotations

import argparse
import copy
from html import escape
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _find_runner() -> Path:
    exe = "mna_netlist_runner.exe" if os.name == "nt" else "mna_netlist_runner"
    for cand in (
        ROOT / "build_cmake" / "bin" / exe,
        ROOT / "bin" / exe,
        ROOT / "build" / exe,
    ):
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        "mna_netlist_runner not found; run 'cmake --build build_cmake --target mna_netlist_runner'"
    )


def _parse_floats(raw: str | None) -> list[float] | None:
    if not raw:
        return None
    vals: list[float] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        v = float(tok)
        if v <= 0:
            raise ValueError(f"Sweep values must be positive, got {tok!r}")
        vals.append(v)
    return vals or None


def _resolve_netlist(target: Path) -> Path:
    p = target.expanduser().resolve()
    if p.is_dir():
        cand = p / "netlist.json"
        if cand.is_file():
            return cand
        raise FileNotFoundError(f"No netlist.json found in {p}")
    if not p.is_file():
        raise FileNotFoundError(f"Netlist not found: {p}")
    return p


def _find_vin_element(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    for el in elements:
        if el.get("type") == "vdc" and str(el.get("name", "")).lower() in ("vin", "vdc", "vbus"):
            return el
    for el in elements:
        if el.get("type") == "vdc":
            return el
    return None


def _find_load_element(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    for el in elements:
        if el.get("type") in ("resistor", "r", "resistor_step") and "load" in str(el.get("name", "")).lower():
            return el
    for el in reversed(elements):
        if el.get("type") in ("resistor", "r", "resistor_step"):
            return el
    return None


def _parse_batch_stdout(stdout: str) -> dict[str, dict[str, float]]:
    parsed: dict[str, dict[str, float]] = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        metrics: dict[str, float] = {}
        key_path = None
        for token in line.split():
            if "=" not in token:
                if key_path is None:
                    key_path = token.rstrip(":")
                continue
            k, v = token.split("=", 1)
            if k == "netlist":
                key_path = v
                continue
            try:
                metrics[k] = float(v)
            except ValueError:
                continue
        if key_path is not None and metrics:
            parsed[Path(key_path).name] = metrics
    return parsed


def _render_html(summary: dict[str, Any]) -> str:
    rows_html = []
    for c in summary["corners"]:
        cls = "pass" if c["passed"] else "fail"
        v_mean = f"{c['vout_mean']:.4g}" if c.get("vout_mean") is not None else "—"
        v_p2p = f"{c['vout_p2p']:.4g}" if c.get("vout_p2p") is not None else "—"
        reasons = "; ".join(c.get("reasons") or ()) or "OK"
        rows_html.append(
            f"<tr class='{cls}'>"
            f"<td><code>{escape(c['corner_id'])}</code></td>"
            f"<td>{c['vin_v']:.4g} V</td>"
            f"<td>{c['load_scale']:.3g}x</td>"
            f"<td>{c['l_scale']:.3g}x / {c['c_scale']:.3g}x</td>"
            f"<td>{v_mean}</td>"
            f"<td>{v_p2p}</td>"
            f"<td>{c.get('shoot_through', '—')}</td>"
            f"<td>{c.get('isr_overruns', '—')}</td>"
            f"<td><strong>{'PASS' if c['passed'] else 'FAIL'}</strong></td>"
            f"<td>{escape(reasons)}</td>"
            f"</tr>"
        )
    overall = summary["verdict"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>SIM_YS Corner Sweep — {escape(summary['name'])}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px; color: #1e293b; }}
h1 {{ margin: 0 0 8px 0; font-size: 20px; }}
.meta {{ color: #475569; margin-bottom: 16px; font-size: 13px; }}
.badge {{ padding: 2px 10px; border-radius: 10px; font-weight: 700; color: #fff; background: {'#059669' if overall == 'PASS' else '#dc2626'}; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
th, td {{ border: 1px solid #cbd5e1; padding: 6px 10px; text-align: left; }}
th {{ background: #f1f5f9; }}
tr.pass td:nth-child(9) {{ color: #059669; }}
tr.fail {{ background: #fef2f2; }}
tr.fail td:nth-child(9) {{ color: #dc2626; }}
</style></head><body>
<h1>SIM_YS Corner Sweep Matrix — {escape(summary['name'])} <span class="badge">{overall}</span></h1>
<div class="meta">Passed: {summary['passed_count']}/{summary['total_count']} · Elapsed: {summary['elapsed_s']:.2f} s · Threads: {summary['threads']} · Target Vout: {summary.get('vout_target_v') or 'n/a'} (±{summary['vout_tol_pct']}%, p2p ≤ {summary['max_p2p_pct']}%)</div>
<table><thead><tr>
<th>Corner</th><th>Vin</th><th>Load</th><th>L / C</th><th>Vout Mean (V)</th><th>Vout p2p (V)</th><th>ST</th><th>Overruns</th><th>Result</th><th>Notes</th>
</tr></thead><tbody>{''.join(rows_html)}</tbody></table>
</body></html>
"""


def run_corner_sweep(
    netlist_target: Path,
    *,
    vin_values: list[float] | None = None,
    load_scales: list[float] | None = None,
    l_scales: list[float] | None = None,
    c_scales: list[float] | None = None,
    t_stop_s: float | None = None,
    vout_tol_pct: float = 5.0,
    max_p2p_pct: float = 5.0,
    threads: int = 4,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    nl_path = _resolve_netlist(netlist_target)
    base = json.loads(nl_path.read_text(encoding="utf-8"))
    if not isinstance(base, dict) or base.get("schema") != "sim_ys.mna_netlist.v1":
        raise ValueError(f"{nl_path} is not a sim_ys.mna_netlist.v1 netlist")

    vin_el = _find_vin_element(base.get("elements", []))
    base_vin = float(vin_el["v"]) if vin_el is not None else 0.0
    if vin_values is None and load_scales is None and l_scales is None and c_scales is None:
        vin_grid = [round(base_vin * f, 4) for f in (0.9, 1.0, 1.1)] if base_vin > 0 else [0.0]
        load_grid = [0.5, 1.0, 1.25]
    else:
        vin_grid = vin_values if vin_values is not None else ([base_vin] if base_vin > 0 else [0.0])
        load_grid = load_scales if load_scales is not None else [1.0]
    l_grid = l_scales if l_scales is not None else [1.0]
    c_grid = c_scales if c_scales is not None else [1.0]

    name = str(base.get("name") or nl_path.stem)
    out = (out_dir or (ROOT / "build" / "corner_sweep" / name)).expanduser().resolve()
    corners_dir = out / "corners"
    corners_dir.mkdir(parents=True, exist_ok=True)

    ctrl = base.get("control") if isinstance(base.get("control"), dict) else None
    vout_target = float(ctrl["ref_v"]) if (ctrl and ctrl.get("kind") != "threephase_spwm_pi" and "ref_v" in ctrl) else None
    eff_t_stop = t_stop_s or float((base.get("simulation") or {}).get("t_stop_s", 0.001))

    specs: list[dict[str, Any]] = []
    manifest_lines: list[str] = []
    for idx, (vin_v, l_scale, l_tol, c_tol) in enumerate(itertools.product(vin_grid, load_grid, l_grid, c_grid), start=1):
        nl = copy.deepcopy(base)
        nl.setdefault("simulation", {})["t_stop_s"] = eff_t_stop
        v_el = _find_vin_element(nl.get("elements", []))
        if v_el is not None and vin_v > 0:
            v_el["v"] = vin_v
        r_el = _find_load_element(nl.get("elements", []))
        if r_el is not None and l_scale != 1.0:
            if r_el.get("type") == "resistor_step":
                r_el["r_init"] = round(float(r_el["r_init"]) / l_scale, 6)
                r_el["r_step"] = round(float(r_el["r_step"]) / l_scale, 6)
            else:
                r_el["r"] = round(float(r_el["r"]) / l_scale, 6)
        if l_tol != 1.0:
            for el in nl.get("elements", []):
                if el.get("type") in ("inductor", "l") and "l" in el:
                    el["l"] = float(el["l"]) * l_tol
                elif el.get("type") == "sat_inductor" and "l0" in el:
                    el["l0"] = float(el["l0"]) * l_tol
        if c_tol != 1.0:
            for el in nl.get("elements", []):
                if el.get("type") in ("capacitor", "c") and "c" in el:
                    el["c"] = float(el["c"]) * c_tol

        cid = f"c{idx:02d}_vin{vin_v:g}_ld{l_scale:g}"
        if l_tol != 1.0 or c_tol != 1.0:
            cid += f"_L{l_tol:g}_C{c_tol:g}"
        cfile = corners_dir / f"{cid}.json"
        cfile.write_text(json.dumps(nl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        manifest_lines.append(str(cfile))
        specs.append({
            "corner_id": cid,
            "file": cfile.name,
            "netlist_path": str(cfile),
            "vin_v": vin_v,
            "load_scale": l_scale,
            "l_scale": l_tol,
            "c_scale": c_tol,
        })

    manifest_path = out / "manifest.txt"
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    runner = _find_runner()
    t0 = time.perf_counter()
    proc = subprocess.run(
        [str(runner), "--batch", str(manifest_path), "--threads", str(max(1, threads)),
         "--t-stop", str(eff_t_stop),
         "--steady-start", str(eff_t_stop * 0.7), "--steady-stop", str(eff_t_stop)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    elapsed_s = time.perf_counter() - t0
    by_file = _parse_batch_stdout(proc.stdout)

    results: list[dict[str, Any]] = []
    for spec in specs:
        m = by_file.get(spec["file"])
        reasons: list[str] = []
        if not m:
            reasons.append("runner produced no metrics")
            passed = False
            row = {**spec, "passed": False, "reasons": reasons}
        else:
            finite = int(m.get("finite", 0))
            st = int(m.get("shoot_through", 0))
            ovr = int(m.get("isr_overruns", 0))
            ost = int(m.get("ost_latched", 0))
            vmean = m.get("vout_mean")
            vp2p = m.get("vout_p2p")
            if finite != 1:
                reasons.append("non-finite state")
            if st != 0:
                reasons.append(f"shoot_through={st}")
            if ovr != 0:
                reasons.append(f"isr_overruns={ovr}")
            if ost != 0:
                reasons.append(f"ost_latched={ost}")
            if vout_target is not None and vout_target > 0 and vmean is not None:
                err_pct = abs(vmean - vout_target) / vout_target * 100.0
                if err_pct > vout_tol_pct:
                    reasons.append(f"vout_err={err_pct:.2f}% > {vout_tol_pct:g}%")
            if vout_target is not None and vout_target > 0 and vp2p is not None:
                p2p_pct = vp2p / vout_target * 100.0
                if p2p_pct > max_p2p_pct:
                    reasons.append(f"vout_p2p={p2p_pct:.2f}% > {max_p2p_pct:g}%")
            passed = not reasons
            row = {
                **spec,
                "passed": passed,
                "reasons": reasons,
                "finite": finite,
                "shoot_through": st,
                "isr_overruns": ovr,
                "ost_latched": ost,
                "vout_mean": vmean,
                "vout_p2p": vp2p,
            }
        results.append(row)

    passed_count = sum(1 for r in results if r["passed"])
    summary = {
        "schema": "sim_ys.corner_sweep.v1",
        "name": name,
        "source_netlist": str(nl_path),
        "verdict": "PASS" if passed_count == len(results) and results else "FAIL",
        "passed_count": passed_count,
        "total_count": len(results),
        "elapsed_s": round(elapsed_s, 4),
        "threads": max(1, threads),
        "vout_target_v": vout_target,
        "vout_tol_pct": vout_tol_pct,
        "max_p2p_pct": max_p2p_pct,
        "out_dir": str(out),
        "corners": results,
    }
    summary_path = out / "corner_summary.json"
    html_path = out / "corner_report.html"
    summary["summary_json"] = str(summary_path)
    summary["report_html"] = str(html_path)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    html_path.write_text(_render_html(summary), encoding="utf-8")
    return summary


def _format_table(summary: dict[str, Any]) -> str:
    lines = [
        f"SIM_YS Corner Sweep: {summary['name']} -> {summary['verdict']} "
        f"({summary['passed_count']}/{summary['total_count']} passed in {summary['elapsed_s']:.2f}s, {summary['threads']} threads)",
        f"  {'Corner':<24} {'Vin':>7} {'Load':>6} {'Vout Mean':>10} {'Vout p2p':>9} {'ST':>3} {'Result':<6} Notes",
    ]
    for c in summary["corners"]:
        vm = f"{c['vout_mean']:.3f} V" if c.get("vout_mean") is not None else "n/a"
        vp = f"{c['vout_p2p']:.4f} V" if c.get("vout_p2p") is not None else "n/a"
        st = str(c.get("shoot_through", "-"))
        res = "PASS" if c["passed"] else "FAIL"
        notes = "; ".join(c.get("reasons") or ())
        lines.append(
            f"  {c['corner_id']:<24} {c['vin_v']:>6.1f}V {c['load_scale']:>5.2f}x {vm:>10} {vp:>9} {st:>3} {res:<6} {notes}"
        )
    lines.append(f"Report: {summary['report_html']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sim-ys corner", description=__doc__)
    parser.add_argument("target", type=Path, help="MNA netlist.json or project directory containing netlist.json")
    parser.add_argument("--vin", help="Comma-separated Vin values in Volts (e.g. 36,48,60)")
    parser.add_argument("--load-scale", help="Comma-separated load current multipliers (e.g. 0.5,1.0,1.25)")
    parser.add_argument("--l-scale", help="Comma-separated inductance tolerance multipliers (e.g. 0.9,1.1)")
    parser.add_argument("--c-scale", help="Comma-separated capacitance tolerance multipliers (e.g. 0.8,1.2)")
    parser.add_argument("--t-stop", type=float, help="Override simulation duration in seconds")
    parser.add_argument("--vout-tol-pct", type=float, default=5.0, help="Allowed steady Vout error %% (default: 5)")
    parser.add_argument("--max-p2p-pct", type=float, default=5.0, help="Allowed steady Vout p2p ripple %% (default: 5)")
    parser.add_argument("--threads", type=int, default=4, help="Parallel worker threads for batch runner (default: 4)")
    parser.add_argument("--out-dir", type=Path, help="Output directory for corner netlists, JSON & HTML report")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")
    args = parser.parse_args(argv)

    try:
        summary = run_corner_sweep(
            args.target,
            vin_values=_parse_floats(args.vin),
            load_scales=_parse_floats(args.load_scale),
            l_scales=_parse_floats(args.l_scale),
            c_scales=_parse_floats(args.c_scale),
            t_stop_s=args.t_stop,
            vout_tol_pct=args.vout_tol_pct,
            max_p2p_pct=args.max_p2p_pct,
            threads=args.threads,
            out_dir=args.out_dir,
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(_format_table(summary))
    return 0 if summary["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
