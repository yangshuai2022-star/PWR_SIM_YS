"""Power-electronics analysis dialogs for the desktop waveform scope.

Includes:
- ``XYTrajectoryDialog``: X-Y switching / B-H / SOA trajectory viewer with
  time-graded color segments, SOA box/hyperbola, violation markers, CSV/PNG export.
- ``CycleOverlayDialog``: Trigger-aligned cycle overlay / persistence viewer with
  min/median/max envelope band and jitter/spread summary.
- ``CycleTrendDialog``: Cycle-by-cycle trend extractor with sub-harmonic
  oscillation readout and one-click push into the main scope as ``trend.*`` signals.
"""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import pyqtgraph as pg
import pyqtgraph.exporters as pg_exporters
from PySide6 import QtCore, QtGui, QtWidgets as Qt

from .power_analysis import (
    compute_cycle_overlay,
    compute_cycle_trends,
    compute_xy_trajectory,
    make_trend_signal,
)

BG_COLOR = "#111822"
GRID_ALPHA = 0.25
CYAN = "#4fdcc4"
AMBER = "#ff9f1c"
RED = "#ff5c77"
GREEN = "#4ce08a"
MAGENTA = "#e879f9"

_TREND_SPECS = (
    ("peak", "Peak / 峰值", "#ff6b6b", True),
    ("valley", "Valley / 谷值", "#4ecdc4", True),
    ("mean", "Mean / 均值", "#ffe66d", True),
    ("rms", "RMS / 有效值", "#c792ea", False),
    ("p2p", "P2P Ripple / 纹波", "#ff9f1c", False),
    ("duty", "Duty / 占空比", "#60a5fa", False),
    ("freq_hz", "Freq / 频率 (Hz)", "#34d399", False),
)


def _fmt_eng(value: float | None, unit: str = "") -> str:
    if value is None or not np.isfinite(value):
        return "—"
    if value == 0.0:
        return f"0 {unit}".strip()
    prefixes = (
        (1e9, "G"),
        (1e6, "M"),
        (1e3, "k"),
        (1.0, ""),
        (1e-3, "m"),
        (1e-6, "µ"),
        (1e-9, "n"),
        (1e-12, "p"),
    )
    scale, prefix = prefixes[-1]
    for candidate, symbol in prefixes:
        if abs(value) >= candidate:
            scale, prefix = candidate, symbol
            break
    return f"{value / scale:.5g} {prefix}{unit}".strip()


def _lerp_rgb(c0: tuple[int, int, int], c1: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, float(t)))
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


def _time_gradient_color(frac: float, alpha: int = 230) -> QtGui.QColor:
    """Cyan -> Gold -> Magenta normalized-time ramp."""
    c_start = (79, 220, 196)
    c_mid = (255, 209, 102)
    c_end = (232, 121, 249)
    if frac <= 0.5:
        r, g, b = _lerp_rgb(c_start, c_mid, frac * 2.0)
    else:
        r, g, b = _lerp_rgb(c_mid, c_end, (frac - 0.5) * 2.0)
    return QtGui.QColor(r, g, b, alpha)


def _populate_signal_combo(combo: Qt.QComboBox, capture, default_key: str | None = None) -> None:
    combo.clear()
    for key, sig in capture.signals.items():
        meta = sig.describe()
        unit = f" [{meta['unit']}]" if meta.get("unit") else ""
        label = f"{meta.get('label', key)}{unit}"
        combo.addItem(label, key)
    if default_key:
        idx = combo.findData(default_key)
        if idx >= 0:
            combo.setCurrentIndex(idx)


def _build_window_combo(window_bounds, cursor_bounds) -> Qt.QComboBox:
    combo = Qt.QComboBox()
    combo.addItem(f"Current View / 当前视窗 ({window_bounds[0] * 1e3:.4g}–{window_bounds[1] * 1e3:.4g} ms)", "view")
    if cursor_bounds is not None and cursor_bounds[1] > cursor_bounds[0]:
        combo.addItem(f"A-B Cursors / 游标区间 ({cursor_bounds[0] * 1e3:.4g}–{cursor_bounds[1] * 1e3:.4g} ms)", "cursor")
    combo.addItem("Full Capture / 全程", "full")
    return combo


def _resolve_window(mode: str, capture, window_bounds, cursor_bounds) -> tuple[float, float]:
    if mode == "cursor" and cursor_bounds is not None and cursor_bounds[1] > cursor_bounds[0]:
        return float(cursor_bounds[0]), float(cursor_bounds[1])
    if mode == "full":
        return float(capture.lower), float(capture.upper)
    return float(window_bounds[0]), float(window_bounds[1])


def _parse_optional_positive(text: str, name: str) -> float | None:
    raw = text.strip()
    if not raw:
        return None
    val = float(raw)
    if not np.isfinite(val) or val <= 0.0:
        raise ValueError(f"{name} 必须为正数")
    return val


def _styled_plot_widget() -> pg.PlotWidget:
    plot = pg.PlotWidget()
    plot.setBackground(BG_COLOR)
    plot.showGrid(x=True, y=True, alpha=GRID_ALPHA)
    plot.getAxis("bottom").setPen("#607087")
    plot.getAxis("left").setPen("#607087")
    plot.getAxis("bottom").setTextPen("#cbd5e1")
    plot.getAxis("left").setTextPen("#cbd5e1")
    return plot


class XYTrajectoryDialog(Qt.QDialog):
    """X-Y switching trajectory, B-H loop, and SOA boundary viewer."""

    def __init__(
        self,
        parent,
        capture,
        window_bounds: tuple[float, float],
        cursor_bounds: tuple[float, float] | None = None,
        default_x: str | None = None,
        default_y: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("X-Y Trajectory & SOA / X-Y 开关轨迹与安全工作区")
        self.resize(900, 640)
        self.capture = capture
        self.window_bounds = window_bounds
        self.cursor_bounds = cursor_bounds
        self.last_result: dict | None = None

        root = Qt.QVBoxLayout(self)
        controls = Qt.QGridLayout()

        self.x_combo = Qt.QComboBox()
        self.y_combo = Qt.QComboBox()
        _populate_signal_combo(self.x_combo, capture, default_x)
        _populate_signal_combo(self.y_combo, capture, default_y)
        self.window_combo = _build_window_combo(window_bounds, cursor_bounds)

        self.soa_x_edit = Qt.QLineEdit()
        self.soa_x_edit.setPlaceholderText("optional / 可选")
        self.soa_y_edit = Qt.QLineEdit()
        self.soa_y_edit.setPlaceholderText("optional / 可选")
        self.soa_p_edit = Qt.QLineEdit()
        self.soa_p_edit.setPlaceholderText("optional / 可选")

        self.update_btn = Qt.QPushButton("Compute / 刷新")
        controls.addWidget(Qt.QLabel("X Signal / 横轴:"), 0, 0)
        controls.addWidget(self.x_combo, 0, 1)
        controls.addWidget(Qt.QLabel("Y Signal / 纵轴:"), 0, 2)
        controls.addWidget(self.y_combo, 0, 3)
        controls.addWidget(Qt.QLabel("Window / 区间:"), 0, 4)
        controls.addWidget(self.window_combo, 0, 5)

        controls.addWidget(Qt.QLabel("SOA |X| max:"), 1, 0)
        controls.addWidget(self.soa_x_edit, 1, 1)
        controls.addWidget(Qt.QLabel("SOA |Y| max:"), 1, 2)
        controls.addWidget(self.soa_y_edit, 1, 3)
        controls.addWidget(Qt.QLabel("SOA |X·Y| max:"), 1, 4)
        controls.addWidget(self.soa_p_edit, 1, 5)
        controls.addWidget(self.update_btn, 0, 6, 2, 1)
        root.addLayout(controls)

        self.summary_label = Qt.QLabel("—")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            "QLabel { background: #182230; color: #e2e8f0; padding: 6px 10px; "
            "border: 1px solid #2b3a4f; border-radius: 4px; font-family: Menlo, Consolas, monospace; font-size: 11px; }"
        )
        root.addWidget(self.summary_label)

        self.plot = _styled_plot_widget()
        root.addWidget(self.plot, 1)

        footer = Qt.QHBoxLayout()
        hint = Qt.QLabel("Color / 时间渐变: 青(起点) → 金(中段) → 紫(终点) · 虚线红框/双曲线: SOA 边界")
        hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        footer.addWidget(hint)
        footer.addStretch()
        self.export_csv_btn = Qt.QPushButton("Export CSV / 导出 CSV…")
        self.export_png_btn = Qt.QPushButton("Export PNG / 导出 PNG…")
        close_btn = Qt.QPushButton("Close / 关闭")
        footer.addWidget(self.export_csv_btn)
        footer.addWidget(self.export_png_btn)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        self.update_btn.clicked.connect(self.recompute)
        self.x_combo.currentIndexChanged.connect(self.recompute)
        self.y_combo.currentIndexChanged.connect(self.recompute)
        self.window_combo.currentIndexChanged.connect(self.recompute)
        self.export_csv_btn.clicked.connect(self._export_csv)
        self.export_png_btn.clicked.connect(self._export_png)
        close_btn.clicked.connect(self.close)
        self.recompute()

    def recompute(self) -> None:
        self.plot.clear()
        xk = self.x_combo.currentData()
        yk = self.y_combo.currentData()
        if not xk or not yk:
            self.summary_label.setText("请选择有效的 X / Y 信号")
            self.last_result = None
            return
        try:
            sx = _parse_optional_positive(self.soa_x_edit.text(), "SOA |X| max")
            sy = _parse_optional_positive(self.soa_y_edit.text(), "SOA |Y| max")
            sp = _parse_optional_positive(self.soa_p_edit.text(), "SOA |X·Y| max")
            lo, hi = _resolve_window(
                self.window_combo.currentData(), self.capture, self.window_bounds, self.cursor_bounds
            )
            sig_x = self.capture.signals[xk]
            sig_y = self.capture.signals[yk]
            res = compute_xy_trajectory(
                sig_x.time,
                sig_x.value,
                sig_y.time,
                sig_y.value,
                lo,
                hi,
                soa_x_max=sx,
                soa_y_max=sy,
                soa_p_max=sp,
            )
        except ValueError as err:
            self.summary_label.setText(f"Error / 错误: {err}")
            self.last_result = None
            return

        self.last_result = res
        mx = sig_x.describe()
        my = sig_y.describe()
        ux = mx.get("unit", "")
        uy = my.get("unit", "")
        self.plot.setLabel("bottom", mx.get("label", xk), units=ux or None)
        self.plot.setLabel("left", my.get("label", yk), units=uy or None)

        px, py = res["plot_x"], res["plot_y"]
        n_pts = len(px)
        n_segs = min(10, max(1, n_pts - 1))
        edges = np.linspace(0, n_pts - 1, n_segs + 1).round().astype(int)
        for s_idx in range(n_segs):
            a, b = int(edges[s_idx]), int(edges[s_idx + 1]) + 1
            if b - a < 2:
                continue
            color = _time_gradient_color(s_idx / max(1, n_segs - 1), alpha=220)
            self.plot.plot(px[a:b], py[a:b], pen=pg.mkPen(color, width=1.6), connect="finite")

        # Start / end markers
        finite_idx = np.flatnonzero(np.isfinite(px) & np.isfinite(py))
        if finite_idx.size:
            i0, i1 = int(finite_idx[0]), int(finite_idx[-1])
            self.plot.addItem(
                pg.ScatterPlotItem([px[i0]], [py[i0]], size=9, brush=pg.mkBrush(GREEN), pen=pg.mkPen("#0b121c", width=1))
            )
            self.plot.addItem(
                pg.ScatterPlotItem([px[i1]], [py[i1]], size=9, brush=pg.mkBrush(MAGENTA), pen=pg.mkPen("#0b121c", width=1))
            )

        # SOA boundaries (box + hyperbola)
        soa_pen = pg.mkPen(RED, width=1.2, style=QtCore.Qt.PenStyle.DashLine)
        if sx is not None:
            for val in (-sx, sx):
                self.plot.addItem(pg.InfiniteLine(pos=val, angle=90, pen=soa_pen, movable=False))
        if sy is not None:
            for val in (-sy, sy):
                self.plot.addItem(pg.InfiniteLine(pos=val, angle=0, pen=soa_pen, movable=False))
        if sp is not None:
            x_lim = max(res["x_abs_max"], sx or 0.0, 1e-6) * 1.05
            y_lim = max(res["y_abs_max"], sy or 0.0, 1e-6) * 1.05
            x_min_pos = max(x_lim * 1e-3, sp / max(y_lim, 1e-12))
            if x_min_pos < x_lim:
                xs_curve = np.geomspace(x_min_pos, x_lim, 200)
                ys_curve = np.clip(sp / xs_curve, -y_lim * 2.0, y_lim * 2.0)
                for sgn_x in (1.0, -1.0):
                    for sgn_y in (1.0, -1.0):
                        self.plot.plot(sgn_x * xs_curve, sgn_y * ys_curve, pen=soa_pen)

        # Violation highlight dots
        v_mask = res["plot_violation"]
        if np.any(v_mask):
            self.plot.addItem(
                pg.ScatterPlotItem(
                    px[v_mask],
                    py[v_mask],
                    size=6,
                    brush=pg.mkBrush(255, 92, 119, 220),
                    pen=pg.mkPen("#ffffff", width=0.5),
                )
            )

        viol_txt = f"{res['soa_violations']:,} ({res['soa_violation_frac'] * 100:.2f}%)"
        self.summary_label.setText(
            f"Samples: {res['total_samples']:,} · Duration: {_fmt_eng(res['duration_s'], 's')} | "
            f"|X|max: {_fmt_eng(res['x_abs_max'], ux)} · |Y|max: {_fmt_eng(res['y_abs_max'], uy)} | "
            f"Peak X·Y: {_fmt_eng(res['p_abs_max'], f'{ux}·{uy}'.strip('·'))} · "
            f"Avg Power: {_fmt_eng(res['p_mean'])} · Loop Area ∮YdX: {_fmt_eng(res['loop_area'])} | "
            f"SOA Violations: {viol_txt}"
        )

    def _export_csv(self) -> None:
        if self.last_result is None:
            return
        path, _ = Qt.QFileDialog.getSaveFileName(self, "Export X-Y CSV", "xy_trajectory.csv", "CSV (*.csv)")
        if not path:
            return
        res = self.last_result
        with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("time_s", "x", "y", "soa_violation"))
            for t, x, y, v in zip(res["plot_t"], res["plot_x"], res["plot_y"], res["plot_violation"]):
                writer.writerow((float(t), float(x), float(y), int(bool(v))))

    def _export_png(self) -> None:
        path, _ = Qt.QFileDialog.getSaveFileName(self, "Export X-Y PNG", "xy_trajectory.png", "PNG (*.png)")
        if not path:
            return
        exporter = pg_exporters.ImageExporter(self.plot.plotItem)
        exporter.export(path)


class CycleOverlayDialog(Qt.QDialog):
    """Trigger-aligned cycle overlay and persistence envelope viewer."""

    def __init__(
        self,
        parent,
        capture,
        window_bounds: tuple[float, float],
        cursor_bounds: tuple[float, float] | None = None,
        default_sig: str | None = None,
        default_trig: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Cycle Overlay / Persistence / 周期叠加与余辉视图")
        self.resize(920, 620)
        self.capture = capture
        self.window_bounds = window_bounds
        self.cursor_bounds = cursor_bounds
        self.last_result: dict | None = None

        root = Qt.QVBoxLayout(self)
        controls = Qt.QGridLayout()

        self.sig_combo = Qt.QComboBox()
        self.trig_combo = Qt.QComboBox()
        _populate_signal_combo(self.sig_combo, capture, default_sig)
        _populate_signal_combo(self.trig_combo, capture, default_trig)
        self.window_combo = _build_window_combo(window_bounds, cursor_bounds)

        self.edge_combo = Qt.QComboBox()
        self.edge_combo.addItem("Rising / 上升沿", "rising")
        self.edge_combo.addItem("Falling / 下降沿", "falling")

        self.thresh_edit = Qt.QLineEdit()
        self.thresh_edit.setPlaceholderText("auto / 自动")
        self.holdoff_edit = Qt.QLineEdit("0")
        self.max_traces_spin = Qt.QSpinBox()
        self.max_traces_spin.setRange(5, 500)
        self.max_traces_spin.setValue(120)

        self.persistence_chk = Qt.QCheckBox("Persistence Traces / 余辉叠加")
        self.persistence_chk.setChecked(True)
        self.envelope_chk = Qt.QCheckBox("Envelope (Min/Med/Max) / 包络带")
        self.envelope_chk.setChecked(True)
        self.update_btn = Qt.QPushButton("Compute / 刷新")

        controls.addWidget(Qt.QLabel("Signal / 信号:"), 0, 0)
        controls.addWidget(self.sig_combo, 0, 1)
        controls.addWidget(Qt.QLabel("Trigger / 触发:"), 0, 2)
        controls.addWidget(self.trig_combo, 0, 3)
        controls.addWidget(Qt.QLabel("Window / 区间:"), 0, 4)
        controls.addWidget(self.window_combo, 0, 5)

        controls.addWidget(Qt.QLabel("Edge / 边沿:"), 1, 0)
        controls.addWidget(self.edge_combo, 1, 1)
        controls.addWidget(Qt.QLabel("Threshold / 阈值:"), 1, 2)
        controls.addWidget(self.thresh_edit, 1, 3)
        controls.addWidget(Qt.QLabel("Holdoff (µs):"), 1, 4)
        controls.addWidget(self.holdoff_edit, 1, 5)

        opts = Qt.QHBoxLayout()
        opts.addWidget(Qt.QLabel("Max Traces / 最大条数:"))
        opts.addWidget(self.max_traces_spin)
        opts.addWidget(self.persistence_chk)
        opts.addWidget(self.envelope_chk)
        opts.addStretch()
        opts.addWidget(self.update_btn)

        root.addLayout(controls)
        root.addLayout(opts)

        self.summary_label = Qt.QLabel("—")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            "QLabel { background: #182230; color: #e2e8f0; padding: 6px 10px; "
            "border: 1px solid #2b3a4f; border-radius: 4px; font-family: Menlo, Consolas, monospace; font-size: 11px; }"
        )
        root.addWidget(self.summary_label)

        self.plot = _styled_plot_widget()
        root.addWidget(self.plot, 1)

        footer = Qt.QHBoxLayout()
        footer.addStretch()
        self.export_png_btn = Qt.QPushButton("Export PNG / 导出 PNG…")
        close_btn = Qt.QPushButton("Close / 关闭")
        footer.addWidget(self.export_png_btn)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        for widget in (self.sig_combo, self.trig_combo, self.window_combo, self.edge_combo):
            widget.currentIndexChanged.connect(self.recompute)
        self.persistence_chk.toggled.connect(self.recompute)
        self.envelope_chk.toggled.connect(self.recompute)
        self.update_btn.clicked.connect(self.recompute)
        self.export_png_btn.clicked.connect(self._export_png)
        close_btn.clicked.connect(self.close)
        self.recompute()

    def recompute(self) -> None:
        self.plot.clear()
        sk = self.sig_combo.currentData()
        tk = self.trig_combo.currentData()
        if not sk or not tk:
            self.summary_label.setText("请选择有效的信号与触发源")
            self.last_result = None
            return
        try:
            raw_thr = self.thresh_edit.text().strip()
            threshold = float(raw_thr) if raw_thr else None
            holdoff_s = float(self.holdoff_edit.text().strip() or "0") * 1e-6
            lo, hi = _resolve_window(
                self.window_combo.currentData(), self.capture, self.window_bounds, self.cursor_bounds
            )
            sig = self.capture.signals[sk]
            trig = self.capture.signals[tk]
            res = compute_cycle_overlay(
                sig.time,
                sig.value,
                trig.time,
                trig.value,
                lo,
                hi,
                edge=self.edge_combo.currentData(),
                threshold=threshold,
                is_step_trig=(trig.kind == "step"),
                max_cycles=int(self.max_traces_spin.value()),
                min_holdoff_s=holdoff_s,
            )
        except ValueError as err:
            self.summary_label.setText(f"Error / 错误: {err}")
            self.last_result = None
            return

        self.last_result = res
        scale, x_unit = (1e9, "ns") if res["period_s"] < 1e-6 else (1e6, "µs")
        t_axis = res["t_rel_s"] * scale
        meta = sig.describe()
        self.plot.setLabel("bottom", "Time from trigger", units=x_unit)
        self.plot.setLabel("left", meta.get("label", sk), units=meta.get("unit") or None)

        # Trigger reference line at t = 0
        self.plot.addItem(
            pg.InfiniteLine(pos=0.0, angle=90, pen=pg.mkPen("#94a3b8", width=1, style=QtCore.Qt.PenStyle.DotLine))
        )

        if self.persistence_chk.isChecked():
            traces = res["display_traces"]
            n_tr = len(traces)
            for idx, row in enumerate(traces):
                frac = idx / max(1, n_tr - 1)
                color = _time_gradient_color(frac, alpha=52 if n_tr > 20 else 110)
                self.plot.plot(t_axis, row, pen=pg.mkPen(color, width=1.0), connect="finite")

        if self.envelope_chk.isChecked():
            c_min = self.plot.plot(
                t_axis,
                res["env_min"],
                pen=pg.mkPen(AMBER, width=1.2, style=QtCore.Qt.PenStyle.DashLine),
                connect="finite",
            )
            c_max = self.plot.plot(
                t_axis,
                res["env_max"],
                pen=pg.mkPen(AMBER, width=1.2, style=QtCore.Qt.PenStyle.DashLine),
                connect="finite",
            )
            fill = pg.FillBetweenItem(c_min, c_max, brush=pg.mkBrush(255, 159, 28, 36))
            self.plot.addItem(fill)
            self.plot.plot(t_axis, res["env_median"], pen=pg.mkPen(CYAN, width=2.2), connect="finite")

        unit = meta.get("unit", "")
        self.summary_label.setText(
            f"Cycles: {res['n_cycles']} (shown {len(res['display_traces'])}) | "
            f"f_sw: {_fmt_eng(res['freq_hz'], 'Hz')} · T_sw: {_fmt_eng(res['period_s'], 's')} | "
            f"Jitter: {_fmt_eng(res['period_jitter_s'], 's')} ({res['period_jitter_pct']:.3f}%) | "
            f"Max Spread (max−min): {_fmt_eng(res['spread_max'], unit)}"
        )

    def _export_png(self) -> None:
        path, _ = Qt.QFileDialog.getSaveFileName(self, "Export Overlay PNG", "cycle_overlay.png", "PNG (*.png)")
        if not path:
            return
        exporter = pg_exporters.ImageExporter(self.plot.plotItem)
        exporter.export(path)


class CycleTrendDialog(Qt.QDialog):
    """Per-cycle trend extractor with push-to-scope virtual channel export."""

    def __init__(
        self,
        parent,
        capture,
        window_bounds: tuple[float, float],
        on_add_signals,
        cursor_bounds: tuple[float, float] | None = None,
        default_sig: str | None = None,
        default_trig: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Cycle-by-Cycle Trends / 逐周期趋势提取")
        self.resize(920, 650)
        self.capture = capture
        self.window_bounds = window_bounds
        self.cursor_bounds = cursor_bounds
        self.on_add_signals = on_add_signals
        self.last_result: dict | None = None

        root = Qt.QVBoxLayout(self)
        controls = Qt.QGridLayout()

        self.sig_combo = Qt.QComboBox()
        self.trig_combo = Qt.QComboBox()
        _populate_signal_combo(self.sig_combo, capture, default_sig)
        _populate_signal_combo(self.trig_combo, capture, default_trig)
        self.window_combo = _build_window_combo(window_bounds, cursor_bounds)

        self.edge_combo = Qt.QComboBox()
        self.edge_combo.addItem("Rising / 上升沿", "rising")
        self.edge_combo.addItem("Falling / 下降沿", "falling")

        self.thresh_edit = Qt.QLineEdit()
        self.thresh_edit.setPlaceholderText("auto / 自动")
        self.holdoff_edit = Qt.QLineEdit("0")
        self.update_btn = Qt.QPushButton("Compute / 刷新")

        controls.addWidget(Qt.QLabel("Signal / 信号:"), 0, 0)
        controls.addWidget(self.sig_combo, 0, 1)
        controls.addWidget(Qt.QLabel("Trigger / 触发:"), 0, 2)
        controls.addWidget(self.trig_combo, 0, 3)
        controls.addWidget(Qt.QLabel("Window / 区间:"), 0, 4)
        controls.addWidget(self.window_combo, 0, 5)
        controls.addWidget(Qt.QLabel("Edge / 边沿:"), 1, 0)
        controls.addWidget(self.edge_combo, 1, 1)
        controls.addWidget(Qt.QLabel("Threshold / 阈值:"), 1, 2)
        controls.addWidget(self.thresh_edit, 1, 3)
        controls.addWidget(Qt.QLabel("Holdoff (µs):"), 1, 4)
        controls.addWidget(self.holdoff_edit, 1, 5)
        controls.addWidget(self.update_btn, 0, 6, 2, 1)
        root.addLayout(controls)

        metric_row = Qt.QHBoxLayout()
        self.metric_checks: dict[str, Qt.QCheckBox] = {}
        for key, label, _color, default_on in _TREND_SPECS:
            chk = Qt.QCheckBox(label)
            chk.setChecked(default_on)
            chk.toggled.connect(self._redraw_plot)
            self.metric_checks[key] = chk
            metric_row.addWidget(chk)
        metric_row.addStretch()
        root.addLayout(metric_row)

        self.summary_label = Qt.QLabel("—")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            "QLabel { background: #182230; color: #e2e8f0; padding: 6px 10px; "
            "border: 1px solid #2b3a4f; border-radius: 4px; font-family: Menlo, Consolas, monospace; font-size: 11px; }"
        )
        root.addWidget(self.summary_label)

        self.plot = _styled_plot_widget()
        self.plot.addLegend(offset=(10, 10))
        root.addWidget(self.plot, 1)

        footer = Qt.QHBoxLayout()
        self.new_pane_chk = Qt.QCheckBox("Add to New Pane / 新建窗格")
        self.new_pane_chk.setChecked(True)
        self.add_to_scope_btn = Qt.QPushButton("Add to Scope / 添加趋势通道到示波器")
        self.export_csv_btn = Qt.QPushButton("Export CSV / 导出 CSV…")
        close_btn = Qt.QPushButton("Close / 关闭")
        footer.addWidget(self.new_pane_chk)
        footer.addWidget(self.add_to_scope_btn)
        footer.addStretch()
        footer.addWidget(self.export_csv_btn)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        for widget in (self.sig_combo, self.trig_combo, self.window_combo, self.edge_combo):
            widget.currentIndexChanged.connect(self.recompute)
        self.update_btn.clicked.connect(self.recompute)
        self.add_to_scope_btn.clicked.connect(self.push_to_scope)
        self.export_csv_btn.clicked.connect(self._export_csv)
        close_btn.clicked.connect(self.close)
        self.recompute()

    def recompute(self) -> None:
        sk = self.sig_combo.currentData()
        tk = self.trig_combo.currentData()
        if not sk or not tk:
            self.summary_label.setText("请选择有效的信号与触发源")
            self.last_result = None
            self.plot.clear()
            return
        try:
            raw_thr = self.thresh_edit.text().strip()
            threshold = float(raw_thr) if raw_thr else None
            holdoff_s = float(self.holdoff_edit.text().strip() or "0") * 1e-6
            lo, hi = _resolve_window(
                self.window_combo.currentData(), self.capture, self.window_bounds, self.cursor_bounds
            )
            sig = self.capture.signals[sk]
            trig = self.capture.signals[tk]
            res = compute_cycle_trends(
                sig.time,
                sig.value,
                trig.time,
                trig.value,
                lo,
                hi,
                edge=self.edge_combo.currentData(),
                threshold=threshold,
                is_step_trig=(trig.kind == "step"),
                is_step_sig=(sig.kind == "step"),
                min_holdoff_s=holdoff_s,
            )
        except ValueError as err:
            self.summary_label.setText(f"Error / 错误: {err}")
            self.last_result = None
            self.plot.clear()
            return

        self.last_result = res
        s = res["summary"]
        unit = sig.describe().get("unit", "")
        sub_txt = "—"
        if s["odd_even_peak_delta"] is not None:
            pct = (s["subharmonic_ratio"] or 0.0) * 100.0
            flag = " [PERIOD-DOUBLING?]" if pct > 15.0 else ""
            sub_txt = f"{_fmt_eng(s['odd_even_peak_delta'], unit)} ({pct:.1f}% of P2P){flag}"
        self.summary_label.setText(
            f"Cycles: {s['n_cycles']} | f_sw(med): {_fmt_eng(s['freq_median_hz'], 'Hz')} · "
            f"Peak max: {_fmt_eng(s['peak_max'], unit)} · Valley min: {_fmt_eng(s['valley_min'], unit)} · "
            f"Mean avg: {_fmt_eng(s['mean_avg'], unit)} | Odd/Even ΔPeak: {sub_txt}"
        )
        self._redraw_plot()

    def _redraw_plot(self) -> None:
        self.plot.clear()
        self.plot.addLegend(offset=(10, 10))
        if self.last_result is None:
            return
        t_ms = self.last_result["cycle_t"] * 1e3
        metrics = self.last_result["metrics"]
        self.plot.setLabel("bottom", "Cycle Center Time", units="ms")
        for key, label, color, _default in _TREND_SPECS:
            if not self.metric_checks[key].isChecked():
                continue
            self.plot.plot(
                t_ms,
                metrics[key],
                pen=pg.mkPen(color, width=1.8),
                symbol="o",
                symbolSize=4,
                symbolBrush=pg.mkBrush(color),
                symbolPen=None,
                name=label,
                connect="finite",
            )

    def push_to_scope(self) -> list:
        if self.last_result is None:
            return []
        sk = self.sig_combo.currentData()
        if not sk or sk not in self.capture.signals:
            return []
        base_sig = self.capture.signals[sk]
        base_unit = base_sig.describe().get("unit", "")
        cycle_t = self.last_result["cycle_t"]
        metrics = self.last_result["metrics"]
        created = []
        for key, label, _color, _default in _TREND_SPECS:
            if not self.metric_checks[key].isChecked():
                continue
            unit = "Hz" if key == "freq_hz" else ("" if key == "duty" else base_unit)
            short_label = label.split("/")[0].strip()
            v_sig = make_trend_signal(
                base_sig,
                key,
                cycle_t,
                metrics[key],
                unit=unit,
                label=f"{base_sig.describe().get('label', sk)} ({short_label})",
            )
            created.append(v_sig)
        if created and self.on_add_signals is not None:
            self.on_add_signals(created, add_to_pane=self.new_pane_chk.isChecked())
        return created

    def _export_csv(self) -> None:
        if self.last_result is None:
            return
        path, _ = Qt.QFileDialog.getSaveFileName(self, "Export Cycle Trends CSV", "cycle_trends.csv", "CSV (*.csv)")
        if not path:
            return
        res = self.last_result
        cols = [k for k, *_ in _TREND_SPECS]
        with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("cycle_time_s", *cols))
            for i, t in enumerate(res["cycle_t"]):
                writer.writerow((float(t), *(float(res["metrics"][c][i]) for c in cols)))
