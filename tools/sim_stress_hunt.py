#!/usr/bin/env python3
"""SIM_YS AFE Non-Ideal Boundary Stress-Hunt Scanner (M5).

Sweeps parameterized corner grids across three mixed-signal IC non-idealities:
  1. Single-pin MUX switching charge-injection glitch & settling blind zone
  2. High-speed comparator LEB + edge jitter + narrow-pulse swallowing
  3. Error amplifier (OTA) overload saturation recovery dead-time

Outputs:
  - stress_hunt_report.json (machine-readable sign-off matrix + exact CLI replays)
  - stress_hunt_report.html (self-contained engineering sign-off report)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _default_runner() -> Path:
    exe = "afe_stress_hunt_runner.exe" if os.name == "nt" else "afe_stress_hunt_runner"
    return ROOT / "build_cmake" / "bin" / exe


def _parse_float_list(raw: str) -> list[float]:
    return [float(tok.strip()) for tok in raw.split(",") if tok.strip()]


def _classify_corner(row: dict[str, Any]) -> str:
    flags: list[str] = []
    if row["mux"]["false_trip"]:
        flags.append("MUX_FALSE_TRIP")
    if row["leb"]["missed_prot"]:
        flags.append("LEB_MISSED_PROT")
    if row["ota"]["uvp_trip"]:
        flags.append("OTA_UVP_DROP")
    if not flags and row["mux"]["chatter_edges"] > 0:
        flags.append("MUX_CHATTER")
    return "PASS" if not flags else "+".join(flags)


def _find_boundary(
    rows: list[dict[str, Any]],
    param_key: str,
    fail_pred,
) -> dict[str, Any]:
    vals = sorted({r["params"][param_key] for r in rows})
    last_safe = None
    first_fail = None
    for v in vals:
        subset = [r for r in rows if r["params"][param_key] == v]
        if any(fail_pred(r) for r in subset):
            if first_fail is None:
                first_fail = v
        else:
            last_safe = v
    return {
        "parameter": param_key,
        "swept_values": vals,
        "last_all_safe": last_safe,
        "first_failure": first_fail,
    }


def _render_html(report: dict[str, Any]) -> str:
    s = report["summary"]
    rows = report["corners"]
    boundaries = report["boundaries"]

    boundary_rows = []
    for name, b in boundaries.items():
        boundary_rows.append(
            "<tr>"
            f"<td><strong>{html.escape(name)}</strong></td>"
            f"<td><code>{html.escape(b['parameter'])}</code></td>"
            f"<td>{html.escape(str(b['last_all_safe']))}</td>"
            f"<td>{html.escape(str(b['first_failure']))}</td>"
            f"<td>{html.escape(', '.join(str(v) for v in b['swept_values']))}</td>"
            "</tr>"
        )

    corner_rows = []
    for idx, r in enumerate(rows):
        p = r["params"]
        verdict = r["verdict"]
        cls = "pass" if verdict == "PASS" else ("warn" if verdict == "MUX_CHATTER" else "fail")
        corner_rows.append(
            f"<tr class='{cls}'>"
            f"<td>#{idx:03d}</td>"
            f"<td><span class='badge {cls}'>{html.escape(verdict)}</span></td>"
            f"<td>{p['mux_glitch_v']:.2f} V / {p['mux_settle_ns']:.0f} ns</td>"
            f"<td>{r['mux']['chatter_edges']} / {r['mux']['min_vpin_v']:.2f} V</td>"
            f"<td>{p['leb_ns']:.0f} ns / {p['min_pw_ns']:.0f} ns</td>"
            f"<td>{r['leb']['trip_latency_ns']:.0f} ns (swallow={r['leb']['leb_swallowed']}+{r['leb']['narrow_swallowed']})</td>"
            f"<td>{p['ota_rec_ns']:.0f} ns</td>"
            f"<td>{r['ota']['vout_min_v']:.2f} V (dead={r['ota']['deadtime_us']:.2f} us)</td>"
            f"<td><code>{html.escape(r['replay_cmd'])}</code></td>"
            "</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>SIM_YS AFE 非理想边界压力签核表</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px; color: #1f2937; background: #f8fafc; }}
  h1, h2 {{ color: #0f172a; }}
  .meta {{ color: #475569; font-size: 13px; margin-bottom: 18px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 24px; }}
  .kpi {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; }}
  .kpi .label {{ font-size: 12px; color: #64748b; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e2e8f0; font-size: 13px; margin-bottom: 24px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid #e2e8f0; text-align: left; vertical-align: top; }}
  th {{ background: #f1f5f9; font-weight: 600; }}
  .badge {{ display: inline-block; padding: 2px 7px; border-radius: 4px; font-weight: 600; font-size: 11px; }}
  .badge.pass {{ background: #dcfce7; color: #166534; }}
  .badge.warn {{ background: #fef9c3; color: #854d0e; }}
  .badge.fail {{ background: #fee2e2; color: #991b1b; }}
  tr.fail td {{ background: #fff5f5; }}
  code {{ font-size: 11px; background: #f1f5f9; padding: 1px 4px; border-radius: 3px; word-break: break-all; }}
</style>
</head>
<body>
  <h1>SIM_YS AFE 非理想边界压力签核表（Stress Hunt）</h1>
  <div class="meta">生成时间：{html.escape(report['generated_at_utc'])} ｜ 执行器：<code>{html.escape(report['runner'])}</code> ｜ 消抖窗口：{report['debounce_ns']:.0f} ns</div>
  <div class="kpis">
    <div class="kpi"><div class="label">扫描参数角总数</div><div class="val">{s['total_corners']}</div></div>
    <div class="kpi"><div class="label">完全通过（PASS）</div><div class="val">{s['pass_count']}</div></div>
    <div class="kpi"><div class="label">复用毛刺误触发</div><div class="val">{s['mux_false_trip_count']}</div></div>
    <div class="kpi"><div class="label">LEB 吞脉冲漏保护</div><div class="val">{s['leb_missed_prot_count']}</div></div>
    <div class="kpi"><div class="label">运放脱饱和欠压跌落</div><div class="val">{s['ota_uvp_trip_count']}</div></div>
  </div>
  <h2>一、最恶劣边界阈值汇总</h2>
  <table>
    <thead><tr><th>非理想机制</th><th>扫描参数</th><th>全安全上限</th><th>首次失守点</th><th>扫描网格</th></tr></thead>
    <tbody>{''.join(boundary_rows)}</tbody>
  </table>
  <h2>二、全参数角证据矩阵（含单条复放命令）</h2>
  <table>
    <thead><tr><th>角点</th><th>结论</th><th>MUX 毛刺/建立</th><th>抖动边沿/最低引脚压</th><th>LEB/最小脉宽</th><th>OCP 响应/吞脉冲</th><th>运放恢复延迟</th><th>最低 Vout/死区</th><th>可复放命令</th></tr></thead>
    <tbody>{''.join(corner_rows)}</tbody>
  </table>
</body>
</html>
"""


def run_stress_hunt(
    *,
    runner: Path,
    out_dir: Path,
    mux_glitches: list[float],
    mux_settles_ns: list[float],
    leb_windows_ns: list[float],
    min_pws_ns: list[float],
    ota_recs_ns: list[float],
    leb_jitter_ns: float = 15.0,
    debounce_ns: float = 150.0,
) -> dict[str, Any]:
    if not runner.is_file():
        raise FileNotFoundError(f"Runner binary not found: {runner}")
    out_dir.mkdir(parents=True, exist_ok=True)

    corners: list[dict[str, Any]] = []
    for mg, ms, leb, mpw, orec in itertools.product(
        mux_glitches, mux_settles_ns, leb_windows_ns, min_pws_ns, ota_recs_ns
    ):
        cmd = [
            str(runner),
            "--mux-glitch-v", f"{mg:g}",
            "--mux-settle-ns", f"{ms:g}",
            "--leb-ns", f"{leb:g}",
            "--leb-jitter-ns", f"{leb_jitter_ns:g}",
            "--min-pw-ns", f"{mpw:g}",
            "--ota-rec-ns", f"{orec:g}",
            "--debounce-ns", f"{debounce_ns:g}",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
        row = json.loads(proc.stdout.strip())
        row["verdict"] = _classify_corner(row)
        row["replay_cmd"] = " ".join(cmd)
        corners.append(row)

    summary = {
        "total_corners": len(corners),
        "pass_count": sum(1 for r in corners if r["verdict"] == "PASS"),
        "mux_chatter_only_count": sum(1 for r in corners if r["verdict"] == "MUX_CHATTER"),
        "mux_false_trip_count": sum(1 for r in corners if r["mux"]["false_trip"]),
        "leb_missed_prot_count": sum(1 for r in corners if r["leb"]["missed_prot"]),
        "ota_uvp_trip_count": sum(1 for r in corners if r["ota"]["uvp_trip"]),
    }

    boundaries = {
        "单引脚复用毛刺幅值": _find_boundary(corners, "mux_glitch_v", lambda r: r["mux"]["false_trip"]),
        "单引脚复用建立盲区": _find_boundary(corners, "mux_settle_ns", lambda r: r["mux"]["false_trip"]),
        "比较器 LEB 消隐窗口": _find_boundary(corners, "leb_ns", lambda r: r["leb"]["missed_prot"]),
        "比较器最小捕获脉宽": _find_boundary(corners, "min_pw_ns", lambda r: r["leb"]["missed_prot"]),
        "运放过载饱和恢复延迟": _find_boundary(corners, "ota_rec_ns", lambda r: r["ota"]["uvp_trip"]),
    }

    report = {
        "schema": "sim_ys.afe_stress_hunt.v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runner": str(runner),
        "debounce_ns": debounce_ns,
        "summary": summary,
        "boundaries": boundaries,
        "corners": corners,
    }

    json_path = out_dir / "stress_hunt_report.json"
    html_path = out_dir / "stress_hunt_report.html"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    html_path.write_text(_render_html(report), encoding="utf-8")
    report["artifacts"] = {"json": str(json_path), "html": str(html_path)}
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run SIM_YS AFE non-ideal stress-hunt corner sweep.")
    parser.add_argument("--runner", type=Path, default=_default_runner())
    parser.add_argument("--out-dir", type=Path, default=ROOT / "runs" / "afe_stress_hunt")
    parser.add_argument("--mux-glitch-v", default="0.3,0.8,1.2")
    parser.add_argument("--mux-settle-ns", default="100,300,600")
    parser.add_argument("--leb-ns", default="100,150,195")
    parser.add_argument("--min-pw-ns", default="20,45")
    parser.add_argument("--ota-rec-ns", default="500,2500,5500")
    parser.add_argument("--leb-jitter-ns", type=float, default=15.0)
    parser.add_argument("--debounce-ns", type=float, default=150.0)
    args = parser.parse_args(argv)

    report = run_stress_hunt(
        runner=args.runner,
        out_dir=args.out_dir,
        mux_glitches=_parse_float_list(args.mux_glitch_v),
        mux_settles_ns=_parse_float_list(args.mux_settle_ns),
        leb_windows_ns=_parse_float_list(args.leb_ns),
        min_pws_ns=_parse_float_list(args.min_pw_ns),
        ota_recs_ns=_parse_float_list(args.ota_rec_ns),
        leb_jitter_ns=args.leb_jitter_ns,
        debounce_ns=args.debounce_ns,
    )
    print(json.dumps({"summary": report["summary"], "boundaries": report["boundaries"],
                      "artifacts": report["artifacts"]}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
