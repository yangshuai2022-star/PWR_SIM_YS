"""Two-Tier System SIL Handoff: Tier 1 Average System SIL -> Tier 2 Switching + DSP Peripheral SIL."""

from __future__ import annotations

import html
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import project as proj
import run_life as life

HERE = Path(__file__).resolve().parent
ROOT = proj.ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.analyze_wfs import _load_wfs  # noqa: E402
from tools.diagnose_run import _trace  # noqa: E402
from tools.c_toolchain import compile_open_shell_exe  # noqa: E402

RUNNER_C = HERE / "handoff" / "tier2_periph_runner.c"
MODEL_SCOPE = "固定母线同步 Buck 与本地 PI，仅比较局部开关和保护行为，未恢复原固件积分或 PWM 相位。"


def _core_library() -> Path:
    env_dir = os.environ.get("SIM_LIB_DIR")
    if env_dir:
        base = Path(env_dir)
        if not base.is_absolute():
            base = ROOT / base
    else:
        base = ROOT / "build_cmake" / "lib"
    name = {"darwin": "libsim_ys_core.dylib", "win32": "sim_ys_core.dll"}.get(sys.platform, "libsim_ys_core.so")
    lib = base / name
    if not lib.is_file():
        raise FileNotFoundError(f"Missing SIM_YS core library at {lib}")
    return lib


def extract_snapshot(
    run_dir: Path,
    case_id: str,
    *,
    trigger_ns: int | None = None,
    pre_ms: float = 0.5,
    post_ms: float = 2.0,
) -> dict[str, Any]:
    """Extract a deterministic pre-window state snapshot + local stimuli from a Tier 1 run."""
    run_dir = run_dir.resolve()
    results_doc = proj.read(run_dir / "results.json")
    model = results_doc["model"]
    if model not in ("pfc_dab", "buck"):
        raise ValueError(f"Tier 2 handoff currently supports pfc_dab and buck, got {model!r}")
    if case_id not in results_doc["results"]:
        raise ValueError(f"case_id {case_id!r} not found in {run_dir / 'results.json'}")
    case_res = results_doc["results"][case_id]
    trace_dir = run_dir / case_id
    rows = list(life.read(trace_dir))
    if not rows:
        raise ValueError(f"empty trace for {case_id}")

    if case_res.get("trace_sha256") and proj.digest(trace_dir / "trace.csv") != case_res["trace_sha256"]:
        raise ValueError("Tier 1 trace changed after the run")

    if trigger_ns is None:
        dev = case_res.get("first_deviation")
        if dev and dev.get("ns") is not None:
            trigger_ns = int(round(float(dev["ns"])))
        else:
            ev_row = next((r for r in rows if r["event"] in ("trip", "oc", "vac", "drop", "load")), None)
            if ev_row is not None:
                trigger_ns = int(round(float(ev_row["ns"])))
            else:
                trigger_ns = int(round(float(rows[-1]["ns"]) / 2.0))

    pre_ns = int(round(pre_ms * 1_000_000))
    post_ns = int(round(post_ms * 1_000_000))
    if pre_ns <= 0 or post_ns <= 0 or (pre_ns + post_ns) > 20_000_000:
        raise ValueError("handoff window (pre_ms + post_ms) must be in (0, 20] ms")
    if not rows[0]["ns"] <= trigger_ns <= rows[-1]["ns"]:
        raise ValueError("trigger outside Tier 1 trace")
    t_start_ns = max(0, trigger_ns - pre_ns)
    t_end_ns = min(int(rows[-1]["ns"]), trigger_ns + post_ns)
    window_ns = t_end_ns - t_start_ns
    if window_ns <= 0:
        raise ValueError("empty Tier 1 window")

    # Use the state before any input at the left boundary. Trace rows can be sparse.
    pre_row = next((r for r in reversed(rows) if r["ns"] < t_start_ns), rows[0])
    win_rows = [r for r in rows if t_start_ns <= r["ns"] <= t_end_ns]
    if not win_rows:
        raise ValueError("no Tier 1 observations in the handoff window")
    if win_rows[0]["ns"] == t_start_ns and win_rows[0]["event"] not in (
        "trip", "clear", "pin", "load", "request", "vac", "reset", "link"
    ):
        pre_row = win_rows[0]

    v_bus0 = float(pre_row["bus_v"])
    v_out0 = float(pre_row["output_v"])
    v_ref = float(pre_row["reference_v"])
    load_ohm = float(pre_row["load_ohm"])
    if not all(math.isfinite(v) for v in (v_bus0, v_out0, v_ref, load_ohm)) or load_ohm <= 0:
        raise ValueError("invalid Tier 1 operating point")
    if model == "pfc_dab":
        init_enabled = int(pre_row["dab_gate"])
        i_l0 = v_out0 / load_ohm
    else:
        init_enabled = int(pre_row["permit"] and not pre_row["latched"] and not pre_row["pin"])
        i_l0 = float(pre_row["current_a"])
    init_duty = min(0.95, max(0.0, v_ref / v_bus0)) if init_enabled and v_bus0 > 0 else 0.0

    # Both runners log every external input, including coincident edges, in execution order.
    stimuli = []
    unsupported = set()
    if pre_row["pin"]:
        stimuli.append({"t_ns": 0, "kind": 0, "name": "pin", "value": 1.0})
    for row in win_rows:
        event = row["event"]
        if event in ("vac", "reset", "link", "drop", "request"):
            unsupported.add(event)
        elif event in ("trip", "clear", "pin", "load"):
            key = "load_ohm" if event == "load" else "pin"
            stimuli.append({"t_ns": int(round(row["ns"])) - t_start_ns,
                            "kind": int(key == "load_ohm"), "name": key, "value": row[key]})

    reasons = [f"unsupported input: {name}" for name in sorted(unsupported)]
    if case_res["status"] not in ("PASS", "FAIL"):
        reasons.append("Tier 1 did not complete")
    if len(stimuli) > 16:
        reasons.append("more than 16 stimulus edges")
    if pre_row["latched"] or pre_row["pin"]:
        reasons.append("fault active before window")
    if not init_enabled or v_bus0 <= 0 or v_ref <= 0:
        reasons.append("no active switching operating point")
    tier1_saw_pin = any(r["pin"] for r in win_rows)
    if not tier1_saw_pin and any(r["reference_v"] != v_ref for r in win_rows):
        reasons.append("reference changes outside the local PI model")
    end_row = win_rows[-1]
    t1_out_vals = [float(r["output_v"]) for r in win_rows]

    return {
        "schema": "handoff_snapshot.v1",
        "tier1_model": model,
        "tier1_case_id": case_id,
        "tier1_status": case_res["status"],
        "tier1_trace_sha256": case_res.get("trace_sha256"),
        "tier1_binary_sha256": results_doc.get("build", {}).get("binary_sha256"),
        "trigger_ns": trigger_ns,
        "t_start_ns": t_start_ns,
        "t_end_ns": t_end_ns,
        "window_ns": window_ns,
        "initial_state": {
            "v_bus0": v_bus0,
            "v_out0": v_out0,
            "i_l0": i_l0,
            "v_ref": v_ref,
            "load_ohm": load_ohm,
            "init_duty": init_duty,
            "init_enabled": init_enabled,
            "source_ns": pre_row["ns"],
            "i_l0_source": "load_estimate" if model == "pfc_dab" else "current_a",
            "ctrl_i": pre_row["ctrl_i"] if "ctrl_i" in case_res.get("observed_internal_fields", []) else None,
        },
        "stimuli": stimuli,
        "comparison_blockers": reasons,
        "tier1_window": {
            "saw_pin": tier1_saw_pin,
            "end_latched": int(end_row["latched"]),
            "end_gate": int(end_row["gate"]),
            "v_out_min_v": min(t1_out_vals),
            "v_out_max_v": max(t1_out_vals),
            "errors": case_res.get("errors", []),
        },
    }


def _compile_tier2(build_dir: Path) -> Path:
    core_lib = _core_library()
    srcs = [
        RUNNER_C,
        ROOT / "core" / "config" / "sim_json.c",
        ROOT / "devices" / "power" / "mosfet_switch.c",
        ROOT / "devices" / "power" / "diode_pwl.c",
        *sorted((ROOT / "peripherals").glob("*.c")),
    ]
    incs = [ROOT / "include", ROOT / "peripherals", ROOT / "core" / "config", ROOT / "devices" / "power"]
    exe_name = "tier2_periph_runner.exe" if os.name == "nt" else "tier2_periph_runner"
    return compile_open_shell_exe(
        srcs,
        build_dir / exe_name,
        include_dirs=incs,
        libraries=[core_lib],
        rpath_dirs=[core_lib.parent],
    )


def _compute_verdict(snap: dict[str, Any], tier2: dict[str, Any]) -> str:
    t1w = snap["tier1_window"]
    if snap.get("comparison_blockers") or bool(t1w["saw_pin"]) != bool(tier2["saw_pin_high"]):
        return "INCONCLUSIVE"
    if tier2["tz_ost_latched"]:
        if not tier2["cmp_pin_tripped"] or tier2["cmp_ocp_tripped"]:
            return "INCONCLUSIVE"
        if not t1w["end_latched"]:
            return "DIVERGENCE_HW_LATCHED_SW_MISSED"
        return "AGREE_TRIPPED" if not t1w["end_gate"] else "INCONCLUSIVE"
    if t1w["saw_pin"] and not tier2["cmp_pin_tripped"]:
        return "DIVERGENCE_PULSE_FILTERED"
    if t1w["end_latched"]:
        return "DIVERGENCE_SW_LATCHED_HW_MISSED"
    if snap["tier1_status"] != "PASS" or tier2["cmp_pin_tripped"]:
        return "INCONCLUSIVE"
    if abs(tier2["v_out_max_v"] - t1w["v_out_max_v"]) > 5.0:
        return "DIVERGENCE_STRESS_DELTA"
    return "AGREE_NOMINAL"


def run_handoff(
    run_dir: Path,
    case_id: str,
    out_dir: Path,
    *,
    trigger_ns: int | None = None,
    pre_ms: float = 0.5,
    post_ms: float = 2.0,
    f_sw_hz: float = 50_000.0,
    deadband_ns: float = 200.0,
    isr_exec_delay_ns: float = 5000.0,
    cmp_prop_delay_ns: float = 35.0,
    cmp_leb_ns: float = 50.0,
    cmp_threshold_a: float = 80.0,
    r_line_ohm: float = 0.05,
    l_h: float = 220e-6,
    c_out_f: float = 470e-6,
    r_esr_ohm: float = 0.02,
) -> tuple[int, dict[str, Any]]:
    run_dir = run_dir.resolve()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True)

    snap = extract_snapshot(run_dir, case_id, trigger_ns=trigger_ns, pre_ms=pre_ms, post_ms=post_ms)
    proj.save(out_dir / "handoff_snapshot.json", snap)

    report = {
        "schema": "sil_handoff.v1",
        "tier1_case_id": case_id,
        "tier1_model": snap["tier1_model"],
        "tier1_trace_sha256": snap["tier1_trace_sha256"],
        "tier1_status": snap["tier1_status"],
        "model_scope": MODEL_SCOPE,
        "comparison_blockers": snap["comparison_blockers"],
        "tier1_extrema": {key: snap["tier1_window"][key] for key in (
            "v_out_min_v", "v_out_max_v", "end_latched", "end_gate"
        )},
    }
    if snap["comparison_blockers"]:
        report.update(status="BLOCKED", verdict="INCONCLUSIVE", invariants_ok=None)
        proj.save(out_dir / "handoff_report.json", report)
        reason = ", ".join(snap["comparison_blockers"])
        (out_dir / "handoff_report.html").write_text(
            f'<!doctype html><meta charset="utf-8"><title>SIM YS · {html.escape(case_id)}</title>'
            f'<h1>{html.escape(case_id)} · INCONCLUSIVE</h1><p>{MODEL_SCOPE}</p>'
            f'<p>未运行第二层。{html.escape(reason)}</p>', encoding="utf8")
        print("BLOCKED", reason, file=sys.stderr)
        return 2, report

    init = snap["initial_state"]
    wfs_path = out_dir / "handoff.wfs"
    stims = snap["stimuli"]
    payload_lines = [
        f"{snap['window_ns'] * 1e-9:.12g} {init['v_bus0']:.9g} {init['v_out0']:.9g} "
        f"{init['i_l0']:.9g} {init['v_ref']:.9g} {init['load_ohm']:.9g} "
        f"{r_line_ohm:.9g} {l_h:.9g} {c_out_f:.9g} {r_esr_ohm:.9g}",
        f"{f_sw_hz:.9g} {deadband_ns:.9g} {isr_exec_delay_ns:.9g} "
        f"{cmp_prop_delay_ns:.9g} {cmp_leb_ns:.9g} {cmp_threshold_a:.9g} "
        f"{init['init_duty']:.9g} {int(init['init_enabled'])}",
        str(wfs_path),
        str(len(stims)),
        *[f"{s['t_ns'] * 1e-9:.12g} {int(s['kind'])} {s['value']:.9g}" for s in stims],
    ]

    with tempfile.TemporaryDirectory() as tmp:
        exe = _compile_tier2(Path(tmp))
        proc = subprocess.run(
            [str(exe)],
            input="\n".join(payload_lines) + "\n",
            text=True,
            capture_output=True,
            check=True,
            timeout=60,
        )
    tier2 = json.loads(proc.stdout.strip())
    proj.save(out_dir / "tier2_summary.json", tier2)

    # Verify the .wfs archive is readable by SIM_YS's own WFS reader.
    manifest, axes, data = _load_wfs(wfs_path)
    wfs_trace = _trace(wfs_path, manifest)

    verdict = _compute_verdict(snap, tier2)
    invariants_ok = (
        tier2["shoot_through_samples"] == 0
        and tier2["adc_int_overruns"] == 0
        and len(axes) > 0
        and "v_out" in data
    )

    if verdict == "INCONCLUSIVE":
        report["comparison_blockers"].append("unmatched input, trip source or Tier 1 failure")
    status = "BLOCKED" if verdict == "INCONCLUSIVE" else (
        "PASS" if invariants_ok and verdict.startswith("AGREE_") and snap["tier1_status"] == "PASS" else "FAIL"
    )
    report.update({
        "status": status,
        "verdict": verdict,
        "invariants_ok": invariants_ok,
        "hardware_tz_ost_latched": bool(tier2["tz_ost_latched"]),
        "cmp_pin_tripped": bool(tier2["cmp_pin_tripped"]),
        "cmp_ocp_tripped": bool(tier2["cmp_ocp_tripped"]),
        "shoot_through_samples": int(tier2["shoot_through_samples"]),
        "adc_overruns": int(tier2["adc_int_overruns"]),
        "saw_pin_high": tier2["saw_pin_high"],
        "tier2_extrema": {
            "v_out_min_v": tier2["v_out_min_v"],
            "v_out_max_v": tier2["v_out_max_v"],
            "i_l_peak_a": tier2["i_l_peak_a"],
            "red_min_ns": tier2["red_min_ns"],
            "fed_min_ns": tier2["fed_min_ns"],
            "tz_ost_t_s": tier2["tz_ost_t_s"],
        },
        "solver_health": tier2["solver"],
        "wfs_signals": [s["id"] for s in manifest.get("signals", [])],
        "wfs_events_count": len(wfs_trace.get("events", [])),
        "peripheral_params": {
            "f_sw_hz": f_sw_hz,
            "deadband_ns": deadband_ns,
            "isr_exec_delay_ns": isr_exec_delay_ns,
            "cmp_prop_delay_ns": cmp_prop_delay_ns,
            "cmp_leb_ns": cmp_leb_ns,
            "cmp_threshold_a": cmp_threshold_a,
        },
    })
    proj.save(out_dir / "handoff_report.json", report)

    html_doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>SIM YS · Two-Tier Handoff 报告 ({html.escape(case_id)})</title>
<style>body{{font:14px/1.6 system-ui,sans-serif;max-width:980px;margin:24px auto;padding:0 16px;color:#14232d}}
.card{{background:#f7fafb;border:1px solid #dce6eb;border-radius:8px;padding:12px 16px;margin:12px 0}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #d5e0e6;padding:6px 10px;text-align:left}}
th{{background:#f2f6f8}}</style></head>
<body><h1>SIM YS · 平均模型 → 开关+外设接力复核 (Two-Tier Handoff)</h1>
<p>{MODEL_SCOPE}</p><p>对照结果 <b>{status}</b> · Tier 1 {html.escape(snap["tier1_status"])}</p>
<div class="card"><b>Case</b>: {html.escape(case_id)} · <b>裁决</b>: <code>{html.escape(verdict)}</code> ·
<b>直通</b>: {report['shoot_through_samples']} · <b>ADC Overrun</b>: {report['adc_overruns']}</div>
<table><thead><tr><th>层级</th><th>Vout Min/Max (V)</th><th>峰值电流 (A)</th><th>硬件/软件锁存</th></tr></thead>
<tbody>
<tr><td>Tier 1 平均模型</td><td>{report['tier1_extrema']['v_out_min_v']:.3f} / {report['tier1_extrema']['v_out_max_v']:.3f}</td><td>—</td><td>latched={report['tier1_extrema']['end_latched']}</td></tr>
<tr><td>Tier 2 开关+外设 (TR-BDF2)</td><td>{report['tier2_extrema']['v_out_min_v']:.3f} / {report['tier2_extrema']['v_out_max_v']:.3f}</td><td>{report['tier2_extrema']['i_l_peak_a']:.3f}</td><td>TZ_OST={report['hardware_tz_ost_latched']} (CMP0={report['cmp_pin_tripped']})</td></tr>
</tbody></table>
<p><small>波形档案: handoff.wfs · 可用 sim-ys scope 打开</small></p></body></html>"""
    (out_dir / "handoff_report.html").write_text(html_doc, encoding="utf8")
    return (2 if status == "BLOCKED" else 0 if invariants_ok else 1), report
