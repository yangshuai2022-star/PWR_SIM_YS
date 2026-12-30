#!/usr/bin/env python3
"""Headless WFS waveform & solver diagnostics analyzer for SIM_YS and AI agents."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from zipfile import ZipFile

import numpy as np


def _validated_axis(name: str, values: np.ndarray) -> np.ndarray:
    """Return a usable time axis or reject an archive that cannot be timed."""
    if values.ndim != 1 or len(values) == 0:
        raise ValueError(f"{name}: time axis is empty or not one-dimensional")
    if values.dtype.kind not in "fiu":
        raise ValueError(f"{name}: time axis must contain real numbers")
    time = values.astype(np.float64, copy=False)
    if not np.all(np.isfinite(time)) or (len(time) > 1 and not np.all(time[1:] > time[:-1])):
        raise ValueError(f"{name}: time axis must be finite and strictly increasing")
    return time


def _load_wfs(path: Path) -> tuple[dict, dict[str, np.ndarray], dict[str, np.ndarray]]:
    with ZipFile(path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        axes: dict[str, np.ndarray] = {}
        for ax_name in manifest["time_axes"]:
            with zf.open(ax_name) as member:
                axes[ax_name] = _validated_axis(ax_name, np.load(member, allow_pickle=False))
        signals: dict[str, np.ndarray] = {}
        for entry in manifest["signals"]:
            signal_id = entry.get("id")
            if not isinstance(signal_id, str) or not signal_id:
                raise ValueError("signal is missing an ID")
            if signal_id in signals:
                raise ValueError(f"duplicate signal ID: {signal_id}")
            axis = entry.get("axis")
            if not isinstance(axis, str) or axis not in axes:
                raise ValueError(f"{entry.get('id', '<unnamed>')}: unknown time axis")
            member_name = entry.get("array")
            if not isinstance(member_name, str) or not member_name:
                raise ValueError(f"{signal_id}: missing signal array")
            with zf.open(member_name) as member:
                signal = np.load(member, allow_pickle=False)
            if signal.ndim != 1 or len(signal) != len(axes[axis]):
                raise ValueError(f"{entry['id']}: signal length does not match its time axis")
            if signal.dtype.kind not in "fiub":
                raise ValueError(f"{signal_id}: signal is not numeric or real-valued")
            if not np.all(np.isfinite(signal)):
                raise ValueError(f"{entry['id']}: signal contains a non-finite sample")
            signals[signal_id] = signal
    return manifest, axes, signals


def _requested_window_bounds(t: np.ndarray, t_start: float | None, t_stop: float | None,
                             steady_pct: float) -> tuple[float, float]:
    t0 = float(t[0])
    t1 = float(t[-1])
    if t_start is None and t_stop is None:
        span = max(0.0, t1 - t0)
        lo = t1 - span * (steady_pct / 100.0)
        hi = t1
    else:
        lo = t0 if t_start is None else t_start
        hi = t1 if t_stop is None else t_stop
    if not np.isfinite(lo) or not np.isfinite(hi) or hi < lo:
        raise ValueError("analysis window must be finite and ordered")
    return lo, hi


def _window_bounds(t: np.ndarray, t_start: float | None, t_stop: float | None,
                   steady_pct: float) -> tuple[float, float]:
    lo, hi = _requested_window_bounds(t, t_start, t_stop, steady_pct)
    if not np.any((t >= lo) & (t <= hi)):
        return float(t[0]), float(t[-1])
    return lo, hi


def _window_mask(t: np.ndarray, t_start: float | None, t_stop: float | None, steady_pct: float) -> np.ndarray:
    lo, hi = _window_bounds(t, t_start, t_stop, steady_pct)
    mask = (t >= lo) & (t <= hi)
    return mask


def _time_weighted_mean(t: np.ndarray, y: np.ndarray, is_step: bool) -> float:
    if len(t) < 2 or float(t[-1] - t[0]) <= 0.0:
        return float(np.mean(y))
    dt = np.diff(t)
    total_t = float(t[-1] - t[0])
    if is_step:
        area = float(np.sum(y[:-1] * dt))
    else:
        area = float(np.sum(0.5 * (y[:-1] + y[1:]) * dt))
    return area / total_t


def _window_samples(t: np.ndarray, y: np.ndarray, lo: float, hi: float,
                    is_step: bool) -> tuple[np.ndarray, np.ndarray] | None:
    """Clip a sampled waveform to a requested interval with physical endpoints."""
    lo = max(lo, float(t[0]))
    hi = min(hi, float(t[-1]))
    if hi < lo:
        return None
    inside = (t > lo) & (t < hi)
    if is_step:
        index = np.searchsorted(t, (lo, hi), side="right") - 1
        index = np.clip(index, 0, len(t) - 1)
        endpoints = y[index]
    else:
        endpoints = np.interp((lo, hi), t, y)
    if hi == lo:
        return np.array([lo]), np.array([endpoints[0]])
    return np.concatenate(([lo], t[inside], [hi])), np.concatenate(([endpoints[0]], y[inside], [endpoints[1]]))


def _channel_stats(t: np.ndarray, y: np.ndarray, mask: np.ndarray, is_step: bool,
                   window: tuple[float, float] | None = None) -> dict | None:
    yf = y.astype(np.float64, copy=False)
    if window is None:
        tw = t[mask]
        yw = yf[mask]
    else:
        clipped = _window_samples(t, yf, *window, is_step)
        if clipped is None:
            return None
        tw, yw = clipped
    w_mean = _time_weighted_mean(tw, yw, is_step)
    w_rms = float(np.sqrt(_time_weighted_mean(tw, yw * yw, is_step)))
    return {
        "full_min": float(np.min(yf)),
        "full_max": float(np.max(yf)),
        "full_mean": _time_weighted_mean(t, yf, is_step),
        "window_min": float(np.min(yw)),
        "window_max": float(np.max(yw)),
        "window_p2p": float(np.max(yw) - np.min(yw)),
        "window_mean": w_mean,
        "window_rms": w_rms,
        "final": float(yf[-1]),
    }


def _rising_edges(t: np.ndarray, b: np.ndarray) -> np.ndarray:
    idx = np.where((b[:-1] == 0) & (b[1:] != 0))[0]
    return t[idx + 1]


def _falling_edges(t: np.ndarray, b: np.ndarray) -> np.ndarray:
    idx = np.where((b[:-1] != 0) & (b[1:] == 0))[0]
    return t[idx + 1]


def _min_deadtime_ns(off_edges: np.ndarray, on_edges: np.ndarray) -> float | None:
    if len(off_edges) == 0 or len(on_edges) == 0:
        return None
    idx = np.searchsorted(on_edges, off_edges, side="left")
    valid = idx < len(on_edges)
    if not np.any(valid):
        return None
    dts = on_edges[idx[valid]] - off_edges[valid]
    return float(np.min(dts) * 1e9)


def _gate_pair_common_axis(
    t_h: np.ndarray,
    h_arr: np.ndarray,
    t_l: np.ndarray,
    l_arr: np.ndarray,
    t_start: float,
    t_stop: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return right-continuous gate states at every transition in a time window."""
    if (not t_h.size or not t_l.size or len(t_h) != len(h_arr) or len(t_l) != len(l_arr)
            or not np.all(np.isfinite(h_arr)) or not np.all(np.isfinite(l_arr))):
        return np.empty(0), np.empty(0, dtype=np.uint8), np.empty(0, dtype=np.uint8)
    lo = max(t_start, float(t_h[0]), float(t_l[0]))
    hi = min(t_stop, float(t_h[-1]), float(t_l[-1]))
    if lo >= hi:
        return np.empty(0), np.empty(0, dtype=np.uint8), np.empty(0, dtype=np.uint8)
    if (lo == t_h[0] and hi == t_h[-1] and np.array_equal(t_h, t_l)
            and np.all(t_h[1:] > t_h[:-1])):
        return t_h, h_arr > 0.5, l_arr > 0.5
    times = np.union1d(
        np.union1d(t_h[(t_h >= lo) & (t_h <= hi)], t_l[(t_l >= lo) & (t_l <= hi)]),
        np.array([lo, hi]),
    )
    h_idx = np.searchsorted(t_h, times, side="right") - 1
    l_idx = np.searchsorted(t_l, times, side="right") - 1
    return times, (h_arr[h_idx] > 0.5).astype(np.uint8), (l_arr[l_idx] > 0.5).astype(np.uint8)


def _analyze_gate_pair(
    t_h: np.ndarray,
    h_arr: np.ndarray,
    t_l: np.ndarray,
    l_arr: np.ndarray,
    mask_h: np.ndarray,
    h_id: str,
    l_id: str,
    window: tuple[float, float] | None = None,
) -> dict:
    if window is None:
        selected = t_h[mask_h]
        if not selected.size:
            raise ValueError("No high-side gate samples in the selected window")
        window = (float(selected[0]), float(selected[-1]))
    tw, hb, lb = _gate_pair_common_axis(t_h, h_arr, t_l, l_arr, *window)
    return _gate_report(tw, hb, lb, h_id, l_id)


def _gate_report(tw, hb, lb, h_id, l_id):
    if not tw.size:
        raise ValueError(f"{h_id}/{l_id}: no common gate observation interval")
    overlap = (hb != 0) & (lb != 0)
    shoot_through = int(np.sum(overlap))
    overlap_s = 0.0
    observed_s = float(tw[-1] - tw[0]) if len(tw) > 1 else 0.0
    if len(tw) > 1:
        overlap_s = float(np.sum(np.diff(tw)[overlap[:-1]]))
    h_rises = _rising_edges(tw, hb)
    h_falls = _falling_edges(tw, hb)
    l_rises = _rising_edges(tw, lb)
    l_falls = _falling_edges(tw, lb)

    freq_hz = None
    if len(h_rises) >= 2:
        periods = np.diff(h_rises)
        mean_period = float(np.mean(periods))
        if mean_period > 0.0:
            freq_hz = 1.0 / mean_period

    duty_h = _time_weighted_mean(tw, hb.astype(np.float64), True)
    duty_l = _time_weighted_mean(tw, lb.astype(np.float64), True)
    return {
        "h_id": h_id,
        "l_id": l_id,
        "shoot_through_samples": shoot_through,
        "shoot_through_duration_s": overlap_s,
        "shoot_through_fraction": overlap_s / observed_s if observed_s > 0.0 else 0.0,
        "h_rising_edges": int(len(h_rises)),
        "switching_freq_hz": freq_hz,
        "duty_h_mean": duty_h,
        "duty_l_mean": duty_l,
        "min_deadtime_red_ns": _min_deadtime_ns(l_falls, h_rises),
        "min_deadtime_fed_ns": _min_deadtime_ns(h_falls, l_rises),
    }


def _analyze_loaded(
    path: Path,
    manifest: dict,
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    t_start: float | None = None,
    t_stop: float | None = None,
    steady_pct: float = 20.0,
    gate_pairs: list[tuple[str, str]] | None = None,
    channels_filter: set[str] | None = None,
    zvs_spec: dict | None = None,
    acdc_spec: dict | None = None,
    cap_spec: dict | None = None,
) -> dict:
    # Share read-only waveform arrays between windows; only this shallow mapping is local.
    signals = dict(signals)
    entries = {e["id"]: e for e in manifest["signals"]}

    axis_starts = [float(axis[0]) for axis in axes.values()]
    axis_stops = [float(axis[-1]) for axis in axes.values()]

    channel_reports: dict[str, dict] = {}
    for sig_id, entry in entries.items():
        if sig_id.startswith("diag/"):
            continue
        if channels_filter and sig_id not in channels_filter:
            continue
        t = axes[entry["axis"]]
        y = signals[sig_id]
        window = _requested_window_bounds(t, t_start, t_stop, steady_pct)
        mask = _window_mask(t, t_start, t_stop, steady_pct)
        is_step = entry.get("kind") == "step" if "kind" in entry else bool(entry.get("is_step", False))
        stats = _channel_stats(t, y, mask, is_step, window)
        if stats is None:
            continue
        channel_reports[sig_id] = {
            "unit": entry.get("unit", ""),
            "group": entry.get("group", ""),
            **stats,
        }

    pairs = list(gate_pairs or [])
    if not pairs:
        for sig_id in entries:
            if sig_id.endswith("_h"):
                cand_l = sig_id[:-2] + "_l"
                if cand_l in entries:
                    pairs.append((sig_id, cand_l))

    gate_reports = []
    for h_id, l_id in pairs:
        if h_id not in entries or l_id not in entries:
            continue
        t_h = axes[entries[h_id]["axis"]]
        t_l = axes[entries[l_id]["axis"]]
        mask_h = _window_mask(t_h, t_start, t_stop, steady_pct)
        window = _requested_window_bounds(t_h, t_start, t_stop, steady_pct)
        gate_reports.append(
            _analyze_gate_pair(t_h, signals[h_id], t_l, signals[l_id], mask_h, h_id, l_id, window)
        )

    solver_health: dict[str, float | int | None] = {}
    for key, alias in (("step_h_s", "step_h_s"), ("newton_iters", "newton_iters"),
                       ("rejected", "rejected_before"), ("lu_refreshed", "lu_refreshed")):
        if alias in signals:
            signals.setdefault(f"diag/{key}", signals[alias])
    if "diag/step_h_s" in signals:
        h_vals = signals["diag/step_h_s"].astype(np.float64, copy=False)
        solver_health["diag_steps"] = int(len(h_vals))
        solver_health["step_h_min_s"] = float(np.min(h_vals))
        solver_health["step_h_median_s"] = float(np.median(h_vals))
        solver_health["step_h_max_s"] = float(np.max(h_vals))
    if "diag/newton_iters" in signals:
        solver_health["newton_iters_max"] = int(np.max(signals["diag/newton_iters"]))
        solver_health["newton_iters_total"] = int(np.sum(signals["diag/newton_iters"]))
    if "diag/rejected" in signals:
        solver_health["rejected_total"] = int(np.sum(signals["diag/rejected"]))
    if "diag/lu_refreshed" in signals:
        solver_health["lu_refresh_count"] = int(np.sum(signals["diag/lu_refreshed"] != 0))

    power_audits: dict = {}
    if zvs_spec or acdc_spec or cap_spec:
        from tools.power_audits import (
            audit_acdc_line_cycle,
            audit_bus_capacitor_ripple,
            audit_zvs_switching,
        )

        if zvs_spec:
            h_id = zvs_spec["pwm_h"]
            vsw_id = zvs_spec["v_sw"]
            isw_id = zvs_spec["i_sw"]
            l_id = zvs_spec.get("pwm_l")
            t_z = axes[entries[h_id]["axis"]]
            m_z = _window_mask(t_z, t_start, t_stop, steady_pct)
            power_audits["zvs"] = audit_zvs_switching(
                t_z[m_z],
                signals[h_id][m_z],
                signals[vsw_id][m_z],
                signals[isw_id][m_z],
                v_bus_v=float(zvs_spec["v_bus_v"]),
                pwm_l=signals[l_id][m_z] if (l_id and l_id in signals) else None,
                coss_eff_f=zvs_spec.get("coss_eff_f"),
                zvs_v_thresh_frac=float(zvs_spec.get("zvs_v_thresh_frac", 0.05)),
                zvs_current_sign=int(zvs_spec.get("zvs_current_sign", -1)),
            ).as_dict()

        if acdc_spec:
            vac_id = acdc_spec["v_ac"]
            iac_id = acdc_spec["i_ac"]
            t_a = axes[entries[vac_id]["axis"]]
            m_a = _window_mask(t_a, t_start, t_stop, steady_pct)
            vb_id = acdc_spec.get("v_bus")
            vp_id = acdc_spec.get("v_bus_pos")
            vn_id = acdc_spec.get("v_bus_neg")
            power_audits["acdc"] = audit_acdc_line_cycle(
                t_a[m_a],
                signals[vac_id][m_a],
                signals[iac_id][m_a],
                line_freq_hz=float(acdc_spec.get("line_freq_hz", 50.0)),
                v_bus=signals[vb_id][m_a] if (vb_id and vb_id in signals) else None,
                v_bus_pos=signals[vp_id][m_a] if (vp_id and vp_id in signals) else None,
                v_bus_neg=signals[vn_id][m_a] if (vn_id and vn_id in signals) else None,
            ).as_dict()

        if cap_spec:
            ic_id = cap_spec["i_cap"]
            t_c = axes[entries[ic_id]["axis"]]
            m_c = _window_mask(t_c, t_start, t_stop, steady_pct)
            power_audits["bus_capacitor"] = audit_bus_capacitor_ripple(
                t_c[m_c],
                signals[ic_id][m_c],
                f_split_hz=float(cap_spec.get("f_split_hz", 2000.0)),
                esr_lf_ohm=float(cap_spec.get("esr_lf_ohm", 0.08)),
                esr_hf_ohm=float(cap_spec.get("esr_hf_ohm", 0.04)),
                r_th_c_per_w=cap_spec.get("r_th_c_per_w"),
            ).as_dict()

    result = {
        "file": str(path),
        "label": manifest.get("label", ""),
        "time_start_s": float(min(axis_starts)),
        "time_stop_s": float(max(axis_stops)),
        "channel_count": len(entries),
        "channels": channel_reports,
        "gate_pairs": gate_reports,
        "solver_health": solver_health,
    }
    if power_audits:
        result["power_audits"] = power_audits
    return result


def analyze_wfs(
    path: Path,
    t_start: float | None = None,
    t_stop: float | None = None,
    steady_pct: float = 20.0,
    gate_pairs: list[tuple[str, str]] | None = None,
    channels_filter: set[str] | None = None,
    zvs_spec: dict | None = None,
    acdc_spec: dict | None = None,
    cap_spec: dict | None = None,
) -> dict:
    manifest, axes, signals = _load_wfs(path)
    return _analyze_loaded(
        path, manifest, axes, signals, t_start=t_start, t_stop=t_stop, steady_pct=steady_pct,
        gate_pairs=gate_pairs, channels_filter=channels_filter,
        zvs_spec=zvs_spec, acdc_spec=acdc_spec, cap_spec=cap_spec,
    )


_WINDOW_REQUEST_KEYS = {
    "id", "t_start", "t_stop", "steady_pct", "gate_pairs", "channels_filter",
    "zvs_spec", "acdc_spec", "cap_spec",
}


def _normalize_window_requests(requests: list[dict]) -> list[dict]:
    if not isinstance(requests, list) or not requests:
        raise ValueError("window requests must be a non-empty list")
    normalized: list[dict] = []
    seen: set[str] = set()
    for index, request in enumerate(requests):
        if not isinstance(request, dict):
            raise ValueError(f"window request {index} must be an object")
        unknown = sorted(set(request) - _WINDOW_REQUEST_KEYS)
        if unknown:
            raise ValueError(f"window request {index}: unknown field(s) {', '.join(unknown)}")
        request_id = request.get("id")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError(f"window request {index}: a non-empty 'id' is required")
        if request_id in seen:
            raise ValueError(f"window request {index}: duplicate id {request_id!r}")
        seen.add(request_id)
        pairs = request.get("gate_pairs")
        if pairs is not None:
            if not isinstance(pairs, (list, tuple)):
                raise ValueError(f"window request {request_id!r}: gate_pairs must be a list")
            checked = []
            for pair in pairs:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(
                        isinstance(item, str) and item for item in pair):
                    raise ValueError(f"window request {request_id!r}: invalid gate pair {pair!r}")
                checked.append((pair[0], pair[1]))
            request = {**request, "gate_pairs": checked}
        channels = request.get("channels_filter")
        if channels is not None:
            if isinstance(channels, str) or not all(isinstance(item, str) for item in channels):
                raise ValueError(f"window request {request_id!r}: channels_filter must be a list of IDs")
            request = {**request, "channels_filter": set(channels)}
        normalized.append(request)
    return normalized


def analyze_wfs_windows(
    path: Path,
    requests: list[dict],
    *,
    t_start: float | None = None,
    t_stop: float | None = None,
    steady_pct: float = 20.0,
    gate_pairs: list[tuple[str, str]] | None = None,
    channels_filter: set[str] | None = None,
    zvs_spec: dict | None = None,
    acdc_spec: dict | None = None,
    cap_spec: dict | None = None,
) -> dict:
    """Analyze several windows of one archive from a single parse.

    Per-request fields override the shared defaults. Results keep request order and each
    entry carries its request id alongside the exact single-window report fields.
    """
    normalized = _normalize_window_requests(requests)
    manifest, axes, signals = _load_wfs(path)
    results = []
    for request in normalized:
        report = _analyze_loaded(
            path, manifest, axes, signals,
            t_start=request.get("t_start", t_start),
            t_stop=request.get("t_stop", t_stop),
            steady_pct=request.get("steady_pct", steady_pct),
            gate_pairs=request.get("gate_pairs", gate_pairs),
            channels_filter=request.get("channels_filter", channels_filter),
            zvs_spec=request.get("zvs_spec", zvs_spec),
            acdc_spec=request.get("acdc_spec", acdc_spec),
            cap_spec=request.get("cap_spec", cap_spec),
        )
        results.append({"id": request["id"], **report})
    return {
        "file": str(path),
        "window_count": len(results),
        "window_ids": [request["id"] for request in normalized],
        "results": results,
    }


def _print_text_report(rep: dict) -> None:
    print(f"WFS: {rep['file']} ({rep['label']})")
    print(f"Time: [{rep['time_start_s']:.6g}, {rep['time_stop_s']:.6g}] s, Channels: {rep['channel_count']}")
    print("\n[Channels]")
    for cid, s in rep["channels"].items():
        unit = f" {s['unit']}" if s["unit"] else ""
        print(
            f"  {cid:<16} full=[{s['full_min']:.4g}, {s['full_max']:.4g}]{unit}  "
            f"win_mean={s['window_mean']:.5g}{unit}  win_pp={s['window_p2p']:.4g}{unit}  "
            f"final={s['final']:.5g}{unit}"
        )
    if rep["gate_pairs"]:
        print("\n[Gate Pairs]")
        for g in rep["gate_pairs"]:
            freq_khz = (g["switching_freq_hz"] / 1e3) if g["switching_freq_hz"] else 0.0
            red = f"{g['min_deadtime_red_ns']:.1f} ns" if g["min_deadtime_red_ns"] is not None else "n/a"
            fed = f"{g['min_deadtime_fed_ns']:.1f} ns" if g["min_deadtime_fed_ns"] is not None else "n/a"
            print(
                f"  {g['h_id']}/{g['l_id']}: shoot_through={g['shoot_through_samples']}, "
                f"f_sw={freq_khz:.3f} kHz, duty_h={g['duty_h_mean']:.4f}, "
                f"min_RED={red}, min_FED={fed}"
            )
    if rep["solver_health"]:
        sh = rep["solver_health"]
        print("\n[Solver Health]")
        print(
            f"  diag_steps={sh.get('diag_steps', 0)}, "
            f"h=[{sh.get('step_h_min_s', 0.0):.3e}, med={sh.get('step_h_median_s', 0.0):.3e}, {sh.get('step_h_max_s', 0.0):.3e}] s, "
            f"newton_max={sh.get('newton_iters_max', 0)}, rejected={sh.get('rejected_total', 0)}, "
            f"lu_refresh={sh.get('lu_refresh_count', 0)}"
        )


    if rep.get("power_audits"):
        pa = rep["power_audits"]
        print("\n[Power Audits]")
        if "zvs" in pa:
            z = pa["zvs"]
            margin = f"{z['zvs_charge_margin_pct']:.1f}%" if z["zvs_charge_margin_pct"] is not None else "n/a"
            print(
                f"  ZVS: regime={z['regime']}, ratio={z['zvs_achieved_ratio']*100:.1f}% "
                f"({z['zvs_achieved_edges']}/{z['edges_analyzed']}), "
                f"Vds_on_mean={z['v_ds_turn_on_mean_v']:.2f} V, charge_margin={margin}"
            )
        if "acdc" in pa:
            a = pa["acdc"]
            np_str = (
                f", Vienna_NP_max={a['vienna_neutral_imbalance_max_v']:.2f} V"
                if a["vienna_neutral_imbalance_max_v"] is not None
                else ""
            )
            print(
                f"  AC-DC ({a['line_freq_hz']:.0f} Hz, {a['cycles_analyzed']} cyc): "
                f"PF={a['power_factor']:.4f}, DPF={a['displacement_pf']:.4f}, "
                f"iTHD={a['i_thd_pct']:.2f}%, h3={a['harmonics_pct'].get('h3_pct', 0.0):.2f}%, "
                f"h5={a['harmonics_pct'].get('h5_pct', 0.0):.2f}%{np_str}"
            )
        if "bus_capacitor" in pa:
            c = pa["bus_capacitor"]
            dt_str = f", dT={c['delta_t_c']:.1f} C" if c["delta_t_c"] is not None else ""
            print(
                f"  Bus Cap: I_tot={c['i_total_rms_a']:.2f} A "
                f"(LF={c['i_lf_rms_a']:.2f} A, HF={c['i_hf_rms_a']:.2f} A), "
                f"loss={c['total_loss_w']:.2f} W{dt_str}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze SIM_YS .wfs waveform archives headlessly.")
    parser.add_argument("wfs_path", type=Path, help="Path to .wfs archive")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--t-start", type=float, default=None, help="Analysis window start (s)")
    parser.add_argument("--t-stop", type=float, default=None, help="Analysis window stop (s)")
    parser.add_argument("--steady-pct", type=float, default=20.0,
                        help="Trailing %% of run used when --t-start/--t-stop are omitted (default: 20)")
    parser.add_argument("--gate-pair", action="append", default=[],
                        help="Complementary gate pair H_ID,L_ID (repeatable)")
    parser.add_argument("--channels", type=str, default="", help="Comma-separated channel IDs to include")
    parser.add_argument("--zvs-json", type=str, default="", help="JSON spec for DC-DC ZVS audit")
    parser.add_argument("--acdc-json", type=str, default="", help="JSON spec for AC-DC line-cycle/Vienna audit")
    parser.add_argument("--cap-json", type=str, default="", help="JSON spec for bus capacitor LF/HF ripple audit")
    parser.add_argument("--windows-json", type=str, default="",
                        help="JSON list of window requests (id + optional window/override fields); parse the WFS once")
    args = parser.parse_args(argv)

    pairs: list[tuple[str, str]] = []
    for item in args.gate_pair:
        parts = [p.strip() for p in item.split(",")]
        if len(parts) != 2 or not parts[0] or not parts[1]:
            print(f"Invalid --gate-pair '{item}', expected H_ID,L_ID", file=sys.stderr)
            return 2
        pairs.append((parts[0], parts[1]))

    ch_filter = {c.strip() for c in args.channels.split(",") if c.strip()} if args.channels else None
    shared = {
        "t_start": args.t_start,
        "t_stop": args.t_stop,
        "steady_pct": args.steady_pct,
        "gate_pairs": pairs or None,
        "channels_filter": ch_filter,
        "zvs_spec": json.loads(args.zvs_json) if args.zvs_json else None,
        "acdc_spec": json.loads(args.acdc_json) if args.acdc_json else None,
        "cap_spec": json.loads(args.cap_json) if args.cap_json else None,
    }
    if args.windows_json:
        try:
            requests = json.loads(args.windows_json)
        except ValueError as exc:
            print(f"Invalid --windows-json: {exc}", file=sys.stderr)
            return 2
        try:
            batch = analyze_wfs_windows(args.wfs_path, requests, **shared)
        except ValueError as exc:
            print(f"Invalid window request: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(batch, indent=2, ensure_ascii=False))
        else:
            for result in batch["results"]:
                print(f"\n=== window {result['id']} ===")
                _print_text_report(result)
        return 0
    report = analyze_wfs(args.wfs_path, **shared)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_text_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
