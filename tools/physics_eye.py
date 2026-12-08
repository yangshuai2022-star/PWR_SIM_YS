#!/usr/bin/env python3
"""Physics Eye: extract semantic power-electronics phenomena from switching waveforms."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from tools.analyze_wfs import _load_wfs


def _pick_signal(signals: dict[str, np.ndarray], entries: dict[str, dict], axes: dict[str, np.ndarray],
                 candidates: tuple[str, ...]) -> tuple[np.ndarray | None, np.ndarray | None]:
    for name in candidates:
        y = signals.get(name)
        entry = entries.get(name)
        if y is not None and entry is not None and y.size:
            t = axes.get(entry["axis"])
            if t is not None and t.size == y.size:
                return t, y
    return None, None


def _conduction_analysis(t: np.ndarray, il: np.ndarray, window: tuple[float, float]) -> tuple[str, float]:
    mask = (t >= window[0]) & (t <= window[1])
    seg = il[mask] if np.count_nonzero(mask) >= 16 else il
    if seg.size < 4:
        return "UNKNOWN", 0.0
    peak = float(np.max(np.abs(seg)))
    thresh = max(0.02 * peak, 0.05)
    dcm_pct = float(100.0 * np.count_nonzero(np.abs(seg) <= thresh) / seg.size)
    if dcm_pct >= 5.0:
        return "DCM", round(dcm_pct, 2)
    if dcm_pct >= 0.5:
        return "BCM", round(dcm_pct, 2)
    return "CCM", round(dcm_pct, 2)


def _subharmonic_analysis(
    t_il: np.ndarray, il: np.ndarray, t_gate: np.ndarray | None, gate: np.ndarray | None,
    window: tuple[float, float],
) -> tuple[bool, float]:
    if t_gate is None or gate is None:
        return False, 0.0
    gmask = (t_gate >= window[0]) & (t_gate <= window[1])
    tg = t_gate[gmask]
    gg = gate[gmask] > 0.5
    if tg.size < 8:
        return False, 0.0
    rise_idx = np.flatnonzero(~gg[:-1] & gg[1:]) + 1
    if rise_idx.size < 7:
        return False, 0.0

    peaks: list[float] = []
    p2ps: list[float] = []
    for k in range(rise_idx.size - 1):
        t0, t1 = tg[rise_idx[k]], tg[rise_idx[k + 1]]
        if t1 <= t0:
            continue
        im = (t_il >= t0) & (t_il <= t1)
        seg = il[im]
        if seg.size < 2:
            continue
        peaks.append(float(np.max(seg)))
        p2ps.append(float(np.max(seg) - np.min(seg)))
    if len(peaks) < 6:
        return False, 0.0

    diffs = np.diff(np.asarray(peaks, dtype=float))
    nonzero = np.abs(diffs) > 1e-6
    if np.count_nonzero(nonzero) < 4:
        return False, 0.0
    alt_pairs = np.sum((diffs[:-1] * diffs[1:]) < 0.0)
    alt_frac = float(alt_pairs) / float(len(diffs) - 1)
    med_pp = max(float(np.median(p2ps)), 1e-6)
    ratio = float(np.median(np.abs(diffs))) / med_pp
    detected = bool(alt_frac >= 0.65 and ratio >= 0.15)
    return detected, round(ratio, 4)


def _ringing_analysis(
    t: np.ndarray, vout: np.ndarray, window: tuple[float, float], load_step_t_s: float | None,
) -> tuple[float | None, float | None]:
    if load_step_t_s is not None:
        mask = (t >= load_step_t_s) & (t <= min(window[1], load_step_t_s + max(5e-4, window[1] - load_step_t_s)))
    else:
        mask = (t >= t[0]) & (t <= t[-1])
    tw = t[mask]
    vw = vout[mask]
    if tw.size < 20:
        return None, None

    tail = max(4, vw.size // 5)
    v_ref = float(np.mean(vw[-tail:]))
    err = vw - v_ref
    abs_peaks_idx = np.flatnonzero((err[1:-1] >= err[:-2]) & (err[1:-1] > err[2:])) + 1
    neg_peaks_idx = np.flatnonzero((err[1:-1] <= err[:-2]) & (err[1:-1] < err[2:])) + 1
    min_amp = max(0.015 * max(abs(v_ref), 1.0), 0.05)

    for idx_arr in (abs_peaks_idx, neg_peaks_idx):
        amps = np.abs(err[idx_arr])
        keep = idx_arr[amps >= min_amp]
        if keep.size < 2:
            continue
        # Inspect first two dominant consecutive oscillation extrema
        a1, a2 = float(abs(err[keep[0]])), float(abs(err[keep[1]]))
        dt = float(tw[keep[1]] - tw[keep[0]])
        if dt <= 0.0 or a1 <= a2 or a2 <= 0.0:
            continue
        fd = 1.0 / dt
        delta = math.log(a1 / a2)
        zeta = delta / math.sqrt(4.0 * math.pi * math.pi + delta * delta)
        if 10.0 <= fd <= 5e6 and 0.0 <= zeta < 0.8:
            return round(fd, 2), round(zeta, 4)
    return None, None


def _zvs_analysis(
    t_gate: np.ndarray, gate: np.ndarray, t_vsw: np.ndarray, vsw: np.ndarray,
    window: tuple[float, float], vin_v: float | None, vsw_is_vds: bool,
) -> tuple[int, float | None]:
    gmask = (t_gate >= window[0]) & (t_gate <= window[1])
    tg = t_gate[gmask]
    gg = gate[gmask] > 0.5
    if tg.size < 6 or t_vsw.size < 6:
        return 0, None
    rise_idx = np.flatnonzero(~gg[:-1] & gg[1:]) + 1
    if rise_idx.size == 0:
        return 0, None

    ref_v = float(vin_v) if (vin_v is not None and vin_v > 1.0) else float(np.max(vsw))
    if ref_v <= 1.0:
        return 0, None
    thresh = 0.30 * ref_v

    losses = 0
    max_vds = 0.0
    for idx in rise_idx:
        t_edge = float(tg[idx])
        pos = int(np.searchsorted(t_vsw, t_edge, side="left")) - 1
        pos = max(0, min(pos, vsw.size - 1))
        val = float(vsw[pos])
        vds = val if vsw_is_vds else max(0.0, ref_v - val)
        if vds > max_vds:
            max_vds = vds
        if vds > thresh:
            losses += 1
    return losses, round(max_vds, 3)


def analyze_physics_eye(
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    entries: dict[str, dict],
    steady_window: tuple[float, float],
    *,
    load_step_t_s: float | None = None,
    vin_v: float | None = None,
) -> dict[str, Any]:
    """Summarize physical converter behavior into compact tags and parameters."""
    findings: list[str] = []
    result: dict[str, Any] = {
        "conduction_mode": "UNKNOWN",
        "dcm_pct": 0.0,
        "subharmonic_detected": False,
        "subharmonic_ratio": 0.0,
        "zvs_loss_count": 0,
        "findings": findings,
    }

    t_il, il = _pick_signal(signals, entries, axes, ("il_a", "il", "inductor_i"))
    t_gate, gate = _pick_signal(signals, entries, axes, ("pwm_h", "q1_gate"))
    t_vout, vout = _pick_signal(signals, entries, axes, ("vout_v", "vout"))

    if t_il is not None and il is not None:
        mode, dcm_pct = _conduction_analysis(t_il, il, steady_window)
        result["conduction_mode"] = mode
        result["dcm_pct"] = dcm_pct
        if mode == "DCM":
            findings.append("DCM_CONDUCTION")
        elif mode == "BCM":
            findings.append("BCM_BOUNDARY")

        sub_det, sub_ratio = _subharmonic_analysis(t_il, il, t_gate, gate, steady_window)
        result["subharmonic_detected"] = sub_det
        result["subharmonic_ratio"] = sub_ratio
        if sub_det:
            findings.append("SUBHARMONIC_OSCILLATION")

    if t_vout is not None and vout is not None:
        ring_hz, zeta = _ringing_analysis(t_vout, vout, steady_window, load_step_t_s)
        if ring_hz is not None and zeta is not None:
            result["ringing_hz"] = ring_hz
            result["ringing_damping_ratio"] = zeta
            if zeta < 0.35:
                findings.append("UNDERDAMPED_RINGING")

    vsw_name = next((k for k in ("vds_v", "vsw_v", "vsw") if k in signals), None)
    if t_gate is not None and gate is not None and vsw_name is not None:
        t_vsw, vsw = _pick_signal(signals, entries, axes, (vsw_name,))
        if t_vsw is not None and vsw is not None:
            losses, max_vds = _zvs_analysis(
                t_gate, gate, t_vsw, vsw, steady_window, vin_v, vsw_is_vds=(vsw_name == "vds_v"),
            )
            result["zvs_loss_count"] = losses
            if max_vds is not None:
                result["zvs_turnon_vds_max_v"] = max_vds
            if losses > 0:
                findings.append("HARD_SWITCHING_ZVS_LOSS")

    result["findings"] = findings[:5]
    return result


def analyze_wfs_physics(
    wfs_path: Path,
    steady_window: tuple[float, float] | None = None,
    *,
    load_step_t_s: float | None = None,
    vin_v: float | None = None,
) -> dict[str, Any]:
    manifest, axes, signals = _load_wfs(Path(wfs_path))
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    start = min(float(t[0]) for t in axes.values() if t.size)
    stop = max(float(t[-1]) for t in axes.values() if t.size)
    window = steady_window or (stop - 0.2 * (stop - start), stop)
    return analyze_physics_eye(
        axes, signals, entries, window, load_step_t_s=load_step_t_s, vin_v=vin_v,
    )
