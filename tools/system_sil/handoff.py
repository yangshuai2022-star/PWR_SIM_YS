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


def _core_library() -> Path:
    env_dir = os.environ.get("SIM_LIB_DIR")
    if env_dir:
        base = Path(env_dir)
        if not base.is_absolute():
            base = ROOT / base
    else:
        base = ROOT / "lib"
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

    cases_file = run_dir / "cases.json"
    if not cases_file.is_file():
        cases_file = run_dir / "replay_cases.json"
    cases_doc = proj.read(cases_file) if cases_file.is_file() else {}
    case_def = cases_doc.get(case_id, {})

    if trigger_ns is None:
        dev = case_res.get("first_deviation")
        if dev and dev.get("ns") is not None:
            trigger_ns = int(round(float(dev["ns"])))
        else:
            ev_row = next((r for r in rows if r["event"] in ("trip", "oc", "drop")), None)
            if ev_row is not None:
                trigger_ns = int(round(float(ev_row["ns"])))
            else:
                trigger_ns = int(round(float(rows[-1]["ns"]) / 2.0))

    pre_ns = int(round(pre_ms * 1_000_000))
    post_ns = int(round(post_ms * 1_000_000))
    if pre_ns <= 0 or post_ns <= 0 or (pre_ns + post_ns) > 20_000_000:
        raise ValueError("handoff window (pre_ms + post_ms) must be in (0, 20] ms")
    t_start_ns = max(0, trigger_ns - pre_ns)
    t_end_ns = t_start_ns + pre_ns + post_ns
    window_ns = t_end_ns - t_start_ns

    # Last row at or before t_start_ns gives exact pre-window state.
    pre_row = rows[0]
    for r in rows:
        if r["ns"] <= t_start_ns:
            pre_row = r
        else:
            break

    win_rows = [r for r in rows if t_start_ns <= r["ns"] <= t_end_ns] or [pre_row]
    v_bus0 = max(12.0, float(pre_row.get("bus_v") or 400.0))
    if model == "pfc_dab":
        v_out0 = float(pre_row.get("output_v") or 48.0)
        v_ref = float(pre_row.get("reference_v") or v_out0 or 48.0)
        load_ohm = float(pre_row.get("load_ohm") or 2.4)
        init_enabled = int(bool(pre_row.get("dab_gate", pre_row.get("gate", 1))))
    else:
        v_out0 = float(pre_row.get("output_v") or 12.0)
        v_ref = float(pre_row.get("reference_v") or v_out0 or 12.0)
        load_ohm = float(pre_row.get("load_ohm") or 2.4)
        init_enabled = int(bool(pre_row.get("gate", 1)))

    i_l0 = float(pre_row.get("current_a")) if "current_a" in pre_row else (v_out0 / max(load_ohm, 0.1))
    init_duty = min(0.92, max(0.05, (v_ref if v_ref > 1.0 else v_out0) / v_bus0))

    # Extract local stimuli inside [t_start_ns, t_end_ns] -> shifted to [0, window_ns].
    stimuli: list[dict[str, Any]] = []
    for item in case_def.get("inputs", []):
        t_ev, key, val = int(item[0]), str(item[1]), float(item[2])
        if t_start_ns <= t_ev <= t_end_ns:
            if key == "pin":
                stimuli.append({"t_ns": t_ev - t_start_ns, "kind": 0, "name": "pin", "value": val})
            elif key == "load_ohm":
                stimuli.append({"t_ns": t_ev - t_start_ns, "kind": 1, "name": "load_ohm", "value": val})
            elif key == "request":
                stimuli.append({"t_ns": t_ev - t_start_ns, "kind": 2, "name": "enable", "value": val})
    if not stimuli:
        # Fallback: reconstruct exact edge transitions from trace rows inside [t_start_ns, t_end_ns].
        prev_r = pre_row
        for r in win_rows:
            t_ev = int(round(float(r["ns"])))
            if int(r.get("pin", 0)) != int(prev_r.get("pin", 0)):
                stimuli.append({"t_ns": max(0, t_ev - t_start_ns), "kind": 0, "name": "pin", "value": float(r.get("pin", 0))})
            if float(r.get("load_ohm", load_ohm)) != float(prev_r.get("load_ohm", load_ohm)):
                stimuli.append({"t_ns": max(0, t_ev - t_start_ns), "kind": 1, "name": "load_ohm", "value": float(r["load_ohm"])})
            if int(r.get("request", init_enabled)) != int(prev_r.get("request", init_enabled)):
                stimuli.append({"t_ns": max(0, t_ev - t_start_ns), "kind": 2, "name": "enable", "value": float(r["request"])})
            prev_r = r

    # Also detect if Tier 1 had a pin=1 pulse inside the window (even if inputs came from trace).
    tier1_saw_pin = any(int(r.get("pin", 0)) == 1 for r in win_rows) or any(
        s["name"] == "pin" and s["value"] > 0.5 for s in stimuli
    )
    end_row = win_rows[-1]
    tier1_latched = int(end_row.get("latched", 0))
    tier1_gate_after = int(end_row.get("gate", 0))
    if model == "pfc_dab":
        t1_out_vals = [float(r["output_v"]) for r in win_rows]
    else:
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
            "v_ref": v_ref if v_ref > 1.0 else max(v_out0, 12.0),
            "load_ohm": load_ohm,
            "init_duty": init_duty,
            "init_enabled": init_enabled,
            "ctrl_i": float(pre_row.get("ctrl_i", 0.0)),
        },
        "stimuli": stimuli[:16],
        "tier1_window": {
            "saw_pin": tier1_saw_pin,
            "end_latched": tier1_latched,
            "end_gate": tier1_gate_after,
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
        libraries=[core_lib.with_suffix(".lib") if os.name == "nt" else core_lib],
        rpath_dirs=[core_lib.parent],
    )


def _compute_verdict(snap: dict[str, Any], tier2: dict[str, Any]) -> str:
    t1w = snap["tier1_window"]
    t1_failed = snap["tier1_status"] != "PASS"
    t2_tripped = bool(tier2["tz_ost_latched"])
    if t1w["saw_pin"] and not tier2["cmp_pin_tripped"] and not t2_tripped:
        return "DIVERGENCE_PULSE_FILTERED"
    if t1_failed and t2_tripped and t1w["end_latched"] == 0:
        return "DIVERGENCE_HW_LATCHED_SW_MISSED"
    if t1w["end_latched"] == 1 and t2_tripped:
        return "AGREE_TRIPPED"
    if abs(tier2["v_out_max_v"] - t1w["v_out_max_v"]) > 5.0 and not t2_tripped:
        return "DIVERGENCE_STRESS_DELTA"
    if t2_tripped and t1w["end_latched"] == 0:
        return "DIVERGENCE_HW_LATCHED_SW_MISSED"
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
        wfs_path.name,
        str(len(stims)),
        *[f"{s['t_ns'] * 1e-9:.12g} {int(s['kind'])} {s['value']:.9g}" for s in stims],
    ]

    with tempfile.TemporaryDirectory() as tmp:
        exe = _compile_tier2(Path(tmp))
        env = os.environ.copy()
        if os.name == "nt":
            env["PATH"] = str(_core_library().parent) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(
            [str(exe)],
            cwd=out_dir,
            env=env,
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

    report = {
        "schema": "sil_handoff.v1",
        "tier1_case_id": case_id,
        "tier1_model": snap["tier1_model"],
        "tier1_trace_sha256": snap["tier1_trace_sha256"],
        "verdict": verdict,
        "invariants_ok": invariants_ok,
        "hardware_tz_ost_latched": bool(tier2["tz_ost_latched"]),
        "cmp_pin_tripped": bool(tier2["cmp_pin_tripped"]),
        "cmp_ocp_tripped": bool(tier2["cmp_ocp_tripped"]),
        "shoot_through_samples": int(tier2["shoot_through_samples"]),
        "adc_overruns": int(tier2["adc_int_overruns"]),
        "tier1_extrema": {
            "v_out_min_v": snap["tier1_window"]["v_out_min_v"],
            "v_out_max_v": snap["tier1_window"]["v_out_max_v"],
            "end_latched": snap["tier1_window"]["end_latched"],
            "end_gate": snap["tier1_window"]["end_gate"],
        },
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
    }
    proj.save(out_dir / "handoff_report.json", report)

    html_doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>SIM YS · Two-Tier Handoff 报告 ({html.escape(case_id)})</title>
<style>body{{font:14px/1.6 system-ui,sans-serif;max-width:980px;margin:24px auto;padding:0 16px;color:#14232d}}
.card{{background:#f7fafb;border:1px solid #dce6eb;border-radius:8px;padding:12px 16px;margin:12px 0}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #d5e0e6;padding:6px 10px;text-align:left}}
th{{background:#f2f6f8}}</style></head>
<body><h1>SIM YS · 平均模型 → 开关+外设接力复核 (Two-Tier Handoff)</h1>
<div class="card"><b>Case</b>: {html.escape(case_id)} · <b>裁决</b>: <code>{html.escape(verdict)}</code> ·
<b>直通</b>: {report['shoot_through_samples']} · <b>ADC Overrun</b>: {report['adc_overruns']}</div>
<table><thead><tr><th>层级</th><th>Vout Min/Max (V)</th><th>峰值电流 (A)</th><th>硬件/软件锁存</th></tr></thead>
<tbody>
<tr><td>Tier 1 平均模型</td><td>{report['tier1_extrema']['v_out_min_v']:.3f} / {report['tier1_extrema']['v_out_max_v']:.3f}</td><td>—</td><td>latched={report['tier1_extrema']['end_latched']}</td></tr>
<tr><td>Tier 2 开关+外设 (TR-BDF2)</td><td>{report['tier2_extrema']['v_out_min_v']:.3f} / {report['tier2_extrema']['v_out_max_v']:.3f}</td><td>{report['tier2_extrema']['i_l_peak_a']:.3f}</td><td>TZ_OST={report['hardware_tz_ost_latched']} (CMP0={report['cmp_pin_tripped']})</td></tr>
</tbody></table>
<p><small>波形档案: handoff.wfs · 可用 sim-ys scope 打开</small></p></body></html>"""
    (out_dir / "handoff_report.html").write_text(html_doc, encoding="utf8")
    return (0 if invariants_ok else 1), report
