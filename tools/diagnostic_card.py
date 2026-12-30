#!/usr/bin/env python3
"""Headless 4-panel multimodal diagnostic PNG card renderer for SIM_YS Agents.

Uses PySide6 ``QImage`` + ``QPainter`` (zero matplotlib/PIL dependency) to turn
any `.wfs` archive or `run:<id>` handle into a single crisp 960x540 dark-themed
engineering summary card:

- Header: verdict pill, target/run handle, ROI badge, window span, sample count
- Panel 1 (Top-Left): Target ROI zoom (peak-preserving <= 400 pts + gate strip)
- Panel 2 (Top-Right): Steady-state 2-3 cycle reference
- Panel 3 (Bottom-Left): Auto-selected deep view (Cycle Overlay / X-Y / Overview)
- Panel 4 (Bottom-Right): Quantitative stats, gate summary, sub-harmonic & events
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scope"):
    _t = str(_p)
    if _t not in sys.path:
        sys.path.insert(0, _t)

from tools.agent_context import (
    _archive_span,
    _compact_gate_summary,
    _is_step_entry,
    _peak_preserving_indices,
    _read_trace,
    _resolve_crime_scene,
    _resolve_target,
    _resolve_window,
    _window_stats_map,
    detect_rois,
    select_primary_signals,
)
from tools.analyze_wfs import _gate_pair_common_axis, _load_wfs, _window_samples

BG = "#0f172a"
PANEL_BG = "#162032"
BORDER = "#2b3a4f"
GRID = "#223047"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"
CYAN = "#4fdcc4"
AMBER = "#ff9f1c"
RED = "#ff5c77"
GREEN = "#4ce08a"
MAGENTA = "#e879f9"

_VERDICT_COLORS = {
    "PASS": "#16a34a",
    "OK_CAPTURE": "#0d9488",
    "CHECK": "#d97706",
    "FAIL_SPEC": "#d97706",
    "FAIL_SAFETY": "#dc2626",
    "FAIL_SOLVER": "#b91c1c",
}


def _ensure_qt_app():
    from PySide6 import QtCore, QtWidgets

    app = QtCore.QCoreApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication([])
    return app


def _fmt_eng(value: float | None, unit: str = "") -> str:
    if value is None or not math.isfinite(float(value)):
        return "—"
    v = float(value)
    if v == 0.0:
        return f"0{unit}"
    for scale, pfx in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p")):
        if abs(v) >= scale:
            return f"{v / scale:.4g}{pfx}{unit}"
    return f"{v:.3e}{unit}"


def _draw_panel_frame(painter, rect, title: str, subtitle: str = "") -> Any:
    from PySide6 import QtCore, QtGui

    painter.save()
    painter.setBrush(QtGui.QColor(PANEL_BG))
    painter.setPen(QtGui.QPen(QtGui.QColor(BORDER), 1.0))
    painter.drawRoundedRect(rect, 6, 6)

    font_t = QtGui.QFont("Menlo", 9)
    font_t.setBold(True)
    painter.setFont(font_t)
    painter.setPen(QtGui.QColor(TEXT))
    painter.drawText(int(rect.left() + 10), int(rect.top() + 18), title)
    if subtitle:
        font_s = QtGui.QFont("Menlo", 8)
        painter.setFont(font_s)
        painter.setPen(QtGui.QColor(MUTED))
        painter.drawText(
            QtCore.QRectF(rect.left() + 10, rect.top() + 6, rect.width() - 20, 16),
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
            subtitle,
        )
    painter.restore()
    return QtCore.QRectF(rect.left() + 44, rect.top() + 28, rect.width() - 56, rect.height() - 48)


def _draw_grid(painter, plot_rect, x_min: float, x_max: float, y_min: float, y_max: float, x_unit: str = "µs"):
    from PySide6 import QtCore, QtGui

    painter.save()
    painter.fillRect(plot_rect, QtGui.QColor("#0d1522"))
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    painter.setPen(QtGui.QPen(QtGui.QColor(GRID), 0.75, QtCore.Qt.PenStyle.DotLine))
    for i in range(5):
        fx = i / 4.0
        px = plot_rect.left() + fx * plot_rect.width()
        painter.drawLine(QtCore.QPointF(px, plot_rect.top()), QtCore.QPointF(px, plot_rect.bottom()))
    for j in range(5):
        fy = j / 4.0
        py = plot_rect.top() + fy * plot_rect.height()
        painter.drawLine(QtCore.QPointF(plot_rect.left(), py), QtCore.QPointF(plot_rect.right(), py))

    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    painter.setPen(QtGui.QColor("#334155"))
    painter.drawRect(plot_rect)

    font = QtGui.QFont("Menlo", 7)
    painter.setFont(font)
    painter.setPen(QtGui.QColor(MUTED))
    painter.drawText(
        QtCore.QRectF(plot_rect.left() - 42, plot_rect.top() - 4, 38, 12),
        QtCore.Qt.AlignmentFlag.AlignRight,
        f"{y_max:.3g}",
    )
    painter.drawText(
        QtCore.QRectF(plot_rect.left() - 42, plot_rect.bottom() - 8, 38, 12),
        QtCore.Qt.AlignmentFlag.AlignRight,
        f"{y_min:.3g}",
    )
    painter.drawText(
        QtCore.QRectF(plot_rect.left(), plot_rect.bottom() + 3, 90, 12),
        QtCore.Qt.AlignmentFlag.AlignLeft,
        f"{x_min:.4g}{x_unit}",
    )
    painter.drawText(
        QtCore.QRectF(plot_rect.right() - 90, plot_rect.bottom() + 3, 90, 12),
        QtCore.Qt.AlignmentFlag.AlignRight,
        f"{x_max:.4g}{x_unit}",
    )
    painter.restore()


def _draw_polyline(painter, plot_rect, xs: np.ndarray, ys: np.ndarray, x_lo: float, x_hi: float, y_lo: float, y_hi: float, color: str, width: float = 1.5):
    from PySide6 import QtCore, QtGui

    if xs.size < 2 or x_hi <= x_lo or y_hi <= y_lo:
        return
    painter.save()
    painter.setClipRect(plot_rect)
    painter.setPen(QtGui.QPen(QtGui.QColor(color), width))
    path = QtGui.QPainterPath()
    started = False
    sx = plot_rect.width() / (x_hi - x_lo)
    sy = plot_rect.height() / (y_hi - y_lo)
    for xv, yv in zip(xs, ys):
        if not (math.isfinite(xv) and math.isfinite(yv)):
            started = False
            continue
        px = plot_rect.left() + (float(xv) - x_lo) * sx
        py = plot_rect.bottom() - (float(yv) - y_lo) * sy
        if not started:
            path.moveTo(px, py)
            started = True
        else:
            path.lineTo(px, py)
    painter.drawPath(path)
    painter.restore()


def _draw_time_panel(
    painter,
    rect,
    title: str,
    entries: dict[str, dict[str, Any]],
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    analog_ids: list[str],
    lo: float,
    hi: float,
    *,
    anchor_s: float | None = None,
) -> None:
    from PySide6 import QtCore, QtGui

    span = max(1e-12, hi - lo)
    scale, x_unit = (1e3, "ms") if span >= 5e-4 else (1e6, "µs")
    sub = f"{lo * 1e3:.4g}–{hi * 1e3:.4g} ms"
    plot_rect = _draw_panel_frame(painter, rect, title, sub)

    traces = []
    y_vals = []
    for sid in analog_ids[:2]:
        ent = entries[sid]
        t = axes[ent["axis"]]
        y = signals[sid]
        i0 = max(0, int(t.searchsorted(lo, side="left")))
        i1 = min(len(t), int(t.searchsorted(hi, side="right")))
        if i1 - i0 < 2:
            i0 = max(0, i0 - 1)
            i1 = min(len(t), i1 + 1)
        if i1 - i0 < 2:
            continue
        idx = _peak_preserving_indices(y, i0, i1, 360)
        xs = (t[idx] - lo) * scale
        ys = y[idx].astype(np.float64, copy=False)
        fin = ys[np.isfinite(ys)]
        if fin.size:
            y_vals.extend([float(fin.min()), float(fin.max())])
            traces.append((sid, xs, ys))

    if not y_vals:
        _draw_grid(painter, plot_rect, 0.0, span * scale, 0.0, 1.0, x_unit)
        return

    y_lo, y_hi = min(y_vals), max(y_vals)
    pad = max(1e-6, 0.08 * (y_hi - y_lo))
    y_lo -= pad
    y_hi += pad
    _draw_grid(painter, plot_rect, 0.0, span * scale, y_lo, y_hi, x_unit)

    # Subtle bottom gate activity strip & red shoot-through highlight
    gate_pairs = [(h, h[:-2] + "_l") for h in sorted(entries) if h.endswith("_h") and (h[:-2] + "_l") in entries]
    if gate_pairs:
        gh, gl = gate_pairs[0]
        th, tl = axes[entries[gh]["axis"]], axes[entries[gl]["axis"]]
        gw0, gw1 = max(lo, float(th[0]), float(tl[0])), min(hi, float(th[-1]), float(tl[-1]))
        if gw1 > gw0:
            gt, hc, lc = _gate_pair_common_axis(th, signals[gh], tl, signals[gl], gw0, gw1)
            if gt.size >= 2:
                strip_h = 8.0
                sy0 = plot_rect.bottom() - strip_h - 1
                ov = (hc > 0.5) & (lc > 0.5)
                hi_mask = hc > 0.5
                step = max(1, len(gt) // 400)
                for k in range(0, len(gt) - step, step):
                    x0 = plot_rect.left() + ((float(gt[k]) - lo) / span) * plot_rect.width()
                    x1 = plot_rect.left() + ((float(gt[min(len(gt) - 1, k + step)]) - lo) / span) * plot_rect.width()
                    seg_ov = bool(np.any(ov[k : k + step]))
                    seg_hi = bool(np.any(hi_mask[k : k + step]))
                    if seg_ov:
                        painter.fillRect(QtCore.QRectF(x0, plot_rect.top(), max(2.0, x1 - x0), plot_rect.height()), QtGui.QColor(255, 92, 119, 55))
                        painter.fillRect(QtCore.QRectF(x0, sy0, max(2.0, x1 - x0), strip_h), QtGui.QColor(RED))
                    elif seg_hi:
                        painter.fillRect(QtCore.QRectF(x0, sy0, max(1.0, x1 - x0), strip_h), QtGui.QColor(79, 220, 196, 85))

    # Draw primary analog traces
    colors = (CYAN, AMBER)
    legend_x = plot_rect.left() + 6
    for idx_t, (sid, xs, ys) in enumerate(traces):
        c = colors[idx_t % len(colors)]
        _draw_polyline(painter, plot_rect, xs, ys, 0.0, span * scale, y_lo, y_hi, c, width=1.6)
        painter.setFont(QtGui.QFont("Menlo", 7))
        painter.setPen(QtGui.QColor(c))
        painter.drawText(int(legend_x), int(plot_rect.top() + 11), sid)
        legend_x += 72

    if anchor_s is not None and lo <= anchor_s <= hi:
        ax = plot_rect.left() + ((anchor_s - lo) / span) * plot_rect.width()
        painter.save()
        painter.setPen(QtGui.QPen(QtGui.QColor(RED), 1.2, QtCore.Qt.PenStyle.DashLine))
        painter.drawLine(QtCore.QPointF(ax, plot_rect.top()), QtCore.QPointF(ax, plot_rect.bottom()))
        painter.restore()


def _draw_deep_panel(
    painter,
    rect,
    entries: dict[str, dict[str, Any]],
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    analog_ids: list[str],
    lo: float,
    hi: float,
    steady_lo: float,
    steady_hi: float,
    t0: float,
    t1: float,
) -> tuple[str, dict[str, Any]]:
    from PySide6 import QtCore, QtGui
    from scope.waveform_scope.power_analysis import compute_cycle_overlay, compute_cycle_trends, compute_xy_trajectory

    meta: dict[str, Any] = {}
    trig_key = next((k for k in sorted(entries) if k.endswith("_h") or "pwm" in k.lower()), None)
    sig_key = analog_ids[0] if analog_ids else None

    # Mode 1: Cycle Overlay / Persistence
    if trig_key is not None and sig_key is not None:
        for w_lo, w_hi, label in ((lo, hi, "ROI"), (steady_lo, steady_hi, "Steady")):
            try:
                ov = compute_cycle_overlay(
                    axes[entries[sig_key]["axis"]],
                    signals[sig_key],
                    axes[entries[trig_key]["axis"]],
                    signals[trig_key],
                    w_lo,
                    w_hi,
                    is_step_trig=_is_step_entry(entries[trig_key], signals[trig_key]),
                    max_cycles=60,
                    grid_points=256,
                )
                if ov["n_cycles"] >= 2:
                    plot_rect = _draw_panel_frame(
                        painter,
                        rect,
                        f"Cycle Overlay · {sig_key}",
                        f"{ov['n_cycles']} cyc ({label}) · spread {_fmt_eng(ov['spread_max'])}",
                    )
                    scale, x_unit = (1e9, "ns") if ov["period_s"] < 1e-6 else (1e6, "µs")
                    t_ax = ov["t_rel_s"] * scale
                    fin_vals = np.r_[ov["env_min"][np.isfinite(ov["env_min"])], ov["env_max"][np.isfinite(ov["env_max"])]]
                    y_lo, y_hi = (float(fin_vals.min()), float(fin_vals.max())) if fin_vals.size else (0.0, 1.0)
                    pad = max(1e-6, 0.08 * (y_hi - y_lo))
                    y_lo -= pad
                    y_hi += pad
                    _draw_grid(painter, plot_rect, float(t_ax[0]), float(t_ax[-1]), y_lo, y_hi, x_unit)

                    # Translucent individual cycles
                    for row in ov["display_traces"]:
                        _draw_polyline(painter, plot_rect, t_ax, row, float(t_ax[0]), float(t_ax[-1]), y_lo, y_hi, "#60a5fa44", width=1.0)
                    _draw_polyline(painter, plot_rect, t_ax, ov["env_min"], float(t_ax[0]), float(t_ax[-1]), y_lo, y_hi, AMBER, width=1.1)
                    _draw_polyline(painter, plot_rect, t_ax, ov["env_max"], float(t_ax[0]), float(t_ax[-1]), y_lo, y_hi, AMBER, width=1.1)
                    _draw_polyline(painter, plot_rect, t_ax, ov["env_median"], float(t_ax[0]), float(t_ax[-1]), y_lo, y_hi, CYAN, width=2.0)

                    # Also capture quick sub-harmonic indicator for Panel 4
                    try:
                        tr = compute_cycle_trends(
                            axes[entries[sig_key]["axis"]],
                            signals[sig_key],
                            axes[entries[trig_key]["axis"]],
                            signals[trig_key],
                            w_lo,
                            w_hi,
                            is_step_trig=_is_step_entry(entries[trig_key], signals[trig_key]),
                        )
                        meta["odd_even_delta"] = tr["summary"].get("odd_even_peak_delta")
                        meta["subharmonic_ratio"] = tr["summary"].get("subharmonic_ratio")
                    except Exception:
                        pass
                    return "cycle_overlay", meta
            except Exception:
                continue

    # Mode 2: X-Y Trajectory
    if len(analog_ids) >= 2:
        xk, yk = analog_ids[0], analog_ids[1]
        try:
            xy = compute_xy_trajectory(
                axes[entries[xk]["axis"]],
                signals[xk],
                axes[entries[yk]["axis"]],
                signals[yk],
                lo,
                hi,
                max_points=600,
            )
            plot_rect = _draw_panel_frame(
                painter,
                rect,
                f"X-Y Trajectory · {xk} vs {yk}",
                f"area {_fmt_eng(xy['loop_area'])}",
            )
            px, py = xy["plot_x"], xy["plot_y"]
            fx, fy = px[np.isfinite(px)], py[np.isfinite(py)]
            x_lo, x_hi = float(fx.min()), float(fx.max())
            y_lo, y_hi = float(fy.min()), float(fy.max())
            px_pad = max(1e-6, 0.08 * (x_hi - x_lo))
            py_pad = max(1e-6, 0.08 * (y_hi - y_lo))
            x_lo -= px_pad
            x_hi += px_pad
            y_lo -= py_pad
            y_hi += py_pad
            _draw_grid(painter, plot_rect, x_lo, x_hi, y_lo, y_hi, "")

            n_segs = min(8, max(1, len(px) - 1))
            edges = np.linspace(0, len(px) - 1, n_segs + 1).round().astype(int)
            ramp = ("#4fdcc4", "#5be1a8", "#a8e06c", "#ffd166", "#ffb347", "#ff8b6b", "#f472b6", "#e879f9")
            for s_idx in range(n_segs):
                a, b = int(edges[s_idx]), int(edges[s_idx + 1]) + 1
                if b - a >= 2:
                    _draw_polyline(painter, plot_rect, px[a:b], py[a:b], x_lo, x_hi, y_lo, y_hi, ramp[s_idx % len(ramp)], width=1.6)
            return "xy_trajectory", meta
        except Exception:
            pass

    # Mode 3: Full-capture overview fallback
    plot_rect = _draw_panel_frame(painter, rect, "Full Capture Overview", f"{t0 * 1e3:.3g}–{t1 * 1e3:.3g} ms")
    if sig_key is not None:
        ent = entries[sig_key]
        t, y = axes[ent["axis"]], signals[sig_key]
        idx = _peak_preserving_indices(y, 0, len(y), 360)
        xs = (t[idx] - t0) * 1e3
        ys = y[idx].astype(np.float64, copy=False)
        fin = ys[np.isfinite(ys)]
        y_lo, y_hi = (float(fin.min()), float(fin.max())) if fin.size else (0.0, 1.0)
        pad = max(1e-6, 0.08 * (y_hi - y_lo))
        _draw_grid(painter, plot_rect, 0.0, max(1e-9, (t1 - t0) * 1e3), y_lo - pad, y_hi + pad, "ms")
        # Shaded ROI band
        rx0 = plot_rect.left() + ((lo - t0) / max(1e-12, t1 - t0)) * plot_rect.width()
        rx1 = plot_rect.left() + ((hi - t0) / max(1e-12, t1 - t0)) * plot_rect.width()
        painter.fillRect(QtCore.QRectF(rx0, plot_rect.top(), max(2.0, rx1 - rx0), plot_rect.height()), QtGui.QColor(255, 159, 28, 55))
        _draw_polyline(painter, plot_rect, xs, ys, 0.0, max(1e-9, (t1 - t0) * 1e3), y_lo - pad, y_hi + pad, CYAN, width=1.4)
    return "overview", meta


def _draw_hud_panel(
    painter,
    rect,
    entries: dict[str, dict[str, Any]],
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    selected: list[str],
    lo: float,
    hi: float,
    gate: dict[str, Any] | None,
    events: list[dict[str, Any]],
    deep_meta: dict[str, Any],
    crime_scene: dict[str, Any] | None,
) -> None:
    from PySide6 import QtGui

    _draw_panel_frame(painter, rect, "Engineering HUD & Causal Timeline", "exact samples")
    x = int(rect.left() + 12)
    y = int(rect.top() + 34)
    max_y = int(rect.bottom() - 10)
    mono = QtGui.QFont("Menlo", 8)
    mono_b = QtGui.QFont("Menlo", 8)
    mono_b.setBold(True)

    stats = _window_stats_map(entries, axes, signals, selected[:4], lo, hi)
    painter.setFont(mono_b)
    painter.setPen(QtGui.QColor(MUTED))
    painter.drawText(x, y, f"{'Signal':<12s} {'Mean':>9s} {'P2P':>9s} {'Min':>9s} {'Max':>9s}")
    y += 14
    painter.setFont(mono)
    for sid, st in stats.items():
        if y > max_y or st is None:
            continue
        painter.setPen(QtGui.QColor(TEXT))
        line = f"{sid[:12]:<12s} {_fmt_eng(st['mean']):>9s} {_fmt_eng(st['p2p']):>9s} {_fmt_eng(st['min']):>9s} {_fmt_eng(st['max']):>9s}"
        painter.drawText(x, y, line)
        y += 13

    y += 4
    if gate is not None and y <= max_y:
        painter.setPen(QtGui.QColor(CYAN if gate.get("shoot_through_samples", 0) == 0 else RED))
        painter.drawText(
            x,
            y,
            f"Gate {gate['pair']}: f={_fmt_eng(gate.get('switching_freq_hz'), 'Hz')} "
            f"D={_fmt_eng((gate.get('duty_h_mean') or 0.0) * 100.0, '%')} "
            f"OV={gate.get('shoot_through_samples', 0)}",
        )
        y += 13
        painter.setPen(QtGui.QColor(MUTED))
        painter.drawText(
            x,
            y,
            f"  Deadtime RED={_fmt_eng(gate.get('min_deadtime_red_ns'), 'ns')} "
            f"FED={_fmt_eng(gate.get('min_deadtime_fed_ns'), 'ns')}",
        )
        y += 14

    if deep_meta.get("odd_even_delta") is not None and y <= max_y:
        pct = float(deep_meta.get("subharmonic_ratio") or 0.0) * 100.0
        col = RED if pct > 15.0 else GREEN
        painter.setPen(QtGui.QColor(col))
        painter.drawText(x, y, f"Sub-harmonic odd/even ΔPeak: {_fmt_eng(deep_meta['odd_even_delta'])} ({pct:.1f}%)")
        y += 14

    if crime_scene is not None and y <= max_y:
        msg = str((crime_scene.get("last_diag") or {}).get("message", ""))
        painter.setPen(QtGui.QColor(RED))
        painter.drawText(x, y, f"CRIME SCENE: {msg[:56]}")
        y += 14

    if events and y <= max_y:
        painter.setFont(mono_b)
        painter.setPen(QtGui.QColor(AMBER))
        painter.drawText(x, y, f"Events in ROI ({len(events)} total):")
        y += 13
        painter.setFont(mono)
        painter.setPen(QtGui.QColor(MUTED))
        for ev in events[:4]:
            if y > max_y:
                break
            ts = float(ev.get("t_s", 0.0)) * 1e3
            kind = str(ev.get("kind") or ev.get("type") or "ev")
            src = str(ev.get("source") or "")
            painter.drawText(x, y, f"  {ts:8.4f}ms  {kind:<12s} {src}")
            y += 12


def render_diagnostic_card(
    target_path: str | Path,
    out_png: str | Path,
    *,
    roi: str | None = None,
    t_start_s: float | None = None,
    t_stop_s: float | None = None,
    signals_req: list[str] | None = None,
    width: int = 960,
    height: int = 540,
) -> dict[str, Any]:
    """Render a crisp 4-panel PNG diagnostic card and return compact metadata."""
    from PySide6 import QtCore, QtGui

    _ensure_qt_app()
    wfs_path, diagnosis = _resolve_target(target_path)
    crime_scene = _resolve_crime_scene(target_path, wfs_path)
    if wfs_path is None:
        raise FileNotFoundError(f"No .wfs waveform archive available for {target_path!r}")

    manifest, axes, signals = _load_wfs(wfs_path)
    trace = _read_trace(wfs_path, manifest)
    entries = {e["id"]: e for e in manifest["signals"]}
    t0, t1 = _archive_span(axes)
    rois = detect_rois(wfs_path, diagnosis=diagnosis, manifest=manifest, axes=axes, signals=signals, trace=trace)
    lo, hi, roi_id = _resolve_window(rois, t0, t1, roi=roi, t_start_s=t_start_s, t_stop_s=t_stop_s)
    roi_obj = next((r for r in rois if r["id"] == roi_id), None)
    steady_obj = next((r for r in rois if r["id"] == "steady_cycles"), rois[-1])

    selected = list(signals_req) if signals_req else select_primary_signals(list(entries.values()), max_count=6)
    selected = [s for s in selected if s in entries]
    analog_ids = [s for s in selected if not _is_step_entry(entries[s], signals[s])]

    verdict = (diagnosis or {}).get("verdict")
    if not verdict:
        verdict = "FAIL_SAFETY" if any(r["id"] == "fault_shoot_through" for r in rois) else (
            "FAIL_SOLVER" if any(r["id"] == "fault_solver" for r in rois) else "OK_CAPTURE"
        )

    width = max(640, int(width))
    height = max(360, int(height))
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QtGui.QColor(BG))
    painter = QtGui.QPainter(image)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)

    try:
        # Header bar
        pill_color = _VERDICT_COLORS.get(str(verdict), "#475569")
        painter.fillRect(QtCore.QRectF(0, 0, width, 34), QtGui.QColor("#0b1220"))
        painter.setPen(QtGui.QColor(BORDER))
        painter.drawLine(0, 34, width, 34)

        painter.save()
        pill = QtCore.QRectF(10, 7, 108, 20)
        painter.setBrush(QtGui.QColor(pill_color))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawRoundedRect(pill, 4, 4)
        fb = QtGui.QFont("Menlo", 9)
        fb.setBold(True)
        painter.setFont(fb)
        painter.setPen(QtGui.QColor("#ffffff"))
        painter.drawText(pill, QtCore.Qt.AlignmentFlag.AlignCenter, str(verdict))
        painter.restore()

        hdr_font = QtGui.QFont("Menlo", 9)
        painter.setFont(hdr_font)
        painter.setPen(QtGui.QColor(TEXT))
        total_pts = sum(int(a.size) for a in signals.values())
        title = f"{wfs_path.name}  |  ROI: {roi_id or 'custom'}  |  {len(entries)}ch × {total_pts:,} pts"
        painter.drawText(130, 21, title)

        # 2x2 Panel grid
        pad = 10.0
        top = 44.0
        pw = (width - 3 * pad) / 2.0
        ph = (height - top - 2 * pad) / 2.0
        r_tl = QtCore.QRectF(pad, top, pw, ph)
        r_tr = QtCore.QRectF(2 * pad + pw, top, pw, ph)
        r_bl = QtCore.QRectF(pad, top + ph + pad, pw, ph)
        r_br = QtCore.QRectF(2 * pad + pw, top + ph + pad, pw, ph)

        _draw_time_panel(
            painter,
            r_tl,
            f"Target ROI · {roi_id or 'custom'}",
            entries,
            axes,
            signals,
            analog_ids,
            lo,
            hi,
            anchor_s=(roi_obj or {}).get("t_anchor_s"),
        )
        _draw_time_panel(
            painter,
            r_tr,
            "Steady-State Reference",
            entries,
            axes,
            signals,
            analog_ids,
            float(steady_obj["t_start_s"]),
            float(steady_obj["t_stop_s"]),
        )
        panel3_mode, deep_meta = _draw_deep_panel(
            painter,
            r_bl,
            entries,
            axes,
            signals,
            analog_ids,
            lo,
            hi,
            float(steady_obj["t_start_s"]),
            float(steady_obj["t_stop_s"]),
            t0,
            t1,
        )
        gate = _compact_gate_summary(entries, axes, signals, lo, hi)
        events = sorted(
            (ev for ev in trace.get("events", []) if ev.get("t_s") is not None and lo <= float(ev["t_s"]) <= hi),
            key=lambda e: float(e["t_s"]),
        )
        _draw_hud_panel(painter, r_br, entries, axes, signals, selected, lo, hi, gate, events, deep_meta, crime_scene)
    finally:
        painter.end()

    out_path = Path(out_png).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".card_", suffix=".png", dir=str(out_path.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        if not image.save(str(tmp), "PNG"):
            raise OSError(f"Failed to encode diagnostic PNG: {out_path}")
        raw = tmp.read_bytes()
        if not raw.startswith(b"\x89PNG"):
            raise OSError(f"Invalid PNG output generated for {out_path}")
        tmp.replace(out_path)
    finally:
        tmp.unlink(missing_ok=True)

    return {
        "card_path": str(out_path),
        "width": width,
        "height": height,
        "bytes": int(out_path.stat().st_size),
        "roi": roi_id,
        "t_start_s": lo,
        "t_stop_s": hi,
        "panel3_mode": panel3_mode,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a 960x540 4-panel SIM_YS diagnostic PNG card.")
    parser.add_argument("target", help="run:<id>, .wfs, diagnosis.json, or run directory")
    parser.add_argument("--out", required=True, help="Output PNG path")
    parser.add_argument("--roi", help="ROI ID to highlight")
    parser.add_argument("--window", help="Explicit 't_start,t_stop' in seconds")
    parser.add_argument("--signals", help="Comma-separated signal IDs")
    parser.add_argument("--width", type=int, default=960)
    parser.add_argument("--height", type=int, default=540)
    args = parser.parse_args(argv)
    t0, t1 = (None, None)
    if args.window:
        parts = [p.strip() for p in args.window.split(",")]
        t0, t1 = float(parts[0]), float(parts[1])
    sigs = [s.strip() for s in args.signals.split(",") if s.strip()] if args.signals else None
    meta = render_diagnostic_card(
        args.target,
        args.out,
        roi=args.roi,
        t_start_s=t0,
        t_stop_s=t1,
        signals_req=sigs,
        width=args.width,
        height=args.height,
    )
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
