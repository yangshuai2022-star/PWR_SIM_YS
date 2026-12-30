#!/usr/bin/env python3
"""Evaluate a simulation run and write a compact diagnosis.v1 report."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import re
import sys
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.analyze_wfs import (
    _channel_stats, _gate_pair_common_axis, _gate_report, _load_wfs, _time_weighted_mean, _window_samples,
)
from tools.physics_eye import analyze_physics_eye
from tools.validate_sim_spec import validate_diagnosis_dict, validate_sim_spec_dict, validate_sim_spec_file

MAX_BYTES = 4096
FRA_METRICS = {
    "pm_deg": "phase_margin_deg",
    "gm_db": "gain_margin_db",
    "fc_hz": "main_crossover_hz",
    "ms": "ms",
    "mt": "mt",
}
STEADY_METRICS = {"vout_steady_mean", "vout_p2p", "il_steady_mean", "mean_vout"}
CONVERGENCE_VOUT_V = 0.05
CONVERGENCE_IL_A = 0.1


def compact_json(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _trace(path: Path, manifest: dict) -> dict:
    name = "dsp_event_trace.json"
    member = next((a["member"] for a in manifest.get("attachments", []) if a["name"] == name), name)
    with ZipFile(path) as archive:
        if member == name and name not in archive.namelist():
            return {}
        return json.loads(archive.read(member))


def _stdout_metrics(text: str, window: tuple[float, float] | None) -> dict:
    metrics = {}
    for line in text.splitlines():
        values = {
            key: float(value)
            for key, value in re.findall(r"\b(\w+)=([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?![\w.])", line)
        }
        if "window_ms" in line:
            match = re.search(r"window_ms=(\d+)\.\.(\d+)", line)
            if match and window is not None and all(
                math.isclose(int(edge) * 1e-3, bound) for edge, bound in zip(match.groups(), window)
            ):
                metrics["mean_vout"] = values["mean_vout"]
        else:
            metrics.update(values)
    return metrics


def _waveform_metrics(manifest: dict, axes: dict, signals: dict, window: tuple[float, float]) -> tuple[dict, dict, dict]:
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    metrics, timestamps, health = {}, {}, {}
    for names, aliases in (
        (("vout_v", "vout"), {"vout_steady_mean": "window_mean", "vout_p2p": "window_p2p", "vout_final": "final",
                                 "vout_min": "full_min", "vout_max": "full_max"}),
        (("il_a", "il"), {"il_steady_mean": "window_mean", "il_peak": "full_max"}),
    ):
        name = next((key for key in names if key in signals), None)
        if name is None:
            continue
        entry = entries[name]
        t, y = axes[entry["axis"]], signals[name]
        mask = (t >= window[0]) & (t <= window[1])
        if y.size:
            stats = _channel_stats(t, y, mask,
                                   entry.get("kind") == "step" or entry.get("is_step", False), window)
            if stats is None:
                continue
            metrics.update({alias: stats[field] for alias, field in aliases.items()})
            indices = {"full_max": np.argmax(y), "full_min": np.argmin(y), "final": -1}
            timestamps.update({alias: float(t[indices[field]]) for alias, field in aliases.items()
                               if field in indices})

    for name, aliases, reduce in (
        ("step_h_min_s", ("diag/step_h_s", "step_h_s"), np.min),
        ("newton_iters_max", ("diag/newton_iters", "newton_iters"), np.max),
        ("rejected_total", ("diag/rejected", "rejected_before"), np.sum),
    ):
        y = next((signals[key] for key in aliases if key in signals and signals[key].size), None)
        if y is not None:
            health[name] = float(reduce(y)) if name == "step_h_min_s" else int(reduce(y))
            health["diag_steps"] = len(y)

    if "q1_gate" in signals:
        gate = signals["q1_gate"] > 0.5
        metrics["q1_edges"] = int(np.count_nonzero(gate[1:] != gate[:-1]))

    overlap_count = 0
    unobservable_gate_pair = False
    for high in entries:
        low = high[:-2] + "_l"
        if not high.endswith("_h") or low not in entries:
            continue
        th, tl = axes[entries[high]["axis"]], axes[entries[low]["axis"]]
        h, l = signals[high], signals[low]
        if not th.size or not tl.size:
            unobservable_gate_pair = True
            continue
        # Safety faults are relevant anywhere in the captured interval.  The
        # steady-state analysis window only applies to performance metrics.
        gate_window = (max(float(th[0]), float(tl[0])), min(float(th[-1]), float(tl[-1])))
        times, h_common, l_common = _gate_pair_common_axis(th, h, tl, l, *gate_window)
        if not times.size:
            unobservable_gate_pair = True
            continue
        gate_report = _gate_report(times, h_common, l_common, high, low)
        overlap_count += gate_report["shoot_through_samples"]
        if gate_report["shoot_through_samples"]:
            first = float(times[np.flatnonzero((h_common > 0.5) & (l_common > 0.5))[0]])
            timestamps["shoot_through"] = min(first, timestamps.get("shoot_through", first))
        for name, value in gate_report.items():
            if isinstance(value, (int, float)):
                metrics.setdefault(name, value)
    if overlap_count or ("shoot_through_samples" in metrics and not unobservable_gate_pair):
        metrics.update(shoot_through=overlap_count, shoot_through_samples=overlap_count)
    elif unobservable_gate_pair:
        metrics.pop("shoot_through", None)
        metrics.pop("shoot_through_samples", None)
        metrics["gate_pair_unobservable"] = True
    return metrics, timestamps, health


def _csv_fra_metrics(path: Path) -> dict:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    data = sorted((float(row["Frequency_Hz"]), float(row["Gain_dB"]), float(row["Phase_deg"])) for row in rows)
    if len(data) < 2:
        raise ValueError("FRA CSV requires at least two points")
    f, mag, phase = np.asarray(data).T
    if not np.isfinite(data).all() or f[0] <= 0 or np.any(np.diff(f) <= 0):
        raise ValueError("FRA CSV requires finite values and strictly increasing positive frequencies")
    response = 10.0 ** (mag / 20.0) * np.exp(1j * np.deg2rad(phase))
    try:
        from power_control_tools.fra import analyze_loop_response
    except ModuleNotFoundError as exc:
        if exc.name != "scipy":
            raise
        return _numpy_fra_metrics(f, response)
    result = analyze_loop_response(f, response)
    return {alias: getattr(result, field) for alias, field in FRA_METRICS.items()}


def _numpy_fra_metrics(f: np.ndarray, response: np.ndarray) -> dict:
    """Evaluate the same crossings from the canonical CSV when SciPy is absent."""
    x = np.log10(f)
    mag = 20.0 * np.log10(np.maximum(np.abs(response), 1e-300))
    phase = np.rad2deg(np.unwrap(np.angle(response)))

    def crossings(y: np.ndarray, target: float) -> list[float]:
        offsets = y - target
        points = list(x[offsets == 0])
        for i in np.flatnonzero(offsets[:-1] * offsets[1:] < 0):
            points.append(float(x[i] - offsets[i] * (x[i + 1] - x[i]) / (offsets[i + 1] - offsets[i])))
        return sorted(points)

    gain_crossings = crossings(mag, 0.0)
    fc = gain_crossings[0] if gain_crossings else None
    phase_targets = range(math.ceil((min(phase) + 180) / 360), math.floor((max(phase) + 180) / 360) + 1)
    gm = [-float(np.interp(p, x, mag)) for k in phase_targets for p in crossings(phase, 360 * k - 180)]
    with np.errstate(divide="ignore", invalid="ignore"):
        return {
            "fc_hz": float(10 ** fc) if fc is not None else None,
            "pm_deg": float((np.interp(fc, x, phase) + 360) % 360 - 180) if fc is not None else None,
            "gm_db": min(gm, default=None),
            "ms": float(np.nanmax(np.abs(1 / (1 + response)))),
            "mt": float(np.nanmax(np.abs(response / (1 + response)))),
        }


def _fra_metrics(csv_path: Path | None, json_path: Path | None) -> dict:
    if json_path is None and csv_path is not None:
        sidecar = csv_path.with_suffix(".json")
        json_path = sidecar if sidecar.is_file() else None
    if json_path is not None:
        data = json.loads(json_path.read_text(encoding="utf-8"))
        metrics = data.get("stability_metrics", data) or {}
        return {alias: metrics.get(alias, metrics.get(field)) for alias, field in FRA_METRICS.items()}
    return _csv_fra_metrics(csv_path) if csv_path is not None else {}


def _assertion_result(assertion: dict, measured: float) -> dict:
    op = assertion["op"]
    if op == "between":
        target = [assertion["min"], assertion["max"]]
        margin = min(measured - target[0], target[1] - measured)
    else:
        target = assertion["limit"]
        delta = measured - target
        if op == "==":
            margin = -abs(delta)
        else:
            margin = delta if op in (">", ">=") else -delta
            if op in ("<", ">") and margin == 0:
                # Strict comparisons fail at equality, with no tolerance.
                margin = math.nextafter(0.0, -math.inf)
    return {
        "id": assertion["id"], "metric": assertion["metric"], "measured": measured,
        "target": target, "margin": max(-sys.float_info.max, min(sys.float_info.max, margin)) or 0,
        "passed": margin >= 0, "severity": assertion["severity"],
    }


WINDOW_ASSERTION_METRICS = ("vout_min", "vout_max", "vout_p2p", "vout_steady_mean")


def _window_assertion_measurement(assertion: dict, manifest: dict, axes: dict, signals: dict) -> tuple[dict | None, str]:
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    channel = next((name for name in ("vout_v", "vout") if name in signals and name in entries), None)
    if channel is None:
        return None, "vout channel is missing"
    entry = entries[channel]
    axis_name = entry.get("axis")
    if not isinstance(axis_name, str) or axis_name not in axes:
        return None, f"{channel} time axis is missing"
    t = axes[axis_name]
    y = signals[channel]
    lo, hi = (float(value) for value in assertion["window_s"])
    if hi <= lo:
        return None, "window_s must be ordered"
    if lo < float(t[0]) or hi > float(t[-1]):
        return None, (
            f"window [{lo:g}, {hi:g}] exceeds {channel} coverage [{float(t[0]):g}, {float(t[-1]):g}]")
    is_step = entry.get("kind") == "step" if "kind" in entry else bool(entry.get("is_step", False))
    clipped = _window_samples(t, y.astype(np.float64, copy=False), lo, hi, is_step)
    if clipped is None:
        return None, "window contains no samples"
    tw, yw = clipped
    if len(yw) == 0 or not np.all(np.isfinite(yw)):
        return None, "window contains non-finite samples"
    metric = assertion["metric"]
    extreme_t = None
    if metric == "vout_min":
        measured = float(np.min(yw))
        extreme_t = float(tw[int(np.argmin(yw))])
    elif metric == "vout_max":
        measured = float(np.max(yw))
        extreme_t = float(tw[int(np.argmax(yw))])
    elif metric == "vout_p2p":
        measured = float(np.max(yw) - np.min(yw))
        extreme_t = float(tw[int(np.argmax(yw))])
    elif metric == "vout_steady_mean":
        measured = float(_time_weighted_mean(tw, yw, is_step))
    else:
        return None, f"unsupported window metric {metric!r}"
    if not _finite(measured):
        return None, "non-finite measurement"
    return {
        "value": measured, "channel": channel, "unit": str(entry.get("unit", "")),
        "window_s": [lo, hi], "extreme_t_s": extreme_t, "tw": tw, "yw": yw,
    }, ""


def _first_violation_time(metric: str, assertion: dict, tw: np.ndarray, yw: np.ndarray,
                          measured: float) -> float | None:
    """Earliest instant a determinable window assertion is violated, never fabricated."""
    op = assertion["op"]
    if op == "between":
        return None
    limit = float(assertion["limit"])
    if metric == "vout_min" and op in (">=", ">"):
        mask = yw < limit if op == ">=" else yw <= limit
    elif metric == "vout_max" and op in ("<=", "<"):
        mask = yw > limit if op == "<=" else yw >= limit
    elif metric == "vout_p2p" and op in ("<=", "<"):
        running = np.maximum.accumulate(yw) - np.minimum.accumulate(yw)
        mask = running > limit if op == "<=" else running >= limit
    else:
        return None
    if not bool(np.any(mask)):
        return None
    return float(tw[int(np.flatnonzero(mask)[0])])


def _finite(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and -sys.float_info.max <= value <= sys.float_info.max)


def _solver_trust(health: dict, overruns: int, overlap: int, notes: list[str],
                  convergence: dict | None = None) -> dict:
    step = health.get("step_h_min_s", 0)
    iterations = health.get("newton_iters_max", 0)
    rejected = health.get("rejected_total", 0)
    accepted = health.get("diag_steps", 0)
    reject_ratio = rejected / max(1, accepted)
    vv = convergence or {}
    delta_v = vv.get("delta_vout_v")
    delta_i = vv.get("delta_il_a")
    tolerance_v = vv.get("tolerance_v", CONVERGENCE_VOUT_V)
    checked = any(key in vv for key in ("delta_vout_v", "delta_il_a", "tolerance_v"))
    comparable = all(_finite(value) for value in (delta_v, delta_i, tolerance_v)) and tolerance_v > 0
    drift = comparable and (abs(delta_v) > tolerance_v or abs(delta_i) > CONVERGENCE_IL_A)
    reference_untrusted = vv.get("reference_untrusted", False)
    converged = comparable and not drift and not reference_untrusted
    zeno = vv.get("zeno_events")
    energy = vv.get("energy_residual_pct")
    status = "OK"
    # A short remainder step at an event is common. Escalate tiny steps only when
    # rejection is sustained; a 10-35% global retry rate with event remainders is
    # normal for adaptive switching runs and is reported as DEGRADED instead.
    if ("step_h_min_s" in health and (not _finite(step) or step <= 0)
            or accepted and (reject_ratio >= 1 or (step <= 1e-14 and reject_ratio >= 0.35))):
        status = "UNTRUSTED"
        notes.append("Invalid steps or sustained solver rejection.")
    elif (not accepted or step <= 1e-14 or (reject_ratio >= 0.1 and not converged) or iterations >= 128
          or overruns or overlap or "newton_iters_max" not in health):
        status = "DEGRADED"
        notes.append("Solver diagnostics incomplete or show small steps, extra iterations, rejections or DSP faults.")
    if checked:
        if comparable:
            outcome = "drift exceeds tolerance" if drift else "within tolerance"
            notes.append(f"Convergence {outcome}: delta_vout_v={abs(delta_v):.6g} (limit {tolerance_v:.6g}), "
                         f"delta_il_a={abs(delta_i):.6g} (limit {CONVERGENCE_IL_A:g}).")
            if drift:
                status = "UNTRUSTED"
        else:
            status = "UNTRUSTED"
            notes.append("Convergence check lacks comparable measurements.")
    if _finite(vv.get("delta_vout_p2p_v")):
        notes.append(f"delta_vout_p2p_v={vv['delta_vout_p2p_v']:.6g}.")
    if _finite(vv.get("vsw_delta_bound_ns")):
        notes.append(f"Vsw midpoint crossing delta upper bound (ns)={vv['vsw_delta_bound_ns']:.6g}.")
    if vv.get("vsw_unmatched"):
        notes.append("Vsw transitions do not match between runs.")
        if status == "OK":
            status = "DEGRADED"
    if reference_untrusted:
        status = "UNTRUSTED"
        notes.append("Tightened replay has untrusted solver diagnostics.")
    if type(zeno) is int and zeno > 0:
        status = "UNTRUSTED"
        notes.append(f"Zeno events: {zeno}.")
    trust = {
        "status": status, "step_h_min_s": max(0, step) if _finite(step) else 0,
        "newton_iters_max": max(0, iterations), "rejected_total": max(0, rejected),
        "isr_overruns": overruns, "shoot_through_samples": overlap,
    }
    if _finite(energy):
        trust["energy_residual_pct"] = energy
    if type(zeno) is int and zeno >= 0:
        trust["zeno_events"] = zeno
    return trust


def analyze_solver_failure(
    axes: dict,
    signals: dict,
    entries: dict,
    trace: dict,
    health: dict,
    stdout_raw: str = "",
) -> dict:
    """Locate the worst solver-stress instant, steepest-slew node, and actionable remediation."""
    t_focus: float | None = None
    reason = "solver_stress"
    for key in ("diag/step_h_s", "step_h_s"):
        if key in signals and signals[key].size:
            y = signals[key]
            idx = int(np.argmin(y))
            axis = axes[entries[key]["axis"]]
            t_focus = float(axis[idx])
            reason = f"min_step_h={float(y[idx]):.2e}s"
            break
    if t_focus is None:
        for key in ("diag/newton_iters", "newton_iters"):
            if key in signals and signals[key].size:
                y = signals[key]
                idx = int(np.argmax(y))
                t_focus = float(axes[entries[key]["axis"]][idx])
                reason = f"max_newton_iters={int(y[idx])}"
                break
    if t_focus is None and stdout_raw:
        match = re.search(r"failed at ([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*s", stdout_raw)
        if match:
            t_focus = float(match.group(1))
            reason = "runner_failed"
    if t_focus is None and axes:
        non_empty = [float(t[-1]) for t in axes.values() if t.size]
        if non_empty:
            t_focus = max(non_empty)

    hot_channel = None
    max_slew = 0.0
    hot_unit = ""
    if t_focus is not None:
        half_win = 20e-6
        for sig_id, entry in entries.items():
            if sig_id.startswith("diag/") or sig_id in ("step_h_s", "newton_iters", "rejected_before"):
                continue
            if entry.get("kind") == "step" or entry.get("is_step", False):
                continue
            t = axes[entry["axis"]]
            y = signals[sig_id]
            if t.size < 2:
                continue
            mask = (t >= t_focus - half_win) & (t <= t_focus + half_win)
            if np.count_nonzero(mask) < 2:
                idx = int(np.searchsorted(t, t_focus))
                lo, hi = max(0, idx - 5), min(t.size, idx + 6)
                tw, yw = t[lo:hi], y[lo:hi]
            else:
                tw, yw = t[mask], y[mask]
            dt = np.diff(tw)
            valid = dt > 0
            if not np.any(valid):
                continue
            slew = float(np.nanmax(np.abs(np.diff(yw)[valid] / dt[valid])))
            if math.isfinite(slew) and slew > max_slew:
                max_slew = slew
                hot_channel = sig_id
                hot_unit = entry.get("unit", "")

    nearby_events: list[str] = []
    if t_focus is not None:
        for ev in trace.get("events", []):
            et = ev.get("t_s")
            if _finite(et) and abs(et - t_focus) <= 5e-6:
                nearby_events.append(str(ev.get("kind") or ev.get("event") or "event"))

    hints: list[str] = []
    step_min = health.get("step_h_min_s")
    newton_max = health.get("newton_iters_max", 0)
    if hot_channel:
        unit_tag = f"{hot_unit}/s" if hot_unit else "/s"
        hints.append(f"Hot node '{hot_channel}' (slew={max_slew:.2e}{unit_tag}) near t={t_focus:.6g}s.")
    if step_min is not None and _finite(step_min) and step_min <= 1e-13:
        hints.append("Relax atol on fast switching nodes (1e-4..1e-3 V) and verify event_tol_s >= min_step.")
    if newton_max >= 64 or "SIM_STEP_FAILED" in stdout_raw or "failed at" in stdout_raw:
        hints.append("Check stiff switch/diode transitions (add Coss >= 50pF or RC snubber; avoid parallel ideal switches).")
    if len(nearby_events) >= 4:
        hints.append(f"Event burst ({len(nearby_events)} events within 5us: {', '.join(sorted(set(nearby_events))[:3])}); check comparator hysteresis/LEB.")
    if not hints:
        hints.append("Inspect solver_diag step_h_s and newton_iters around the failure window.")

    return {
        "t_focus_s": t_focus,
        "reason": reason,
        "hot_channel": hot_channel,
        "max_slew": max_slew if hot_channel else None,
        "nearby_event_count": len(nearby_events),
        "remediation": " ".join(hints),
    }

def _switch_crossings(wave, window, level=None):
    manifest, axes, signals = wave
    entry = next((e for e in manifest["signals"] if e["id"] in ("vsw_v", "vsw")), None)
    if entry is None:
        return None
    t = axes[entry["axis"]]
    mask = (t >= window[0]) & (t <= window[1])
    t, v = t[mask], signals[entry["id"]][mask]
    if len(v) < 2 or not np.all(np.isfinite(v)) or np.ptp(v) == 0:
        return None
    if level is None:
        level = (float(v.min()) + float(v.max())) / 2
    high = v >= level
    indices = np.flatnonzero(high[1:] != high[:-1])
    if not indices.size:
        return None
    return level, high[indices], t[indices], t[indices + 1]


def _convergence_deltas(reference_wfs: Path, nominal: dict, window: tuple[float, float],
                        nominal_wave=None) -> dict:
    wave = _load_wfs(reference_wfs)
    reference, _, health = _waveform_metrics(*wave, window)
    trust = _solver_trust(health, 0, reference.get("shoot_through", 0), [])
    deltas = {"tolerance_v": CONVERGENCE_VOUT_V, "reference_untrusted": trust["status"] == "UNTRUSTED"}
    for delta, metric in (("delta_vout_v", "vout_steady_mean"), ("delta_il_a", "il_peak"),
                          ("delta_vout_p2p_v", "vout_p2p")):
        if _finite(nominal.get(metric)) and _finite(reference.get(metric)):
            deltas[delta] = abs(nominal[metric] - reference[metric])
    if nominal_wave is not None:
        a = _switch_crossings(nominal_wave, window)
        b = _switch_crossings(wave, window, a[0]) if a is not None else None
        if a is not None and b is not None and np.array_equal(a[1], b[1]):
            # Bracket the possible timing error without inventing sub-sample precision.
            deltas["vsw_delta_bound_ns"] = float(np.maximum(abs(a[2] - b[3]), abs(a[3] - b[2])).max() * 1e9)
        elif a is not None or b is not None:
            deltas["vsw_unmatched"] = True
    return deltas


def _saturation(stats: dict) -> dict:
    def pct(counter: int, total: int) -> float:
        return max(0.0, min(100.0, 100.0 * counter / total)) if total > 0 else 0.0

    return {
        "duty_high_pct": pct(stats.get("duty_high_clamps", 0), stats.get("duty_updates", 0)),
        "duty_low_pct": pct(stats.get("duty_low_clamps", 0), stats.get("duty_updates", 0)),
        "integrator_clamp_pct": pct(stats.get("integrator_clamps", 0), stats.get("integrator_updates", 0)),
        "adc_clip_pct": pct(stats.get("adc_clip_high", 0) + stats.get("adc_clip_low", 0),
                            stats.get("adc_samples", 0)),
    }


def _key_event(event: dict) -> bool:
    return event["event"].startswith(("pwm_clamp", "adc_clip", "adc_trigger_overrun", "adc_schedule_failure", "integrator_clamp", "tz_", "comp_trip", "isr_overrun"))


def _timeline(trace: dict, failure_time: float) -> list[dict]:
    events = []
    for raw in trace.get("events", []):
        t = raw.get("t_s")
        if not _finite(t) or not 0 <= t <= failure_time:
            continue
        event = {"t_s": t, "source": raw.get("source") or "dsp",
                 "event": raw.get("kind") or raw.get("event") or "custom"}
        detail = raw.get("detail")
        if not isinstance(detail, (str, dict)):
            detail = {key: raw[key] for key in ("channel", "value", "limit", "tag") if key in raw}
        event["detail"] = detail
        events.append(event)
    events.sort(key=lambda e: e["t_s"])
    # Keep the first recorded transition of each kind, and fill with recent context.
    first = {}
    for i, event in enumerate(events):
        if _key_event(event):
            first.setdefault((event["event"], event["source"]), i)
    priority = list(first.values())
    priority.extend(i for i in range(len(events) - 1, -1, -1) if i not in first.values())
    return [events[i] for i in sorted(priority[:10])]


def _windows(start: float, stop: float, channels: dict, timeline: list[dict],
             failure_time: float | None, load_step: float | None,
             analysis_window: tuple[float, float] | None = None) -> list[dict]:
    anchors = []
    if failure_time is not None:
        anchors.append((failure_time, "First failed measurement"))
    if load_step is not None:
        anchors.append((load_step, "Load step"))
    anchors.extend((event["t_s"], event["event"]) for event in timeline if _key_event(event))
    signals = [name for name in ("vout_v", "vout", "il_a", "il", "pwm_h", "pwm_l", "q1_gate", "duty_cmd")
               if name in channels]
    windows = []
    half_width = min(25e-6, (stop - start) / 10)
    if analysis_window is not None and analysis_window[1] > analysis_window[0] and half_width > 0:
        steady_anchor = max(analysis_window[0] + half_width, analysis_window[1] - half_width)
        anchors.append((steady_anchor, "Steady-state switching edges"))
    for t, reason in anchors:
        lo, hi = max(start, t - half_width), min(stop, t + half_width)
        if lo < hi and not any(w["t_start_s"] <= t <= w["t_stop_s"] for w in windows):
            windows.append({"t_start_s": lo, "t_stop_s": hi, "reason": reason, "signals": signals})
            if len(windows) == 3:
                break
    return windows

def _compact_diagnosis(diag: dict) -> dict:
    def fits() -> bool:
        return len(compact_json(diag).encode("utf-8")) <= MAX_BYTES

    def shorten(value: str) -> str:
        if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) <= 128:
            return value
        value = value[:122]
        while len(json.dumps(value + "…", ensure_ascii=False).encode("utf-8")) > 128:
            value = value[:len(value) // 2]
        return value + "…"

    if not fits():
        for event in diag["first_failure_timeline"]:
            event.pop("detail", None)
    windows, timeline, assertions = (diag[k] for k in ("suggested_zoom_windows", "first_failure_timeline", "assertions"))
    while windows and not fits():
        windows.pop()
    while len(timeline) > 1 and not fits():
        index = next((i for i, event in enumerate(timeline) if not _key_event(event)), len(timeline) - 1)
        timeline.pop(index)
    if not fits():
        diag["artifacts"].pop("bode_csv_path", None)
        if "notes" in diag["solver_trust"]:
            diag["solver_trust"]["notes"] = shorten(diag["solver_trust"]["notes"])
    omitted = 0
    if not fits():
        # The schema does not limit assertion count or identifier length.
        # Keep the worst hard margin and prioritize failures if the full list cannot fit.
        assertions.sort(key=lambda a: (a["severity"] != "hard", a["margin"]))
        total = len(assertions)
        diag["solver_trust"]["notes"] = f"Report compacted. Up to {total} assertion results evaluated."
        while len(assertions) > 1 and not fits():
            assertions.pop()
        omitted = total - len(assertions)
    if not fits() and "physics_eye" in diag:
        eye = diag["physics_eye"]
        for k in ("zvs_turnon_vds_max_v", "ringing_hz", "ringing_damping_ratio", "subharmonic_ratio", "dcm_pct"):
            eye.pop(k, None)
        if not fits():
            diag.pop("physics_eye", None)
    if not fits():
        diag["solver_trust"]["notes"] = "Report fields shortened to fit 4096 bytes."
        for obj, keys in (
            (diag, ("run_id", "project_name", "scenario_id")),
            (diag["artifacts"], ("wfs_path",)),
            *((a, ("id", "metric")) for a in assertions),
            *((e, ("event", "source")) for e in timeline),
        ):
            for key in keys:
                obj[key] = shorten(obj[key])
    if omitted:
        diag["solver_trust"]["notes"] = f"Report compacted. Omitted {omitted} assertion results."
    errors, _ = validate_diagnosis_dict(diag, max_bytes=MAX_BYTES)
    if errors:
        raise ValueError("; ".join(errors))
    return diag


def diagnose_run(
    spec: Path | dict, scenario_id: str, wfs_path: Path, run_id: str | None = None,
    *, fra_csv: Path | None = None, fra_json: Path | None = None, stdout_text: Path | None = None,
    config: dict | None = None, vv_metrics: dict | None = None, convergence_check: dict | None = None,
    convergence_wfs: Path | None = None,
) -> dict:
    """Diagnose one run. An unavailable measurement fails a hard assertion without a fabricated value."""
    if not isinstance(spec, dict):
        spec_path = Path(spec)
        errors, _ = validate_sim_spec_file(spec_path)
        if errors:
            raise ValueError("; ".join(errors))
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    else:
        errors, _ = validate_sim_spec_dict(spec)
        if errors:
            raise ValueError("; ".join(errors))
    scenario = next((s for s in spec["scenarios"] if s["id"] == scenario_id), None)
    if scenario is None:
        raise ValueError(f"Unknown scenario {scenario_id!r}")

    wfs_path = Path(wfs_path)
    manifest, axes, signals = _load_wfs(wfs_path)
    start = min(float(t[0]) for t in axes.values() if t.size)
    stop = max(float(t[-1]) for t in axes.values() if t.size)
    sim = (config or {}).get("simulation", {})
    window = tuple(scenario["steady_window_s"]) if "steady_window_s" in scenario else None
    if window is None and {"steady_window_start_s", "steady_window_stop_s"} <= sim.keys():
        window = (sim["steady_window_start_s"], sim["steady_window_stop_s"])
    analysis_window = window or (stop - 0.2 * (stop - start), stop)
    metrics, times, health = _waveform_metrics(manifest, axes, signals, analysis_window)
    trace = _trace(wfs_path, manifest)
    stats = trace.get("stats", {})
    stdout_raw = Path(stdout_text).read_text(encoding="utf-8", errors="replace") if stdout_text else ""
    output = _stdout_metrics(stdout_raw, window) if stdout_raw else {}
    metrics["duration_s"] = output.get("duration_s", stop - start)
    metrics["mean_vout"] = metrics.get("vout_steady_mean", output.get("mean_vout", output.get("vout_mean")))
    metrics["vout_mean"] = metrics.get("vout_steady_mean", output.get("vout_mean"))
    metrics["q1_edges"] = output.get("q1_edges", metrics.get("q1_edges"))
    for name, key in (("vout_final", "end_vout"), ("il_peak", "ilpeak")):
        if name not in metrics and key in output:
            metrics[name] = output[key]
    gate_pair_unobservable = metrics.pop("gate_pair_unobservable", False)
    overlap = max(metrics.get("shoot_through", 0), int(output.get("shoot_through", 0)))
    overruns = max(stats.get("isr_overruns", 0),
                   int(output.get("isr_overruns", 0)), int(output.get("overruns", 0)))
    adc_missed = max(stats.get("adc_trigger_overruns", 0), int(output.get("adc_trigger_overruns", 0)))
    adc_failed = stats.get("adc_schedule_failures", 0)
    ost = max(stats.get("ost_trips", 0), int(output.get("ost", 0)))
    if not gate_pair_unobservable and ("shoot_through" in metrics or "shoot_through" in output):
        metrics.update(shoot_through=overlap, shoot_through_samples=overlap)
    if "isr_overruns" in stats or "isr_overruns" in output or "overruns" in output:
        metrics["isr_overruns"] = overruns
    if "ost_trips" in stats or "ost" in output:
        metrics["ost_trips"] = ost
    if "accepted" in output and "diag_steps" not in health:
        health.update(step_h_min_s=output.get("min_step_s", 0), diag_steps=int(output["accepted"]),
                      rejected_total=sum(int(output.get(k, 0)) for k in ("error_rejects", "newton_rejects", "event_rejects")))
    metrics.update(_fra_metrics(Path(fra_csv) if fra_csv else None, Path(fra_json) if fra_json else None))

    notes, results, failed_times = [], [], []
    hard_missing = gate_pair_unobservable
    if hard_missing:
        notes.append("No common observation interval for a complementary gate pair.")
    for assertion in spec["assertions"]:
        scope = assertion.get("scenarios", [])
        if scope and scenario_id not in scope:
            continue
        metric = assertion["metric"]
        if "window_s" in assertion:
            measurement, reason = _window_assertion_measurement(assertion, manifest, axes, signals)
            if measurement is None:
                hard_missing |= assertion["severity"] == "hard"
                notes.append(f"Unavailable metric for {assertion['id']}: {reason}")
                continue
            limits = (assertion["min"], assertion["max"]) if assertion["op"] == "between" else (assertion["limit"],)
            if not all(_finite(limit) for limit in limits):
                hard_missing |= assertion["severity"] == "hard"
                notes.append(f"Unrepresentable limit for {assertion['id']}")
                continue
            result = _assertion_result(assertion, measurement["value"])
            result.update({
                "window_s": measurement["window_s"],
                "channel": measurement["channel"],
                "unit": measurement["unit"],
            })
            if _finite(measurement["extreme_t_s"]) and measurement["extreme_t_s"] >= 0:
                result["extreme_t_s"] = measurement["extreme_t_s"]
            violation = None if result["passed"] else _first_violation_time(
                metric, assertion, measurement["tw"], measurement["yw"], measurement["value"])
            if violation is not None and _finite(violation) and violation >= 0:
                result["first_violation_t_s"] = violation
            results.append(result)
            if not result["passed"] and result["severity"] == "hard":
                failed_times.append(
                    result.get("first_violation_t_s", result.get("extreme_t_s", measurement["window_s"][1])))
            continue
        measured = metrics.get(metric)
        if not _finite(measured):
            hard_missing |= assertion["severity"] == "hard"
            notes.append(f"Unavailable metric for {assertion['id']}")
            continue
        limits = (assertion["min"], assertion["max"]) if assertion["op"] == "between" else (assertion["limit"],)
        if not all(_finite(limit) for limit in limits):
            hard_missing |= assertion["severity"] == "hard"
            notes.append(f"Unrepresentable limit for {assertion['id']}")
            continue
        result = _assertion_result(assertion, measured)
        results.append(result)
        if not result["passed"] and result["severity"] == "hard":
            failed_times.append(analysis_window[1] if metric in STEADY_METRICS
                                else times.get("shoot_through" if metric == "shoot_through_samples" else metric, stop))

    convergence = {**(vv_metrics or {}), **(convergence_check or {})}
    if convergence_wfs is not None:
        convergence.update(_convergence_deltas(convergence_wfs, metrics, analysis_window, (manifest, axes, signals)))
    trust_notes = []
    trust = _solver_trust(health, overruns, overlap, trust_notes, convergence)
    reject_keys = ("error_rejects", "newton_rejects", "event_rejects")
    if all(k in output for k in reject_keys):
        counts = tuple(int(output[k]) for k in reject_keys)
        trust_notes.append("Rejects (error/Newton/event): %d/%d/%d." % counts)
        if "rejected_total" in health and sum(counts) != health["rejected_total"]:
            trust["status"] = "UNTRUSTED"
            trust_notes.append("Rejected-step counters disagree with the waveform.")
    notes[:0] = trust_notes
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    solver_explain = None
    if trust["status"] in ("UNTRUSTED", "DEGRADED"):
        solver_explain = analyze_solver_failure(axes, signals, entries, trace, health, stdout_raw=stdout_raw)
        if trust["status"] == "UNTRUSTED" and solver_explain["remediation"]:
            notes.append(solver_explain["remediation"])
    ost_checks = [a["passed"] for a in results if a["metric"] == "ost_trips" and a["severity"] == "hard"]
    unexpected_ost = ost and not (ost_checks and all(ost_checks))
    if unexpected_ost:
        notes.append(f"Unexpected OST trips: {ost}")
    safety_times = [event["t_s"] for event in trace.get("events", [])
                    if unexpected_ost and event.get("kind") == "tz_ost" and _finite(event.get("t_s"))]
    if overlap:
        safety_times.append(times.get("shoot_through", stop))
    if overruns:
        failed_times.extend(event["t_s"] for event in trace.get("events", [])
                            if event.get("kind") == "isr_overrun" and _finite(event.get("t_s")))
    if adc_missed or adc_failed:
        notes.append(f"ADC trigger overruns: {adc_missed}, scheduling failures: {adc_failed}.")
        failed_times.extend(event["t_s"] for event in trace.get("events", [])
                            if event.get("kind") in ("adc_trigger_overrun", "adc_schedule_failure")
                            and _finite(event.get("t_s")))
    if stats.get("dropped_events", 0):
        notes.append(f"Trace dropped {stats['dropped_events']} earlier events.")
    if "integrator_updates" not in stats and trace:
        notes.append("Integrator clamp counters unavailable.")
    if notes:
        trust["notes"] = " ".join(notes)

    verdict = "PASS"
    if trust["status"] == "UNTRUSTED":
        verdict = "FAIL_SOLVER"
    elif overlap or unexpected_ost:
        verdict = "FAIL_SAFETY"
    elif adc_missed or adc_failed or hard_missing or any(not a["passed"] and a["severity"] == "hard" for a in results):
        verdict = "FAIL_SPEC"
    failure_time = None
    if verdict == "FAIL_SOLVER" and solver_explain and _finite(solver_explain.get("t_focus_s")):
        failure_time = float(solver_explain["t_focus_s"])
    elif verdict != "PASS":
        failure_time = min(safety_times or failed_times, default=min(analysis_window[1], stop))
    timeline = _timeline(trace, min(failure_time, stop)) if failure_time is not None else []
    artifacts = {"wfs_path": str(wfs_path)}
    if fra_csv:
        artifacts["bode_csv_path"] = str(fra_csv)
    plant = (config or {}).get("plant", {})
    load_step = plant.get("load_step_t_s") if plant.get("r_load_init_ohm") != plant.get("r_load_step_ohm") else None
    physics_eye = analyze_physics_eye(
        axes,
        signals,
        entries,
        analysis_window,
        load_step_t_s=load_step,
        vin_v=plant.get("vin_v"),
    )
    return _compact_diagnosis({
        "schema": "sim_ys.diagnosis.v1", "run_id": run_id or uuid4().hex,
        "project_name": spec["project_name"], "scenario_id": scenario_id, "verdict": verdict,
        "solver_trust": trust, "assertions": results, "first_failure_timeline": timeline,
        "saturation_profile": _saturation(stats),
        "suggested_zoom_windows": _windows(start, stop, signals, timeline, failure_time, load_step, analysis_window),
        "physics_eye": physics_eye,
        "artifacts": artifacts,
    })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--scenario")
    parser.add_argument("--wfs", type=Path, required=True)
    parser.add_argument("--fra-csv", type=Path)
    parser.add_argument("--fra-json", type=Path)
    parser.add_argument("--stdout-text", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--explain-failure", action="store_true",
                        help="Inspect WFS/stdout for solver convergence stress and print actionable remediation JSON")
    args = parser.parse_args(argv)
    try:
        if args.explain_failure:
            manifest, axes, signals = _load_wfs(args.wfs)
            entries = {entry["id"]: entry for entry in manifest["signals"]}
            start = min(float(t[0]) for t in axes.values() if t.size)
            stop = max(float(t[-1]) for t in axes.values() if t.size)
            _, _, health = _waveform_metrics(manifest, axes, signals, (start, stop))
            trace = _trace(args.wfs, manifest)
            stdout_raw = args.stdout_text.read_text(encoding="utf-8", errors="replace") if args.stdout_text else ""
            report = analyze_solver_failure(axes, signals, entries, trace, health, stdout_raw=stdout_raw)
            report["solver_health"] = health
            text = json.dumps(report, indent=2, ensure_ascii=False)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(text, encoding="utf-8")
            else:
                print(text)
            return 0
        if not args.spec or not args.scenario:
            parser.error("--spec and --scenario are required unless --explain-failure is set")
        diagnosis = diagnose_run(args.spec, args.scenario, args.wfs, args.run_id,
                                 fra_csv=args.fra_csv, fra_json=args.fra_json, stdout_text=args.stdout_text)
        payload = compact_json(diagnosis)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload, encoding="utf-8")
        else:
            print(payload)
    except (OSError, ValueError, KeyError, BadZipFile) as exc:
        print(f"Diagnosis failed: {exc}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
