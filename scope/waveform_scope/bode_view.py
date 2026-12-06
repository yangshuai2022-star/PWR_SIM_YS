"""Embedded FRA / Bode view widget integrated into Waveform Scope."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import sys

import numpy as np
from PySide6 import QtCore, QtWidgets as Qt
import pyqtgraph as pg
from pyqtgraph.exporters import ImageExporter

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from power_control_tools.fra import (
    FRASourceFormat,
    analyze_fra_quality,
    analyze_loop_response,
    load_fra_file,
)


BODE_PALETTE = ("#4fdcc4", "#f4c66c", "#73afff", "#ef8cbb", "#c49dfa", "#f29a76")


def is_fra_csv(path: Path) -> bool:
    """Return True if path is a CSV file with FRA frequency/gain/phase columns."""
    if not path.is_file() or path.suffix.lower() != ".csv":
        return False
    for enc in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            with path.open("r", encoding=enc) as stream:
                for _ in range(12):
                    line = stream.readline()
                    if not line:
                        break
                    s = line.strip().lower()
                    if not s or s.startswith(("#", "//")):
                        continue
                    has_freq = "frequency" in s or s.startswith("freq,") or s.startswith("freq;")
                    has_mag = ("gain" in s) or ("magnitude" in s)
                    has_phase = "phase" in s
                    has_time = "time_s" in s or "time_ms" in s or "time_us" in s or s.startswith("time,")
                    return bool(has_freq and has_mag and has_phase and not has_time)
            return False
        except (OSError, UnicodeError):
            continue
    return False


def _detect_fra_format(path: Path) -> FRASourceFormat:
    for enc in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            head = path.read_text(encoding=enc)[:512].lower()
            if ";" in head and "frequency" in head and "magnitude" in head:
                return FRASourceFormat.BODE100
            return FRASourceFormat.GENERIC
        except (OSError, UnicodeError):
            continue
    return FRASourceFormat.GENERIC


def _workbench_csv_metadata(path: Path, frequency_hz: np.ndarray) -> dict:
    """Read SIM_YS quality columns that accompany downloadable Bode CSV files."""
    columns = {"Frequency_Hz", "Point_Quality", "Measurement_Kind"}
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not columns.issubset(reader.fieldnames or ()):
                return {}
            rows = list(reader)
        kinds = {row["Measurement_Kind"] for row in rows}
        if kinds not in ({"plant"}, {"complete_loop"}):
            return {}
        if not np.array_equal([float(row["Frequency_Hz"]) for row in rows], frequency_hz):
            return {}
        return {"measurement_kind": kinds.pop(),
                "workbench_limited": np.array([row["Point_Quality"] != "OK" for row in rows])}
    except (OSError, UnicodeError, ValueError, TypeError, csv.Error):
        return {}


class BodeWidget(Qt.QWidget):
    """Dual magnitude/phase Bode view with Fc/PM/GM/Ms/Mt annotations and overlay compare."""

    def __init__(self, parent=None, use_gl: bool = True):
        super().__init__(parent)
        self.primary_path: Path | None = None
        self.overlay_paths: list[Path] = []
        self._primary_data = None
        self._overlay_data = []

        root = Qt.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        bar = Qt.QHBoxLayout()
        bar.setSpacing(6)
        self.overlay_btn = Qt.QPushButton("+ 叠加对比 CSV")
        self.overlay_btn.clicked.connect(self._prompt_overlay)
        bar.addWidget(self.overlay_btn)

        self.clear_btn = Qt.QPushButton("清除叠加")
        self.clear_btn.clicked.connect(self.clear_overlays)
        self.clear_btn.setEnabled(False)
        bar.addWidget(self.clear_btn)

        bar.addWidget(Qt.QLabel("相位偏置:", objectName="hint"))
        self.offset_combo = Qt.QComboBox()
        self.offset_combo.addItem("自动 (按文件)", None)
        self.offset_combo.addItem("0°", 0.0)
        self.offset_combo.addItem("-180°", -180.0)
        self.offset_combo.currentIndexChanged.connect(self._replot)
        bar.addWidget(self.offset_combo)

        self.fit_btn = Qt.QPushButton("全览")
        self.fit_btn.clicked.connect(self.fit)
        bar.addWidget(self.fit_btn)

        self.metrics_label = Qt.QLabel("未加载 FRA 数据", objectName="hint")
        self.metrics_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        bar.addWidget(self.metrics_label, 1)

        self.cursor_label = Qt.QLabel("", objectName="hint")
        bar.addWidget(self.cursor_label)
        root.addLayout(bar)

        self.canvas = pg.GraphicsLayoutWidget()
        self.canvas.setBackground("#111822")
        self.canvas.useOpenGL(use_gl)
        self.canvas.ci.layout.setContentsMargins(6, 4, 10, 4)
        self.canvas.ci.layout.setVerticalSpacing(4)

        self.mag_plot = self.canvas.addPlot(row=0, col=0)
        self.mag_plot.setLogMode(x=True, y=False)
        self.mag_plot.setLabel("left", "Magnitude", units="dB")
        self.mag_plot.showGrid(x=True, y=True, alpha=0.22)
        self.mag_plot.addLegend(offset=(10, 8))

        self.phase_plot = self.canvas.addPlot(row=1, col=0)
        self.phase_plot.setLogMode(x=True, y=False)
        self.phase_plot.setXLink(self.mag_plot)
        self.phase_plot.setLabel("left", "Phase", units="deg")
        self.phase_plot.setLabel("bottom", "Frequency", units="Hz")
        self.phase_plot.showGrid(x=True, y=True, alpha=0.22)
        self.phase_plot.addLegend(offset=(10, 8))

        self._proxy = pg.SignalProxy(
            self.canvas.scene().sigMouseMoved,
            rateLimit=30,
            slot=self._on_mouse_moved,
        )
        root.addWidget(self.canvas, 1)

    def load_fra_file(self, path: str | Path) -> bool:
        p = Path(path).expanduser().resolve()
        fmt = _detect_fra_format(p)
        meas = load_fra_file(p, fmt)
        sidecar = p.with_suffix(".json")
        meta = {}
        if sidecar.is_file():
            try:
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
        self.primary_path = p
        if not isinstance(meta, dict):
            meta = {}
        self._primary_data = (p, meas, {**meta, **_workbench_csv_metadata(p, meas.frequency_hz)})
        self._replot()
        self.fit()
        return True

    def add_overlay_file(self, path: str | Path) -> bool:
        p = Path(path).expanduser().resolve()
        if self.primary_path == p or p in self.overlay_paths:
            return False
        meas = load_fra_file(p, _detect_fra_format(p))
        self.overlay_paths.append(p)
        self._overlay_data.append((p, meas, _workbench_csv_metadata(p, meas.frequency_hz)))
        self.clear_btn.setEnabled(True)
        self._replot()
        return True

    def clear_overlays(self) -> None:
        self.overlay_paths.clear()
        self._overlay_data.clear()
        self.clear_btn.setEnabled(False)
        self._replot()

    def _prompt_overlay(self) -> None:
        start_dir = str(self.primary_path.parent) if self.primary_path else str(Path.home())
        filename, _ = Qt.QFileDialog.getOpenFileName(
            self, "叠加对比 FRA CSV", start_dir, "FRA CSV (*.csv)"
        )
        if filename:
            self.add_overlay_file(filename)

    def fit(self) -> None:
        self.mag_plot.enableAutoRange(axis=pg.ViewBox.XYAxes, enable=True)
        self.phase_plot.enableAutoRange(axis=pg.ViewBox.XYAxes, enable=True)

    def export_png(self, filename: str | Path) -> None:
        exporter = ImageExporter(self.canvas.ci)
        exporter.parameters()["width"] = max(1400, int(self.canvas.ci.width()))
        exporter.export(str(filename))

    def _replot(self) -> None:
        self.mag_plot.clear()
        self.phase_plot.clear()
        self.mag_plot.addLine(y=0.0, pen=pg.mkPen("#5abbac", style=QtCore.Qt.PenStyle.DashLine, width=1))
        self.phase_plot.addLine(y=-180.0, pen=pg.mkPen("#ef8cbb", style=QtCore.Qt.PenStyle.DashLine, width=1))

        if self._primary_data is None:
            self.metrics_label.setText("未加载 FRA 数据")
            return

        phase_override = self.offset_combo.currentData()
        series = [self._primary_data, *self._overlay_data]
        summary_parts = []

        for idx, (path, meas, meta) in enumerate(series):
            color = BODE_PALETTE[idx % len(BODE_PALETTE)]
            f = meas.frequency_hz
            mag = meas.magnitude_db
            phase = meas.normalized_phase_deg(phase_override)
            name = path.name

            pen = pg.mkPen(color=color, width=2.2 if idx == 0 else 1.7,
                           style=QtCore.Qt.PenStyle.SolidLine if idx == 0 else QtCore.Qt.PenStyle.DashLine)
            sym = ("o" if len(f) <= 60 else None)
            sym_size = 5 if idx == 0 else 4
            limited = meta.get("workbench_limited")
            margin_count = len(f)
            for plot, values in ((self.mag_plot, mag), (self.phase_plot, phase)):
                resolved = np.where(limited, np.nan, values) if limited is not None else values
                plot.plot(f, resolved, pen=pen, symbol=sym, symbolSize=sym_size,
                          symbolBrush=color, symbolPen=None, name=name)
                if limited is not None and limited.any():
                    plot.plot(f[limited], values[limited], pen=None, symbol="o", symbolSize=7,
                              symbolPen="#f4c66c", symbolBrush=None)
            if limited is not None and limited.any():
                margin_count = int(np.flatnonzero(limited)[0])
                summary_parts.append(f"[{name}] ADC 限制点={np.count_nonzero(limited)}（空心点）")

            kind = meta.get("measurement_kind", "complete_loop")
            if kind != "plant":
                if margin_count < 2:
                    summary_parts.append(f"[{name}] 连续可解析的扫频点不足，无法计算裕量")
                    continue
                resp = meas.complex_response(phase_override)[:margin_count]
                stab = analyze_loop_response(f[:margin_count], resp)
                qual = analyze_fra_quality(meas, phase_offset_deg=phase_override)
                fc_str = f"{stab.main_crossover_hz:.1f} Hz" if stab.main_crossover_hz else "n/a"
                pm_str = f"{stab.phase_margin_deg:.2f}°" if stab.phase_margin_deg is not None else "n/a"
                gm_str = f"{stab.gain_margin_db:.2f} dB" if stab.gain_margin_db is not None else "n/a"
                ms_str = f"{stab.ms:.2f}" if np.isfinite(stab.ms) else "n/a"
                sat_cnt = len(meta.get("saturated_points", ()))
                prefix = "" if idx == 0 else f"[{name}] "
                summary_parts.append(
                    f"{prefix}{len(f)} pts · Fc={fc_str} · PM={pm_str} · GM={gm_str} · Ms={ms_str} · {stab.status}"
                    + (f" · 裕量止于 {f[margin_count - 1]:.1f} Hz" if margin_count < len(f) else "")
                    + (f" · 饱和点={sat_cnt}" if sat_cnt else "")
                    + (f" · 质量警告={qual.warning_count}" if qual.warning_count else "")
                )

                if idx == 0 and stab.main_crossover_hz:
                    fc_x = np.log10(stab.main_crossover_hz)
                    self.mag_plot.addLine(x=fc_x, pen=pg.mkPen("#f4c66c", style=QtCore.Qt.PenStyle.DotLine))
                    self.phase_plot.addLine(x=fc_x, pen=pg.mkPen("#f4c66c", style=QtCore.Qt.PenStyle.DotLine))
                    self.mag_plot.plot([stab.main_crossover_hz], [0.0], pen=None,
                                       symbol="d", symbolSize=9, symbolBrush="#f4c66c")
                    if stab.gain_crossovers:
                        self.phase_plot.plot([stab.main_crossover_hz], [stab.gain_crossovers[0].phase_deg],
                                             pen=None, symbol="d", symbolSize=9, symbolBrush="#f4c66c")
            elif idx == 0:
                summary_parts.append(f"Plant FRA ({len(f)} pts, {f[0]:.1f}–{f[-1]:.1f} Hz)")

        self.metrics_label.setText("   |   ".join(summary_parts) if summary_parts else self.primary_path.name)

    def _on_mouse_moved(self, evt) -> None:
        if self._primary_data is None:
            return
        pos = evt[0]
        if self.mag_plot.sceneBoundingRect().contains(pos):
            pt = self.mag_plot.vb.mapSceneToView(pos)
            freq = 10.0 ** float(pt.x())
            self.cursor_label.setText(f"f ≈ {freq:.1f} Hz, Gain ≈ {pt.y():.2f} dB")
        elif self.phase_plot.sceneBoundingRect().contains(pos):
            pt = self.phase_plot.vb.mapSceneToView(pos)
            freq = 10.0 ** float(pt.x())
            self.cursor_label.setText(f"f ≈ {freq:.1f} Hz, Phase ≈ {pt.y():.2f}°")
