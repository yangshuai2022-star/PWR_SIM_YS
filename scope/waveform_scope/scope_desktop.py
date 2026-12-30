#!/usr/bin/env python3
"""Desktop waveform viewer."""

from collections import deque
import base64
import csv
from dataclasses import dataclass, field
from functools import partial
import gc
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from time import perf_counter
from threading import Thread

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets as Qt
from PySide6.QtOpenGLWidgets import QOpenGLWidget
import pyqtgraph as pg
from pyqtgraph.exporters import ImageExporter, SVGExporter

from .bode_view import BodeWidget
from .math_channels import evaluate_math_channel
from .scope_config import (
    ScopeConfig,
    discover_sidecar_config,
    load_scope_config,
    prepare_scope_config,
    resolve_signal_key,
)
from .zoom_bar import ZoomProgressBar
from .session_cache import (
    claim_session_owner,
    cleanup_ephemeral_paths,
    cleanup_stale_sessions,
    is_ephemeral_path,
)
from .power_measurements import (
    compute_fft_thd,
    gate_pair_metrics,
    harmonic_components,
    pair_power_metrics,
    phase_power_metrics,
    switching_loss_metrics,
    switching_metrics,
    window_power_stats,
)
from .power_views import CycleOverlayDialog, CycleTrendDialog, XYTrajectoryDialog
from .scope_data import FILE_SUFFIXES, Signal, Source, Store, export_csv, file_case, read_csv
from .trace_render import MIN_SINC_PIXELS, SINC_HALF_WIDTH, build_display_trace
from .vcd_loader import format_digital_value

PALETTE = ("#4fdcc4", "#f4c66c", "#73afff", "#ef8cbb", "#c49dfa", "#f29a76")
CURSOR_COLORS = ("#d4afff", "#f0d082")
BENCH_COLOR = "#f7a675"
RECENT_LIMIT = 8
USER_ROLE = QtCore.Qt.ItemDataRole.UserRole
STYLE = """
QMainWindow, QDialog, QWidget#surface { background: #111822; color: #dce5ef; }
QWidget { font-size: 13px; }
QLabel#brand { color: #f4f7fb; font-size: 18px; font-weight: 650; }
QLabel#hint { color: #aebdce; }
QLabel#renderer { color: #71dcc4; }
QPushButton, QComboBox, QLineEdit {
    background: #1c2837; color: #edf3fa; border: 1px solid #35475b;
    padding: 5px 8px; border-radius: 4px;
}
QPushButton:hover { background: #293c50; }
QPushButton:checked { background: #234c50; border-color: #5abbac; }
QPushButton:disabled { color: #728294; }
QListWidget, QTableWidget {
    background: #151f2c; color: #dce5ef; border: 1px solid #314154;
    selection-background-color: #274b62; selection-color: white;
}
QHeaderView::section { background: #202d3b; color: #dce5ef; padding: 3px; border: 0; }
QCheckBox { color: #dce5ef; }
QStatusBar { color: #aebdce; }
QScrollArea, QWidget#empty { border: 1px solid #314154; }
QTabBar::tab {
    padding: 6px 7px 6px 11px; margin-right: 3px;
    background: #1c2837; color: #b9cadb; border-bottom: 2px solid transparent;
}
QTabBar::tab:selected { color: #eef7ff; background: #263949; border-color: #4fdcc4; }
"""


@dataclass
class PaneSetup:
    keys: list = field(default_factory=list)
    y_range: tuple | None = None
    y_locked: bool = False
    bench_overlay: Signal | None = None
    hidden: set = field(default_factory=set)
    bench_diff: bool = False
    styles: dict = field(default_factory=dict)


@dataclass
class Page:
    title: str
    panes: list = field(default_factory=list)
    bounds: tuple | None = None
    columns: int = 1
    selected: int = 0
    times: list | None = None
    show_cursors: bool = False
    show_y_cursors: bool = False
    y_cursor_values: dict = field(default_factory=dict)
    maximized_pane: int | None = None
    auto_y: bool = True
    bookmarks: list = field(default_factory=list)


@dataclass
class Workspace:
    pages: list
    active: int = 0
    diagnosis_windows: list = field(default_factory=list)


@dataclass
class Pane:
    plot: pg.PlotItem
    label: pg.LabelItem
    cursors: list
    y_cursors: list = field(default_factory=list)
    traces: dict = field(default_factory=dict)

    binary: bool = False
    points: dict = field(default_factory=dict)
    bench_curve: pg.PlotCurveItem | None = None
    diff_curve: pg.PlotCurveItem | None = None
    diagnosis_regions: list = field(default_factory=list)
    event_lines: list = field(default_factory=list)
    annotation: pg.TextItem | None = None
    annotation_text: str = ""


def step_vertices(x, y):
    return np.repeat(x, 2)[1:], np.repeat(y, 2)[:-1]


def cursor_value(signal, time, max_gap):
    samples = signal.time
    index = int(samples.searchsorted(time, side="right"))
    if index == 0 or time > samples[-1]:
        return np.nan
    if signal.kind == "step" or time == samples[index - 1]:
        return signal.value[index - 1]
    if samples[index] - samples[index - 1] > max_gap:
        return np.nan
    return np.interp(time, samples[index - 1:index + 1], signal.value[index - 1:index + 1])


def display_value(value):
    return "—" if value is None or not np.isfinite(value) else f"{value:.6g}"


def duration_label(ms):
    if abs(ms) >= 1:
        return f"{ms:.6g} ms"
    if abs(ms) >= 0.001:
        return f"{ms * 1e3:.6g} µs"
    return f"{ms * 1e6:.6g} ns"


def engineering_value(value, unit=""):
    """Format a value with an SI prefix, e.g. 40.8 mV, 100 kHz, 100 ns."""
    if value is None or not np.isfinite(value):
        return "—"
    if value == 0:
        return f"0 {unit}".strip()
    prefixes = (
        (1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""),
        (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f"),
    )
    scale, prefix = prefixes[-1]
    for candidate, symbol in prefixes:
        if abs(value) >= candidate:
            scale, prefix = candidate, symbol
            break
    return f"{value / scale:.6g} {prefix}{unit}".strip()


class JobSignals(QtCore.QObject):
    finished = QtCore.Signal(object, object)


class Job(QtCore.QRunnable):
    def __init__(self, action, callback):
        super().__init__()
        self.action = action
        self.signals = JobSignals()
        self.signals.finished.connect(callback, QtCore.Qt.ConnectionType.QueuedConnection)

    @QtCore.Slot()
    def run(self):
        try:
            result = self.action()
        except Exception as error:
            self.signals.finished.emit(None, str(error))
            return
        self.signals.finished.emit(result, None)


class SignalPicker(Qt.QDialog):
    def __init__(self, parent, title, signals, selected):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(770, 470)
        self.signals = signals
        layout = Qt.QVBoxLayout(self)
        self.search = Qt.QLineEdit(placeholderText="按信号、单位或来源筛选")
        self.search.textChanged.connect(self.fill_available)
        layout.addWidget(self.search)
        columns = Qt.QHBoxLayout()
        self.available = Qt.QListWidget()
        self.selected = Qt.QListWidget()
        for widget in (self.available, self.selected):
            widget.setSelectionMode(Qt.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.selected.setDragDropMode(Qt.QAbstractItemView.DragDropMode.InternalMove)
        self.available.itemDoubleClicked.connect(lambda item: self.add_items([item]))
        self.selected.itemDoubleClicked.connect(lambda item: self.remove_items([item]))
        self.add_list(columns, "信号库", self.available)
        actions = Qt.QVBoxLayout()
        actions.addStretch()
        add = Qt.QPushButton("添加 →", autoDefault=False)
        add.clicked.connect(lambda: self.add_items(self.available.selectedItems()))
        actions.addWidget(add)
        remove = Qt.QPushButton("← 移除", autoDefault=False)
        remove.clicked.connect(lambda: self.remove_items(self.selected.selectedItems()))
        actions.addWidget(remove)
        actions.addStretch()
        columns.addLayout(actions)
        self.add_list(columns, "此窗格显示", self.selected)
        layout.addLayout(columns, 1)
        buttons = Qt.QDialogButtonBox(Qt.QDialogButtonBox.StandardButton.Ok |
                                      Qt.QDialogButtonBox.StandardButton.Cancel)
        buttons.button(Qt.QDialogButtonBox.StandardButton.Ok).setText("应用")
        buttons.button(Qt.QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for key in selected:
            if key in signals:
                self.selected.addItem(self.item(key))
        self.fill_available()
        self.search.setFocus()

    @staticmethod
    def add_list(layout, title, widget):
        column = Qt.QVBoxLayout()
        column.addWidget(Qt.QLabel(title))
        column.addWidget(widget)
        layout.addLayout(column, 1)

    def item(self, key):
        meta = self.signals[key].describe()
        unit = f" [{meta['unit']}]" if meta["unit"] else ""
        item = Qt.QListWidgetItem(f"{meta['label']}{unit}  ·  {meta['group']}")
        item.setData(USER_ROLE, key)
        item.setToolTip(key)
        return item

    def keys(self):
        return [self.selected.item(index).data(USER_ROLE) for index in range(self.selected.count())]

    def fill_available(self):
        selected = set(self.keys())
        words = self.search.text().lower().split()
        self.available.clear()
        for key in self.signals:
            if key not in selected:
                item = self.item(key)
                if all(word in f"{item.text()} {key}".lower() for word in words):
                    self.available.addItem(item)

    def add_items(self, items):
        for item in items:
            self.selected.addItem(item.clone())
        self.fill_available()

    def remove_items(self, items):
        for item in items:
            self.selected.takeItem(self.selected.row(item))
        self.fill_available()


class ScopeViewBox(pg.ViewBox):
    box_applied = QtCore.Signal()

    def showAxRect(self, rect, **_):
        rect = rect.normalized()
        enabled = self.state["mouseEnabled"]
        if rect.width() > 0:
            self.setRange(xRange=(rect.left(), rect.right()),
                          yRange=(rect.top(), rect.bottom()) if enabled[1] and rect.height() > 0 else None,
                          padding=0)
            self.sigRangeChangedManually.emit(enabled)
            self.box_applied.emit()


class ScopeApplication(Qt.QApplication):
    forwarded_document = QtCore.Signal(str)

    def __init__(self, args):
        # Smooth antialiased waveform strokes; pyqtgraph falls back cleanly on
        # OpenGL paths that do not honour the flag.
        pg.setConfigOptions(foreground="#b9cadb", antialias=True)
        self.document_receiver = None
        self.startup_documents = []
        super().__init__(args)

    def attach_scope(self, scope):
        self.document_receiver = scope.open_document
        for path in self.startup_documents:
            self.document_receiver(path)
        self.startup_documents.clear()
        if os.environ.get("SIMYS_SCOPE_DOCUMENT_PIPE") == "1" or os.environ.get("PFC_SCOPE_DOCUMENT_PIPE") == "1":
            self.forwarded_document.connect(scope.open_document, QtCore.Qt.ConnectionType.QueuedConnection)
            Thread(target=self.read_documents, daemon=True).start()

    def read_documents(self):
        with os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0) as stream:
            for line in stream:
                try:
                    path = json.loads(line)
                except (UnicodeDecodeError, ValueError):
                    continue
                if isinstance(path, str) and path:
                    self.forwarded_document.emit(path)

    def event(self, event):
        if event.type() == QtCore.QEvent.Type.FileOpen:
            path = event.file() or event.url().toLocalFile()
            if path:
                if self.document_receiver is None:
                    self.startup_documents.append(path)
                else:
                    self.document_receiver(path)
                return True
        return super().event(event)


class Scope(Qt.QMainWindow):
    counterfactualRequested = QtCore.Signal(str, float, float)
    timeTravelForkRequested = QtCore.Signal(float)

    def __init__(self, store, use_gl, title="波形示波器", detail_builder=None, detail_supported=None,
                 *, settings=None, directory=None, restore_previous=True, ephemeral_paths=None):
        super().__init__()
        self.base_title = title
        self.ephemeral_paths = set()
        self._pending_config = None
        self.last_config_result = {"ok": None, "pending": False, "config": None, "errors": []}
        self._register_initial_ephemeral(store, ephemeral_paths)
        self.store = store
        self.settings = settings if settings is not None else QtCore.QSettings("PowerDesignTools", "WaveformScope")
        self.recent_files = self.settings.value("files/recent", [], type=list)
        default_directory = Path(directory) if directory else Path.home()
        remembered = self.settings.value("files/directory", "", type=str)
        self.directory = Path(remembered) if remembered else default_directory
        if not self.directory.is_dir():
            self.directory = default_directory if default_directory.is_dir() else Path.home()
        self.use_gl = use_gl
        self.detail_builder = detail_builder
        self.detail_supported = detail_supported
        self.detail_running = False
        self.detail_button = None
        self.detail_page = None
        self.auto_detail = None
        self.refine_timer = QtCore.QTimer(self, interval=500, singleShot=True)
        self.refine_timer.timeout.connect(self.refine_view)
        self.capture = None
        self.magnetic_dock = None
        self.active_bode_path = None
        self.workspaces = {}
        self.workspace = None
        self.page = None
        self.panes = []
        self.updating_range = False
        self.times = None
        self.active_cursor = 0
        self.snap_candidates = np.empty(0)
        self.density_note = ""
        self.last_render_ms = 0.0
        self.event_times = np.empty(0)
        self.overview_key = None
        self.updating_overview = False
        self.view_history = []
        self.view_forward = []
        self.ignore_history = False
        self.stats = {}
        self.sampling_notes = {}
        self.busy = False
        self.pending_documents = deque()
        self.force_fit_next = False
        self.watched_file = None
        self.watched_dir = None
        self.loaded_stamp = None
        self.ipc_server = None
        self.dir_watcher = QtCore.QFileSystemWatcher(self)
        self.dir_watcher.directoryChanged.connect(self._on_watched_dir_changed)
        self.watch_debounce = QtCore.QTimer(self, interval=200, singleShot=True)
        self.watch_debounce.timeout.connect(self._check_watched_file)
        self.zoom = QtCore.QTimer(self, interval=38, singleShot=True)
        self.zoom.timeout.connect(self.update_view)
        self.layout_save = QtCore.QTimer(self, interval=450, singleShot=True)
        self.layout_save.timeout.connect(self.persist_workspace)
        self.playback = QtCore.QTimer(self, interval=40)
        self.playback.timeout.connect(self._playback_step)
        self.playing = False
        self.workers = QtCore.QThreadPool(self, maxThreadCount=1)
        self.setWindowTitle(f"{title} [临时会话 · 关闭将自动清理]" if self.ephemeral_paths else title)
        self._zen_mode = False
        self._zen_saved_state = {}
        self._hud_enabled = self.settings.value("ui/hud", True, type=bool)
        self._zoom_bar_enabled = self.settings.value("ui/zoom_bar", True, type=bool)
        self._directory_bar_enabled = self.settings.value("ui/directory_bar", False, type=bool)
        self._auto_popup_analysis = self.settings.value("ui/auto_popup_analysis", False, type=bool)

        file_menu = self.menuBar().addMenu("File / 文件")
        self.open_action = file_menu.addAction("Open Waveform… / 打开结果文件…", self.open_file)
        self.open_action.setShortcut(QtGui.QKeySequence.StandardKey.Open)
        self.save_wfs_action = file_menu.addAction("Save Waveform (.wfs)… / 保存波形…", self.save_wfs)
        self.save_wfs_action.setShortcut(QtGui.QKeySequence.StandardKey.Save)
        self.recent_menu = file_menu.addMenu("Recent Files / 最近打开")
        self.recent_menu.setToolTipsVisible(True)
        self.directory_action = file_menu.addAction("Go to Directory Bar / 输入波形目录", self.focus_directory)
        self.directory_action.setShortcut(QtGui.QKeySequence("Ctrl+L"))
        file_menu.addSeparator()
        file_menu.addAction("Export PNG… / 保存 PNG…", self.save_png)
        file_menu.addAction("Export SVG… / 保存 SVG…", self.save_svg)
        file_menu.addAction("Export CSV… / 导出 CSV…", self.save_csv)
        file_menu.addAction("Export HTML Report… / 导出 HTML 报告…", self.export_report)

        self.view_menu = self.menuBar().addMenu("View / 视图")
        self.show_toolbar_action = self.view_menu.addAction("Show Toolbar / 显示工具栏")
        self.show_toolbar_action.setCheckable(True)
        self.show_toolbar_action.setChecked(True)
        self.show_toolbar_action.setShortcut(QtGui.QKeySequence("F10"))
        self.show_toolbar_action.toggled.connect(self.toggle_toolbar)

        self.show_zoom_bar_action = self.view_menu.addAction("Show Zoom Bar / 显示缩放总览栏")
        self.show_zoom_bar_action.setCheckable(True)
        self.show_zoom_bar_action.setChecked(self._zoom_bar_enabled)
        self.show_zoom_bar_action.setShortcut(QtGui.QKeySequence("F9"))
        self.show_zoom_bar_action.toggled.connect(self.toggle_zoom_bar)

        self.show_directory_action = self.view_menu.addAction("Show Directory Bar / 显示波形目录栏")
        self.show_directory_action.setCheckable(True)
        self.show_directory_action.setChecked(self._directory_bar_enabled)
        self.show_directory_action.setShortcut(QtGui.QKeySequence("F8"))
        self.show_directory_action.toggled.connect(self.toggle_directory_bar)

        self.show_hud_action = self.view_menu.addAction("Show Measurement HUD / 显示悬浮测量角标")
        self.show_hud_action.setCheckable(True)
        self.show_hud_action.setChecked(self._hud_enabled)
        self.show_hud_action.setShortcut(QtGui.QKeySequence("F7"))
        self.show_hud_action.toggled.connect(self.toggle_hud)

        self.auto_popup_analysis_action = self.view_menu.addAction(
            "Auto-Popup Analysis Dialogs / 允许自动弹出分析弹窗"
        )
        self.auto_popup_analysis_action.setCheckable(True)
        self.auto_popup_analysis_action.setChecked(self._auto_popup_analysis)
        self.auto_popup_analysis_action.toggled.connect(self.toggle_auto_popup_analysis)

        self.zen_mode_action = self.view_menu.addAction("Zen Mode (Clean Canvas) / 极简看图模式")
        self.zen_mode_action.setCheckable(True)
        self.zen_mode_action.setChecked(False)
        self.zen_mode_action.setShortcut(QtGui.QKeySequence("F11"))
        self.zen_mode_action.toggled.connect(self.toggle_zen_mode)

        self.view_menu.addSeparator()
        self.maximize_pane_action = self.view_menu.addAction(
            "Maximize / Restore Active Pane / 放大或还原当前窗格", self.toggle_maximize_pane
        )
        self.maximize_pane_action.setShortcut(QtGui.QKeySequence("Z"))
        self.y_cursors_action = self.view_menu.addAction("Horizontal Y Cursors (Y1/Y2) / 水平参考游标")
        self.y_cursors_action.setCheckable(True)
        self.y_cursors_action.setChecked(False)
        self.y_cursors_action.setShortcut(QtGui.QKeySequence("H"))
        self.y_cursors_action.toggled.connect(self.toggle_y_cursors)
        self.view_menu.addSeparator()

        self.cpu_render_action = self.view_menu.addAction("CPU Renderer (Next Window) / CPU 绘图（下个窗口生效）")
        self.cpu_render_action.setCheckable(True)
        self.cpu_render_action.setChecked(not use_gl)
        self.cpu_render_action.toggled.connect(self.toggle_cpu_renderer)
        self.view_menu.addAction("Clear Annotation / 清除波形标注", self.clear_annotation)
        self.view_menu.addSeparator()
        bookmark_menu = self.view_menu.addMenu("Zoom Bookmarks / 缩放书签")
        for index in range(3):
            save = bookmark_menu.addAction(
                f"Save Bookmark {index + 1} / 保存书签 {index + 1}", partial(self.save_bookmark, index))
            save.setShortcut(QtGui.QKeySequence(f"Ctrl+Shift+{index + 1}"))
            jump = bookmark_menu.addAction(
                f"Jump to Bookmark {index + 1} / 跳到书签 {index + 1}", partial(self.jump_bookmark, index))
            jump.setShortcut(QtGui.QKeySequence(f"Ctrl+{index + 1}"))

        self.waveform_menu = self.menuBar().addMenu("Measure / 波形测量")
        self.math_channel_action = self.waveform_menu.addAction(
            "Add Math Channel… / 新建数学运算通道…", self.prompt_math_channel)
        self.math_channel_action.setShortcut(QtGui.QKeySequence("Ctrl+M"))
        self.waveform_menu.addSeparator()
        self.fft_action = self.waveform_menu.addAction("Window Stats & FFT… / 区间测量 / FFT…", self.show_window_measurements)
        self.auto_measure_action = self.waveform_menu.addAction(
            "Auto Measure (Switching/Gate/Ripple)… / 自动测量…", self.show_auto_measurements)
        self.power_measure_action = self.waveform_menu.addAction(
            "Power & Efficiency… / 功率 / 效率测量…", self.show_power_measurements)
        self.switching_loss_action = self.waveform_menu.addAction(
            "Switching Loss (V×I Edge)… / 开关损耗…", self.show_switching_loss)
        self.xy_trajectory_action = self.waveform_menu.addAction(
            "X-Y Trajectory & SOA… / X-Y 开关轨迹与 SOA…", self.show_xy_trajectory)
        self.cycle_overlay_action = self.waveform_menu.addAction(
            "Cycle Overlay / Persistence… / 周期叠加 / 余辉视图…", self.show_cycle_overlay)
        self.cycle_trend_action = self.waveform_menu.addAction(
            "Cycle-by-Cycle Trends… / 逐周期趋势提取…", self.show_cycle_trends)
        self.events_action = self.waveform_menu.addAction("Event List… / 事件列表…", self.show_events)
        self.waveform_menu.addAction("Overlay Reference (WFS/CSV)… / 叠加参考波形…", self.prompt_bench_overlay)
        self.clear_bench_action = self.waveform_menu.addAction("Clear Reference Overlay / 清除实测叠加", self.clear_bench_overlay)
        self.waveform_menu.addAction("Open Diagnosis JSON… / 打开诊断 JSON…", self.prompt_diagnosis_windows)
        self.waveform_menu.addAction("New Magnetic Analysis… / 新建磁场分析…", self.launch_magnetic_wizard)
        self.waveform_menu.addAction("Open Magnetic Binding… / 打开磁场绑定…", self.open_magnetic_binding)
        self.diagnosis_menu = self.waveform_menu.addMenu("Diagnosis Zoom Windows / 跳转诊断时间窗")
        self.waveform_menu.addSeparator()
        self.counterfactual_action = self.waveform_menu.addAction(
            "反事实因果实验 (Counterfactual Lab)…", self._emit_counterfactual_request)
        self.time_travel_fork_action = self.waveform_menu.addAction(
            "从此处时间旅行分叉 (Time-Travel Fork)…", self._emit_time_travel_fork_request)
        self.waveform_menu.setEnabled(False)

        self.help_menu = self.menuBar().addMenu("Help / 帮助")
        self.shortcuts_action = self.help_menu.addAction(
            "Keyboard Shortcuts & Guide… / 快捷键与操作说明…", self.show_shortcuts_dialog)
        self.shortcuts_action.setShortcut(QtGui.QKeySequence("F1"))
        self.resize(1370, 860)
        self.setMinimumSize(900, 595)
        self.setStyleSheet(STYLE)
        body = Qt.QWidget(objectName="surface")
        self.setCentralWidget(body)
        layout = Qt.QVBoxLayout(body)
        layout.setContentsMargins(10, 8, 10, 4)
        layout.setSpacing(5)

        self.header_widget = Qt.QWidget()
        header = Qt.QHBoxLayout(self.header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(Qt.QLabel(title, objectName="brand"))
        header.addStretch()
        self.renderer = Qt.QLabel("OpenGL 初始化中" if use_gl else "CPU 绘图", objectName="renderer")
        self.renderer.setToolTip("OpenGL / CPU Renderer; toggle in View menu / 可在视图菜单切换")
        header.addWidget(self.renderer)
        self.cases = Qt.QComboBox()
        self.cases.setToolTip("Select simulation capture / 选择已完成的仿真记录")
        self.cases.setMinimumWidth(205)
        for case in store.cases.values():
            self.cases.addItem(case.label, case.id)
        self.cases.currentIndexChanged.connect(self.load_case)
        header.addWidget(self.cases)
        self.open_button = self.button("打开文件…", self.open_file)
        header.addWidget(self.open_button)
        self.reload_button = self.button("刷新", self.reload_current, "Ctrl+R")
        self.reload_button.setToolTip("Reload waveform from disk (Ctrl+R) / 从磁盘重新载入当前波形文件")
        self.reload_button.setEnabled(False)
        header.addWidget(self.reload_button)
        self.recent_button = Qt.QPushButton("最近打开")
        self.recent_button.setMenu(self.recent_menu)
        header.addWidget(self.recent_button)
        layout.addWidget(self.header_widget)
        nav_widget = self.file_navigation()
        nav_widget.setVisible(self._directory_bar_enabled)
        layout.addWidget(nav_widget)
        self.refresh_recent_menu()
        self.show_directory(self.directory)

        self.layout_tools = Qt.QWidget()
        rows = Qt.QVBoxLayout(self.layout_tools)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(4)
        tab_row = Qt.QHBoxLayout()
        tab_row.setSpacing(5)
        self.tabs = Qt.QTabBar(drawBase=False, expanding=False, tabsClosable=True, usesScrollButtons=True)
        self.tabs.currentChanged.connect(self.select_page)
        self.tabs.tabCloseRequested.connect(self.close_page)
        self.tabs.tabBarDoubleClicked.connect(self.rename_page)
        tab_row.addWidget(self.tabs)
        tab_row.addWidget(self.button("+ 页面", self.new_page, "Ctrl+T"))
        tab_row.addStretch()
        rows.addLayout(tab_row)
        self.toolbar_widget = Qt.QWidget()
        self.toolbar_widget.setLayout(self.toolbar())
        rows.addWidget(self.toolbar_widget)
        toolbar_visible = self.settings.value("ui/toolbar", True, type=bool)
        with QtCore.QSignalBlocker(self.show_toolbar_action):
            self.show_toolbar_action.setChecked(toolbar_visible)
        self.toolbar_widget.setVisible(toolbar_visible)
        self.layout_tools.setEnabled(False)
        layout.addWidget(self.layout_tools)

        self.canvas = pg.GraphicsLayoutWidget()
        self.canvas.setBackground("#111822")
        self.canvas.useOpenGL(use_gl)
        self.canvas.ci.layout.setContentsMargins(4, 2, 6, 2)
        self.canvas.ci.layout.setVerticalSpacing(1)
        self.canvas.ci.layout.setHorizontalSpacing(10)
        self.canvas.scene().sigMouseClicked.connect(self.chart_clicked)
        self.scroll = Qt.QScrollArea(widgetResizable=True)
        self.scroll.setWidget(self.canvas)
        self.canvas.viewport().installEventFilter(self)

        self.empty = Qt.QWidget(objectName="empty")
        new_layout = Qt.QVBoxLayout(self.empty)
        new_layout.addStretch()
        self.empty_button = self.button("+ 添加第一个窗格", self.activate_empty)
        new_layout.addWidget(self.empty_button, alignment=QtCore.Qt.AlignmentFlag.AlignHCenter)
        new_layout.addStretch()
        self.display = Qt.QStackedWidget()
        self.display.addWidget(self.scroll)
        self.display.addWidget(self.empty)
        self.bode_panel = BodeWidget(self, use_gl=use_gl)
        self.display.addWidget(self.bode_panel)
        self.empty_button.setEnabled(False)
        layout.addWidget(self.display, 1)

        # Floating on-canvas measurement HUD (mouse-transparent, top-right of canvas)
        self.hud_overlay = Qt.QLabel(self.scroll.viewport())
        self.hud_overlay.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hud_overlay.setStyleSheet(
            "QLabel { background: rgba(14, 22, 33, 215); color: #e8f1fa; "
            "border: 1px solid #4fdcc4; border-radius: 5px; padding: 5px 8px; "
            "font-family: Menlo, Consolas, monospace; font-size: 11px; }"
        )
        self.hud_overlay.hide()

        self.overview_container = Qt.QWidget()
        ov_layout = Qt.QVBoxLayout(self.overview_container)
        ov_layout.setContentsMargins(0, 0, 0, 0)
        ov_layout.setSpacing(3)
        self.overview_caption = Qt.QLabel(objectName="hint")
        self.overview_caption.hide()
        ov_layout.addWidget(self.overview_caption)
        self.overview = pg.PlotWidget()
        self.overview.setFixedHeight(52)
        self.overview.setBackground("#111822")
        self.overview.setMenuEnabled(False)
        self.overview.hideButtons()
        self.overview.showGrid(x=False, y=False)
        self.overview.getAxis("left").hide()
        self.overview.getAxis("bottom").hide()
        self.overview.setMouseEnabled(x=False, y=False)
        self.overview.setToolTip(
            "Overview / 总览：拖动绿色选区或下方亮橙色进度条快速平移/缩放时间范围 (F9 隐藏/显示)"
        )
        self.overview_curve = self.overview.plot(pen=pg.mkPen("#4fdcc4", width=1))
        self.overview_region = pg.LinearRegionItem(
            movable=True, brush=pg.mkBrush(255, 159, 28, 52),
            pen=pg.mkPen("#ff9f1c", width=1.5))
        self.overview_region.setZValue(10)
        self.overview_region.sigRegionChanged.connect(self.overview_region_changed)
        self.overview.addItem(self.overview_region)
        self.overview.installEventFilter(self)
        self.overview.viewport().installEventFilter(self)
        self.overview.hide()
        ov_layout.addWidget(self.overview)
        self.zoom_progress = ZoomProgressBar(self.overview_container)
        self.zoom_progress.range_changed.connect(self.zoom_progress_changed)
        self.zoom_progress.hide()
        ov_layout.addWidget(self.zoom_progress)
        self.overview_container.setVisible(self._zoom_bar_enabled)
        layout.addWidget(self.overview_container)
        self.cursor_readout = Qt.QLabel(objectName="hint")
        self.cursor_readout.setToolTip(
            "光标 / ΔY 使用原始样本的线性插值或阶跃保持值；屏幕上的模拟曲线另用 "
            "sin(x)/x 重建（见“正弦插值”开关）")
        self.cursor_readout.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cursor_readout.hide()
        layout.addWidget(self.cursor_readout)
        layout.addWidget(self.measurements())
        self.empty_button.setText("打开波形文件…")
        self.empty_button.setEnabled(True)
        self.display.setCurrentWidget(self.empty)
        self.statusBar().showMessage("可从目录文件列表选择波形")
        self.snap.setChecked(self.settings.value("ui/snap", False, type=bool))
        self.measure.setChecked(self.settings.value("ui/measure", False, type=bool))
        self.measure_panel.setVisible(self.measure.isChecked())
        self.envelope.setChecked(self.settings.value("ui/envelope", True, type=bool))
        self.sinc.setChecked(self.settings.value("ui/sinc", True, type=bool))
        self.markers.setChecked(self.settings.value("ui/markers", False, type=bool))
        self.setAcceptDrops(True)
        QtCore.QTimer.singleShot(0, partial(self.restore_file, restore_previous))

    def file_navigation(self):
        navigation = Qt.QWidget()
        row = Qt.QHBoxLayout(navigation)
        row.setContentsMargins(0, 0, 0, 0)
        label = Qt.QLabel("波形目录", objectName="hint")
        self.directory_field = Qt.QLineEdit()
        self.directory_field.setClearButtonEnabled(True)
        self.directory_field.setPlaceholderText("输入目录或波形文件路径")
        self.directory_field.setAccessibleName("波形目录")
        self.directory_field.returnPressed.connect(self.enter_path)
        label.setBuddy(self.directory_field)
        row.addWidget(label)
        row.addWidget(self.directory_field, 1)
        row.addWidget(self.button("转到", self.enter_path))
        row.addWidget(self.button("浏览…", self.choose_directory))
        self.directory_files = Qt.QComboBox()
        self.directory_files.setAccessibleName("目录中的波形文件")
        self.directory_files.setPlaceholderText("选择目录中的波形…")
        self.directory_files.setMinimumContentsLength(24)
        self.directory_files.setMaximumWidth(360)
        self.directory_files.setSizeAdjustPolicy(Qt.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.directory_files.activated.connect(self.open_directory_file)
        row.addWidget(self.directory_files)
        self.navigation = navigation
        return navigation

    def focus_directory(self):
        if hasattr(self, "navigation") and not self.navigation.isVisible():
            self.toggle_directory_bar(True)
        self.directory_field.setFocus()
        self.directory_field.selectAll()

    def show_directory(self, directory):
        try:
            files = sorted(
                (path for path in directory.iterdir() if path.is_file()
                 and path.name.lower().endswith(FILE_SUFFIXES) and not path.name.startswith(".")),
                key=lambda path: path.name.casefold(),
            )
        except OSError as error:
            self.statusBar().showMessage(f"无法读取目录：{error}")
            return False
        self.directory = directory
        self.directory_field.setText(str(directory))
        self.directory_field.setToolTip(str(directory))
        self.directory_files.clear()
        self.directory_files.setPlaceholderText("选择目录中的波形…" if files else "此目录中没有波形")
        for path in files:
            self.directory_files.addItem(path.name, str(path))
            self.directory_files.setItemData(self.directory_files.count() - 1, str(path),
                                             QtCore.Qt.ItemDataRole.ToolTipRole)
        self.directory_files.setCurrentIndex(-1)
        self.directory_files.setEnabled(bool(files))
        return True

    def open_directory(self, directory):
        if self.show_directory(directory):
            self.settings.setValue("files/directory", str(directory))
            self.settings.sync()
            self.statusBar().showMessage(f"{self.directory_files.count()} 个波形文件 · {directory}")

    def enter_path(self):
        path_text = self.directory_field.text().strip()
        if self.busy or not path_text:
            return
        try:
            path = (self.directory / Path(path_text).expanduser()).resolve()
            if path.is_dir():
                self.open_directory(path)
            else:
                self.add_file(path)
        except (OSError, RuntimeError, ValueError) as error:
            self.statusBar().showMessage(f"无法打开路径：{error}")

    def choose_directory(self):
        if self.busy:
            return
        directory = Qt.QFileDialog.getExistingDirectory(self, "选择波形目录", str(self.directory))
        if directory:
            self.open_directory(Path(directory))

    def open_directory_file(self, index):
        filename = self.directory_files.itemData(index)
        if filename:
            self.add_file(filename)

    def refresh_recent_menu(self):
        self.recent_menu.clear()
        for filename in self.recent_files:
            path = Path(filename)
            action = self.recent_menu.addAction(path.name.replace("&", "&&"), partial(self.add_file, filename))
            action.setToolTip(filename)
            action.setEnabled(path.is_file())
        if not self.recent_files:
            self.recent_menu.addAction("暂无历史文件").setEnabled(False)

    def reload_document(self, path):
        resolved = str(Path(path).expanduser().resolve())
        self.store.invalidate(resolved)
        self.force_fit_next = True
        self.open_document(resolved)

    def reload_current(self):
        if self.busy:
            return
        if self.active_bode_path is not None:
            self.reload_document(self.active_bode_path)
            return
        if self.capture is None:
            return
        self.reload_document(self.capture.case.id)

    def _watch_file(self, path: Path | None):
        if self.watched_dir:
            self.dir_watcher.removePath(str(self.watched_dir))
            self.watched_dir = None
        self.watched_file = path
        if path is not None and path.is_file():
            self.loaded_stamp = Store.stamp(path)
            # Bind the loaded stamp to the capture, not a later publication
            # which may have arrived while the worker was loading the file.
            if (self.loaded_stamp is not None and self.capture is not None
                    and self.capture.case.archive_path == path
                    and self.capture.case.archive_generation is not None
                    and self.loaded_stamp[1] != self.capture.case.archive_generation):
                self.loaded_stamp = (self.loaded_stamp[0], self.capture.case.archive_generation)
                self.watch_debounce.start()
            parent = path.parent
            if parent.is_dir():
                self.dir_watcher.addPath(str(parent))
                self.watched_dir = parent
        else:
            self.loaded_stamp = None

    def _on_watched_dir_changed(self, _directory: str):
        if self.watched_file is not None:
            self.watch_debounce.start()

    def _check_watched_file(self):
        if self.watched_file is None:
            return
        if self.busy:
            self.watch_debounce.start()
            return
        stamp = Store.stamp(self.watched_file)
        if stamp is not None and stamp != self.loaded_stamp:
            self.reload_document(self.watched_file)

    def close_magnetic_view(self):
        dock = self.magnetic_dock
        self.magnetic_dock = None
        if dock is not None:
            dock.shutdown()
            self.removeDockWidget(dock)
            dock.deleteLater()
            if self.capture is not None and self.panes:
                self.refresh_headers()

    def _on_magnetic_cursor_time(self, time_s):
        if self.capture is None or not self.ab.isChecked():
            return
        t_ms = float(time_s) * 1000.0
        if self.times is None:
            start, stop = self.time_range()
            self.times = [t_ms, min(stop, t_ms + 0.1 * (stop - start))]
        else:
            self.times[0] = t_ms
        for pane in self.panes:
            if pane.cursors:
                with QtCore.QSignalBlocker(pane.cursors[0]):
                    pane.cursors[0].setValue(t_ms)
        self.refresh_cursor_readout()
    def _on_magnetic_view_range(self, start_s, stop_s):
        if self.capture is None or not self.panes:
            return
        self.set_range(float(start_s) * 1000.0, float(stop_s) * 1000.0)

    def _attach_magnetic_dock(self, dock):
        self.close_magnetic_view()
        self.magnetic_dock = dock
        dock.cursorTimeRequested.connect(self._on_magnetic_cursor_time)
        if hasattr(dock, "viewRangeRequested"):
            dock.viewRangeRequested.connect(self._on_magnetic_view_range)
        if hasattr(dock, "designRequested"):
            dock.designRequested.connect(self.edit_magnetic_design)
        self.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea, dock)
        dock.show()
        # Auto-enable A/B cursors and place cursor A at peak |I| in current view (never stuck at t=0).
        start_ms, stop_ms = self.time_range()
        peak_s = dock.replay.peak_time_s(start_ms / 1000.0, stop_ms / 1000.0)
        peak_ms = peak_s * 1000.0
        span_ms = max(stop_ms - start_ms, 1e-6)
        b_ms = peak_ms + 0.12 * span_ms if peak_ms + 0.12 * span_ms <= stop_ms else max(start_ms, peak_ms - 0.12 * span_ms)
        self.times = [peak_ms, b_ms]
        if not self.ab.isChecked():
            with QtCore.QSignalBlocker(self.ab):
                self.ab.setChecked(True)
        self.sync_cursors()
        self.refresh_measurements()
        dock.schedule_time_s(peak_s)
        if self.panes:
            self.refresh_headers()

    def edit_magnetic_design(self):
        if self.capture is None or self.active_bode_path is not None:
            return
        try:
            from .magnetic_view import MagneticDock, MagneticWizardDialog
        except Exception as error:
            self.statusBar().showMessage(f"无法打开磁芯/绕组设计器：{error}")
            return
        initial = self.magnetic_dock.replay.design_summary if self.magnetic_dock is not None else None
        initial_rep = self.magnetic_dock.replay if self.magnetic_dock is not None else None
        dialog = MagneticWizardDialog(self, self.capture, initial_design=initial, initial_replay=initial_rep)
        if dialog.exec() != Qt.QDialog.DialogCode.Accepted or dialog.replay is None:
            return
        if self.magnetic_dock is not None:
            self.magnetic_dock.replace_replay(dialog.replay)
            if self.panes:
                self.refresh_headers()
        else:
            self._attach_magnetic_dock(MagneticDock(self, dialog.replay))

    def launch_magnetic_wizard(self):
        if self.capture is None or self.active_bode_path is not None:
            return
        try:
            from .magnetic_view import MagneticDock, MagneticWizardDialog
        except Exception as error:
            self.statusBar().showMessage(f"无法启动磁场向导（需要可选 VTK/SciPy）：{error}")
            return
        dialog = MagneticWizardDialog(self, self.capture)
        if dialog.exec() != Qt.QDialog.DialogCode.Accepted or dialog.replay is None:
            return
        try:
            dock = MagneticDock(self, dialog.replay)
        except Exception as error:
            self.statusBar().showMessage(f"无法打开磁场视图（需要可选 VTK）：{error}")
            return
        self._attach_magnetic_dock(dock)
    def open_magnetic_binding(self):
        if self.capture is None or self.active_bode_path is not None:
            return
        filename, _ = Qt.QFileDialog.getOpenFileName(self, "选择磁场绑定 JSON", str(self.directory), "JSON (*.json)")
        if not filename:
            return
        try:
            from .magnetic_data import load_replay
            from .magnetic_view import MagneticDock
            replay = load_replay(filename, self.capture)
            dock = MagneticDock(self, replay)
        except Exception as error:
            self.statusBar().showMessage(f"无法打开磁场视图（需要可选 VTK）：{error}")
            return
        self._attach_magnetic_dock(dock)
    def open_document(self, path):
        path = os.path.normpath(str(path))
        if self.isMinimized():
            self.showNormal()
        if self.isVisible():
            self.raise_()
            self.activateWindow()
        self.pending_documents.append(path)
        self.open_pending_documents()

    def open_pending_documents(self):
        while self.pending_documents and not self.busy:
            item = self.pending_documents.popleft()
            target, cfg = item if isinstance(item, tuple) else (str(item), None)
            self.store.invalidate(target)
            if self.add_file(target) and cfg is not None:
                self.apply_scope_config(cfg)

    def restore_file(self, restore_previous):
        if self.capture is not None or self.active_bode_path is not None or self.busy:
            return
        if restore_previous and self.recent_files:
            if self.add_file(self.recent_files[0], follow_directory=False):
                return
            self.statusBar().showMessage(f"无法恢复上次打开的文件 · {self.recent_files[0]}")
        if self.store.cases:
            self.load_case()

    def toolbar(self):
        row = Qt.QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(self.button("+ 窗格", self.add_pane, "Ctrl+Shift+N"))
        self.edit = self.button("编辑信号", self.edit_selected)
        row.addWidget(self.edit)
        self.pane_options = Qt.QPushButton("窗格操作")
        self.pane_options.setMenu(self.pane_menu())
        row.addWidget(self.pane_options)
        self.grid = self.button("双列", self.change_columns)
        self.grid.setCheckable(True)
        row.addWidget(self.grid)
        self.group_button = self.button("分组", self.group_panes)
        self.group_button.setToolTip("按单位把当前窗格拆成多个时间同步的子图")
        row.addWidget(self.group_button)
        self.envelope = self.button("包络", self.envelope_changed, "D")
        self.envelope.setCheckable(True)
        self.envelope.setToolTip("默认使用 min/max 包络降采样；关闭后全精度渲染当前窗口 (D)")
        row.addWidget(self.envelope)
        self.sinc = self.button("正弦插值", self.sinc_changed, "I")
        self.sinc.setCheckable(True)
        self.sinc.setToolTip(
            "模拟波形在样本可分辨时用加窗 sin(x)/x 重建，而非直线连接；"
            "阶跃/逻辑信号仍按阶梯，检测到突变边沿的模拟段回退线性 (I)")
        row.addWidget(self.sinc)
        self.diff = self.button("差值", self.diff_changed, "X")
        self.diff.setCheckable(True)
        self.diff.setToolTip("当前信号减去参考波形（需先叠加参考波形）")
        row.addWidget(self.diff)
        row.addSpacing(9)
        row.addWidget(self.button("全览", self.fit, "F"))
        row.addWidget(self.button("＋", partial(self.zoom_by, 0.5), "+"))
        row.addWidget(self.button("−", partial(self.zoom_by, 2.0), "-"))
        self.undo_button = self.button("后退", self.undo_view, "Alt+Left")
        self.undo_button.setToolTip("返回上一个时间视窗")
        row.addWidget(self.undo_button)
        self.redo_button = self.button("前进", self.redo_view, "Alt+Right")
        self.redo_button.setToolTip("回到下一个时间视窗")
        row.addWidget(self.redo_button)
        self.rect = self.button("框选", self.mouse_mode)
        self.rect.setCheckable(True)
        row.addWidget(self.rect)
        if self.detail_builder:
            self.detail_button = self.button("区间重算", self.refine_view)
            self.detail_button.setToolTip("从工程初始条件推进到窗口起点，保存检查点，再细化步长重算并打开独立波形")
            self.detail_button.hide()
            row.addWidget(self.detail_button)
            self.auto_detail = Qt.QCheckBox("自动细化")
            self.auto_detail.setToolTip("停止缩放 0.5 秒后重算采样稀疏的区间，保留原波形")
            self.auto_detail.hide()
            self.auto_detail.toggled.connect(self.refresh_zoom)
            row.addWidget(self.auto_detail)
        self.auto_y = Qt.QCheckBox("Y 自适应", checked=True)
        self.auto_y.toggled.connect(self.y_mode)
        row.addWidget(self.auto_y)
        self.ab = self.button("A/B", self.toggle_cursors, "C")
        self.ab.setCheckable(True)
        self.ab.setToolTip("Show/Hide vertical A/B time cursors (C) / 显示或隐藏 A/B 时间游标")
        row.addWidget(self.ab)
        self.y_cur_btn = self.button("Y1/Y2", self._on_y_cur_btn)
        self.y_cur_btn.setCheckable(True)
        self.y_cur_btn.setToolTip("Show/Hide horizontal Y1/Y2 cursors (H) / 显示或隐藏水平参考游标")
        row.addWidget(self.y_cur_btn)
        self.snap = self.button("吸附", self.snap_changed, "S")
        self.snap.setCheckable(True)
        self.snap.setToolTip("Snap cursors to edges/peaks (S) / 拖动光标时吸附到门极边沿或峰值")
        row.addWidget(self.snap)
        self.markers = self.button("标记", self.markers_changed, "E")
        self.markers.setCheckable(True)
        self.markers.setToolTip("Mark step edges and mode events (E) / 标出可见阶跃信号边沿及模式切换事件")
        row.addWidget(self.markers)
        self.math_button = self.button("Math", self.prompt_math_channel)
        self.math_button.setToolTip("Create derived Math Channel (Ctrl+M) / 新建数学运算通道")
        row.addWidget(self.math_button)
        row.addStretch()
        self.auto_measure_button = self.button("自动测量", self.show_auto_measurements)
        self.auto_measure_button.setToolTip("计算频率、占空比、死区、纹波、峰值/RMS 等")
        row.addWidget(self.auto_measure_button)
        self.measure = self.button("测量", self.toggle_measurements, "M")
        self.measure.setCheckable(True)
        self.measure.setToolTip("显示或收起视窗、原始样本统计和游标读数")
        row.addWidget(self.measure)
        row.addWidget(self.button("保存WFS", self.save_wfs))
        row.addWidget(self.button("PNG", self.save_png))
        row.addWidget(self.button("CSV", self.save_csv))
        return row

    def measurements(self):
        self.measure_panel = Qt.QWidget()
        column = Qt.QVBoxLayout(self.measure_panel)
        column.setContentsMargins(1, 2, 1, 0)
        column.setSpacing(4)
        self.readout = Qt.QLabel(objectName="hint")
        row = Qt.QHBoxLayout()
        row.addWidget(self.readout, 1)
        self.measure_signal = Qt.QComboBox()
        self.measure_signal.setToolTip("当前窗格的 ΔY 与区间测量信号")
        self.measure_signal.currentIndexChanged.connect(self.refresh_cursor_readout)
        row.addWidget(self.measure_signal)
        self.fft_button = self.button("区间测量 / FFT…", self.show_window_measurements)
        row.addWidget(self.fft_button)
        self.power_button = self.button("功率/效率…", self.show_power_measurements)
        row.addWidget(self.power_button)
        column.addLayout(row)
        self.table = Qt.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["信号", "样本数", "最小值", "最大值", "游标 A", "游标 B"])
        self.table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(Qt.QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, Qt.QHeaderView.ResizeMode.ResizeToContents)
        self.table.setFixedHeight(128)
        column.addWidget(self.table)
        self.measure_panel.hide()
        return self.measure_panel

    def toggle_measurements(self):
        self.measure_panel.setVisible(self.measure.isChecked())
        self.refresh_measurements()

    def compute_window_measurements(self, signal_id=None, f_fund_hz=None):
        """Measure the selected signal over A–B or the visible time range."""
        if self.capture is None or self.active_bode_path is not None:
            raise ValueError("请先打开时域波形")
        key = self.measure_signal.currentData() if signal_id is None else signal_id
        if key not in self.capture.signals:
            raise ValueError("请选择要测量的信号")
        use_cursors = self.ab.isChecked() and self.times is not None
        bounds = sorted(self.times) if use_cursors else self.time_range()
        lower, upper = (value / 1000 for value in bounds)
        signal = self.capture.signals[key]
        t, y = signal.time, signal.value
        lower, upper = max(lower, t[0]), min(upper, t[-1])
        if lower >= upper:
            raise ValueError("测量区间内没有足够的信号数据")
        start, stop = signal.bounds(lower, upper)
        section = slice(max(0, start - 1), stop + 1)
        is_step = signal.kind == "step"
        result = window_power_stats(t[section], y[section], lower, upper, is_step)
        result.update(signal_id=key, t_start_s=lower, t_stop_s=upper, use_cursors=use_cursors,
                      f_fund_hz=None, thd_pct=None, freqs_hz=None, mag_db=None,
                      harmonics=[], fft_error=None)
        fft_t, fft_y = t[start:stop], y[start:stop]
        if start == stop or t[start] > lower:
            left = y[start - 1] if is_step else np.interp(lower, t[section], y[section])
            fft_t, fft_y = np.r_[lower, fft_t], np.r_[left, fft_y]
        if start == stop or t[stop - 1] < upper:
            right = y[stop - 1] if is_step else np.interp(upper, t[section], y[section])
            fft_t, fft_y = np.r_[fft_t, upper], np.r_[fft_y, right]
        try:
            freqs, mag, fundamental, thd = compute_fft_thd(fft_t, fft_y, f_fund_hz, is_step=is_step)
            result.update(freqs_hz=freqs, mag_db=mag, f_fund_hz=fundamental, thd_pct=thd)
            if fundamental is not None:
                try:
                    result["harmonics"] = harmonic_components(
                        fft_t, fft_y, fundamental, is_step=is_step)
                except ValueError:
                    result["harmonics"] = []
        except ValueError as error:
            result["fft_error"] = str(error)
        return result

    def show_window_measurements(self):
        try:
            result = self.compute_window_measurements()
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return None
        meta = self.capture.signals[result["signal_id"]].describe()
        dialog = Qt.QDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(f"区间测量 / FFT · {meta['label']}")
        dialog.resize(720, 560)
        layout = Qt.QVBoxLayout(dialog)
        source = "A–B" if result["use_cursors"] else "视窗"
        lower, upper = (result[key] * 1000 for key in ("t_start_s", "t_stop_s"))
        layout.addWidget(Qt.QLabel(f"{source} {lower:.9g} – {upper:.9g} ms"))
        fields = [(label, result[key], meta["unit"]) for label, key in (
            ("AVG", "avg"), ("RMS", "rms"), ("Min", "min"), ("Max", "max"), ("P2P", "p2p"))]
        duty = result["duty_high_frac"]
        if duty is not None:
            fields.append(("Duty", 100 * duty, "%"))
        fields.extend((("THD", result["thd_pct"], "%"), ("f_fund", result["f_fund_hz"], "Hz")))
        metrics = "   ·   ".join(f"{label} {display_value(value)} {unit}".rstrip() for label, value, unit in fields)
        readout = Qt.QLabel(metrics, objectName="windowMeasurementReadout", wordWrap=True)
        readout.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(readout)
        if result["fft_error"]:
            layout.addWidget(Qt.QLabel(result["fft_error"], wordWrap=True))
        else:
            plot = pg.PlotWidget(background="#111822")
            plot.setLabel("bottom", "频率", units="Hz")
            plot.setLabel("left", "幅值", units="dB re 1")
            plot.showGrid(x=True, y=True, alpha=0.26)
            plot.plot(result["freqs_hz"], result["mag_db"], pen=pg.mkPen(PALETTE[0]))
            peak = float(result["mag_db"].max())
            plot.setYRange(peak - 120, peak + 6, padding=0)
            layout.addWidget(plot, 1)
            harmonics = result.get("harmonics") or []
            if harmonics:
                harmonic_table = Qt.QTableWidget(len(harmonics), 4)
                harmonic_table.setHorizontalHeaderLabels(["次数", "频率", "幅值", "占基波 %"])
                harmonic_table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
                harmonic_table.verticalHeader().hide()
                harmonic_table.horizontalHeader().setSectionResizeMode(
                    Qt.QHeaderView.ResizeMode.Stretch)
                harmonic_table.setFixedHeight(150)
                for row, item in enumerate(harmonics):
                    values = (
                        str(item["order"]),
                        engineering_value(item["frequency_hz"], "Hz"),
                        engineering_value(item["amplitude"], meta["unit"]),
                        f"{item['percent_of_fundamental']:.2f} %",
                    )
                    for column, text in enumerate(values):
                        harmonic_table.setItem(row, column, Qt.QTableWidgetItem(text))
                layout.addWidget(harmonic_table)
        close = Qt.QDialogButtonBox(Qt.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.close)
        layout.addWidget(close)
        dialog.show()
        return dialog

    def _measurement_window(self):
        use_cursors = self.ab.isChecked() and self.times is not None
        bounds = sorted(self.times) if use_cursors else self.time_range()
        lower, upper = (value / 1000.0 for value in bounds)
        return lower, upper, use_cursors

    def _gate_pairs(self, keys):
        """Find high/low gate pairs by signal naming conventions."""
        roles = {}
        for key in keys:
            meta = self.capture.signals[key].describe()
            name = key.rsplit(".", 1)[-1].lower().replace("-", "_")
            base = side = None
            for pattern, marker in (
                (r"^(.*?)(?:_h|_high|_hs|highside|high_side)$", "h"),
                (r"^(.*?)(?:_l|_low|_ls|lowside|low_side)$", "l"),
            ):
                match = re.match(pattern, name)
                if match:
                    base, side = match.group(1), marker
                    break
            if base is None:
                label = meta.get("label", "").lower()
                if any(word in label for word in ("gate", "pwm", "pfm")):
                    if "high" in label:
                        base, side = label.replace("high", "").strip(), "h"
                    elif "low" in label:
                        base, side = label.replace("low", "").strip(), "l"
            if base and side:
                roles.setdefault(base, {})[side] = key
        return [(base, sides["h"], sides["l"]) for base, sides in roles.items()
                if "h" in sides and "l" in sides]

    def compute_auto_measurements(self):
        """Compute power-electronics metrics over A-B or the visible window."""
        if self.capture is None or self.active_bode_path is not None:
            raise ValueError("请先打开时域波形")
        keys = self.active_signals()
        if not keys:
            raise ValueError("当前没有可见信号")
        lower, upper, use_cursors = self._measurement_window()
        lower = max(lower, self.capture.lower)
        upper = min(upper, self.capture.upper)
        if lower >= upper:
            raise ValueError("测量区间内没有足够的信号数据")
        rows = []
        for key in keys:
            signal = self.capture.signals[key]
            start, stop = signal.bounds(lower, upper)
            if stop - start < 2:
                continue
            section = slice(max(0, start - 1), stop + 1)
            is_step = signal.kind == "step"
            stats = window_power_stats(signal.time[section], signal.value[section], lower, upper, is_step)
            meta = signal.describe()
            label = meta["label"] or key
            unit = meta["unit"]
            for metric, title in (
                ("avg", "平均值"), ("rms", "RMS"), ("min", "最小值"),
                ("max", "最大值"), ("p2p", "峰峰值"),
            ):
                rows.append((label, title, engineering_value(stats[metric], unit)))
            if (signal.binary or is_step) and stats["duty_high_frac"] is not None:
                rows.append((label, "占空比", f"{100.0 * stats['duty_high_frac']:.4g} %"))
            if signal.binary or is_step:
                try:
                    switching = switching_metrics(
                        signal.time, signal.value, lower, upper, is_step=is_step)
                except ValueError:
                    switching = None
                if switching is not None:
                    if switching["frequency_hz"] is not None:
                        rows.append((label, "开关频率", engineering_value(switching["frequency_hz"], "Hz")))
                        rows.append((label, "周期", engineering_value(switching["period_s"], "s")))
                    if switching["min_pulse_s"] is not None:
                        rows.append((label, "最窄脉冲", engineering_value(switching["min_pulse_s"], "s")))
                    if switching["period_jitter_pct"] is not None:
                        rows.append((label, "周期抖动", f"{switching['period_jitter_pct']:.4g} %"))
                    if switching["duty_min"] is not None:
                        rows.append((label, "占空比范围",
                                     f"{100.0 * switching['duty_min']:.4g} – "
                                     f"{100.0 * switching['duty_max']:.4g} %"))
        for base, high_key, low_key in self._gate_pairs(list(self.capture.signals)):
            high = self.capture.signals[high_key]
            low = self.capture.signals[low_key]
            try:
                pair = gate_pair_metrics(high.time, high.value, low.time, low.value, lower, upper)
            except ValueError:
                continue
            label = f"门极对 {base}"
            if high.binary or high.kind == "step":
                try:
                    switching = switching_metrics(
                        high.time, high.value, lower, upper, is_step=high.kind == "step")
                except ValueError:
                    switching = None
                if switching is not None and switching["frequency_hz"] is not None:
                    rows.append((label, "高侧开关频率", engineering_value(switching["frequency_hz"], "Hz")))
                if switching is not None and switching["duty_high_frac"] is not None:
                    rows.append((label, "高侧占空比", f"{100.0 * switching['duty_high_frac']:.4g} %"))
            if pair["deadtime_min_s"] is not None:
                rows.append((label, "死区最小", engineering_value(pair["deadtime_min_s"], "s")))
                rows.append((label, "死区平均", engineering_value(pair["deadtime_mean_s"], "s")))
                rows.append((label, "死区最大", engineering_value(pair["deadtime_max_s"], "s")))
            else:
                rows.append((label, "死区", "未检测到"))
            rows.append((label, "同时高（交叠）", engineering_value(pair["overlap_s"], "s")))
            rows.append((label, "交叠区间数", f"{pair['overlap_intervals']}"))
        if not rows:
            raise ValueError("测量区间内没有足够的数据")
        return rows, lower, upper, use_cursors

    def show_auto_measurements(self):
        try:
            rows, lower, upper, use_cursors = self.compute_auto_measurements()
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return None
        dialog = Qt.QDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("自动测量 · 功率电子指标")
        dialog.resize(760, 580)
        layout = Qt.QVBoxLayout(dialog)
        source = "A–B" if use_cursors else "视窗"
        layout.addWidget(Qt.QLabel(
            f"{source} {lower * 1000:.9g} – {upper * 1000:.9g} ms   ·   {duration_label((upper - lower) * 1000)}"))
        table = Qt.QTableWidget(len(rows), 3)
        table.setHorizontalHeaderLabels(["信号 / 对象", "指标", "数值"])
        table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, Qt.QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, Qt.QHeaderView.ResizeMode.ResizeToContents)
        for row, (name, metric, value) in enumerate(rows):
            for col, text in enumerate((name, metric, value)):
                table.setItem(row, col, Qt.QTableWidgetItem(text))
        layout.addWidget(table, 1)
        buttons = Qt.QHBoxLayout()
        annotate_button = Qt.QPushButton("标注到波形")
        copy_button = Qt.QPushButton("复制到剪贴板")
        export_button = Qt.QPushButton("导出 CSV…")
        close_button = Qt.QPushButton("关闭")
        buttons.addStretch()
        buttons.addWidget(annotate_button)
        buttons.addWidget(copy_button)
        buttons.addWidget(export_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def annotate_rows():
            wanted = ("开关频率", "周期抖动", "死区平均", "死区最小", "峰峰值", "占空比范围")
            summary = []
            for name, metric, value in rows:
                if metric in wanted:
                    summary.append(f"{name}: {metric} {value}")
                    if len(summary) >= 5:
                        break
            if not summary:
                summary = [f"{name}: {metric} {value}" for name, metric, value in rows[:4]]
            self.set_annotation("自动测量\n" + "\n".join(summary))

        def copy_rows():
            Qt.QApplication.clipboard().setText("\n".join("\t".join(row) for row in rows))
            self.statusBar().showMessage(f"已复制 {len(rows)} 条测量结果")

        def export_rows():
            filename, _ = Qt.QFileDialog.getSaveFileName(
                dialog, "导出自动测量结果", "auto_measure.csv", "CSV (*.csv)")
            if not filename:
                return
            try:
                with Path(filename).open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(("对象", "指标", "数值"))
                    writer.writerows(rows)
                self.statusBar().showMessage(f"已保存 {filename}")
            except OSError as error:
                self.statusBar().showMessage(f"导出失败：{error}")

        annotate_button.clicked.connect(annotate_rows)
        copy_button.clicked.connect(copy_rows)
        export_button.clicked.connect(export_rows)
        close_button.clicked.connect(dialog.close)
        dialog.show()
        return dialog

    def show_power_measurements(self):
        """Integrate voltage*current over A-B or the visible window, with optional efficiency."""
        if self.capture is None or self.active_bode_path is not None:
            self.statusBar().showMessage("请先打开时域波形")
            return None
        keys = list(self.capture.signals)
        if not keys:
            self.statusBar().showMessage("当前没有可用于功率测量的信号")
            return None
        dialog = Qt.QDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("功率 / 效率测量 · V×I 积分")
        dialog.resize(780, 620)
        layout = Qt.QVBoxLayout(dialog)
        lower, upper, use_cursors = self._measurement_window()
        lower = max(lower, self.capture.lower)
        upper = min(upper, self.capture.upper)
        source = "A–B" if use_cursors else "视窗"
        layout.addWidget(Qt.QLabel(
            f"{source} {lower * 1000:.9g} – {upper * 1000:.9g} ms   ·   {duration_label((upper - lower) * 1000)}"))

        grid = Qt.QGridLayout()
        grid.setHorizontalSpacing(10)

        def signal_label(key):
            meta = self.capture.signals[key].describe()
            label = meta["label"] or key
            return f"{label} [{meta['unit']}]" if meta.get("unit") else label

        def make_combo(optional=False):
            combo = Qt.QComboBox()
            if optional:
                combo.addItem("（不计算输出 / 效率）", None)
            for key in keys:
                combo.addItem(signal_label(key), key)
            return combo

        input_v = make_combo()
        input_i = make_combo()
        output_v = make_combo(optional=True)
        output_i = make_combo(optional=True)
        grid.addWidget(Qt.QLabel("输入电压"), 0, 0)
        grid.addWidget(input_v, 0, 1)
        grid.addWidget(Qt.QLabel("输入电流"), 0, 2)
        grid.addWidget(input_i, 0, 3)
        grid.addWidget(Qt.QLabel("输出电压"), 1, 0)
        grid.addWidget(output_v, 1, 1)
        grid.addWidget(Qt.QLabel("输出电流"), 1, 2)
        grid.addWidget(output_i, 1, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout.addLayout(grid)

        def pick(combo, unit, hints):
            for index in range(combo.count()):
                key = combo.itemData(index)
                if key is None:
                    continue
                meta = self.capture.signals[key].describe()
                text = f"{meta.get('label', '')} {key}".lower()
                if (meta.get("unit") == unit) or any(hint in text for hint in hints):
                    combo.setCurrentIndex(index)
                    return

        pick(input_v, "V", ("vout", "vin", "vbus", "v_in", "v_out"))
        pick(input_i, "A", ("iout", "iin", "i_in", "i_out", "ir_", "il_", "current"))

        table = Qt.QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["对象", "指标", "数值"])
        table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, Qt.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table, 1)
        status_label = Qt.QLabel(objectName="hint")
        status_label.setWordWrap(True)
        layout.addWidget(status_label)

        rows = []

        def append_row(target, metric, value):
            rows.append((target, metric, value))
            row = table.rowCount()
            table.insertRow(row)
            for column, text in enumerate((target, metric, value)):
                table.setItem(row, column, Qt.QTableWidgetItem(text))

        def recalc():
            table.setRowCount(0)
            rows.clear()
            status_label.setText("")
            v_key, i_key = input_v.currentData(), input_i.currentData()
            if v_key is None or i_key is None:
                status_label.setText("请选择输入电压和输入电流通道")
                return
            voltage = self.capture.signals[v_key]
            current = self.capture.signals[i_key]
            try:
                power_in = pair_power_metrics(
                    voltage.time, voltage.value, current.time, current.value, lower, upper)
            except ValueError as error:
                status_label.setText(str(error))
                return
            append_row("输入", "平均功率", engineering_value(power_in["avg_power_w"], "W"))
            append_row("输入", "积分能量", engineering_value(power_in["energy_j"], "J"))
            append_row("输入", "电压有效值", engineering_value(power_in["rms_v"], "V"))
            append_row("输入", "电流有效值", engineering_value(power_in["rms_i"], "A"))
            try:
                quality = phase_power_metrics(
                    voltage.time, voltage.value, current.time, current.value, lower, upper)
            except ValueError:
                quality = None
            if quality is not None:
                append_row("输入", "视在功率", engineering_value(quality["apparent_va"], "VA"))
                if quality["power_factor"] is not None:
                    append_row("输入", "功率因数 PF", f"{quality['power_factor']:.4g}")
                if quality["fundamental_hz"] is not None:
                    append_row("输入", "基波频率",
                               engineering_value(quality["fundamental_hz"], "Hz"))
                if quality["phase_diff_deg"] is not None:
                    append_row("输入", "V−I 基波相位差",
                               f"{quality['phase_diff_deg']:.4g} °（电流滞后为正）")
            out_v, out_i = output_v.currentData(), output_i.currentData()
            if out_v is None and out_i is None:
                status_label.setText("输入功率已计算；选择输出电压/电流可同时计算效率")
                return
            if out_v is None or out_i is None:
                status_label.setText("效率需要同时选择输出电压和输出电流")
                return
            out_voltage = self.capture.signals[out_v]
            out_current = self.capture.signals[out_i]
            try:
                power_out = pair_power_metrics(
                    out_voltage.time, out_voltage.value,
                    out_current.time, out_current.value, lower, upper)
            except ValueError as error:
                status_label.setText(str(error))
                return
            append_row("输出", "平均功率", engineering_value(power_out["avg_power_w"], "W"))
            append_row("输出", "积分能量", engineering_value(power_out["energy_j"], "J"))
            append_row("输出", "电压有效值", engineering_value(power_out["rms_v"], "V"))
            append_row("输出", "电流有效值", engineering_value(power_out["rms_i"], "A"))
            efficiency = None
            if abs(power_in["avg_power_w"]) > 1e-15:
                efficiency = 100.0 * power_out["avg_power_w"] / power_in["avg_power_w"]
            append_row("效率", "Pout / Pin", "—" if efficiency is None else f"{efficiency:.4g} %")
            append_row("损耗", "Pin − Pout",
                       engineering_value(power_in["avg_power_w"] - power_out["avg_power_w"], "W"))
            status_label.setText("效率按平均功率比计算；电流/电压方向取正时表示流入负载")

        for combo in (input_v, input_i, output_v, output_i):
            combo.currentIndexChanged.connect(lambda _index: recalc())

        buttons = Qt.QHBoxLayout()
        copy_button = Qt.QPushButton("复制到剪贴板")
        export_button = Qt.QPushButton("导出 CSV…")
        close_button = Qt.QPushButton("关闭")
        buttons.addStretch()
        buttons.addWidget(copy_button)
        buttons.addWidget(export_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def copy_rows():
            Qt.QApplication.clipboard().setText("\n".join("\t".join(row) for row in rows))
            self.statusBar().showMessage(f"已复制 {len(rows)} 条功率测量结果")

        def export_rows():
            filename, _ = Qt.QFileDialog.getSaveFileName(
                dialog, "导出功率测量结果", "power_measure.csv", "CSV (*.csv)")
            if not filename:
                return
            try:
                with Path(filename).open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(("对象", "指标", "数值"))
                    writer.writerows(rows)
                self.statusBar().showMessage(f"已保存 {filename}")
            except OSError as error:
                self.statusBar().showMessage(f"导出失败：{error}")

        copy_button.clicked.connect(copy_rows)
        export_button.clicked.connect(export_rows)
        close_button.clicked.connect(dialog.close)
        recalc()
        dialog.show()
        return dialog

    def show_switching_loss(self):
        """Approximate Eon/Eoff/cond energy by partitioning V*I around gate edges."""
        if self.capture is None or self.active_bode_path is not None:
            self.statusBar().showMessage("请先打开时域波形")
            return None
        keys = list(self.capture.signals)
        if not keys:
            self.statusBar().showMessage("当前没有可用于开关损耗测量的信号")
            return None
        dialog = Qt.QDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("开关损耗（近似）· V×I 边沿分解")
        dialog.resize(800, 630)
        layout = Qt.QVBoxLayout(dialog)
        lower, upper, use_cursors = self._measurement_window()
        lower = max(lower, self.capture.lower)
        upper = min(upper, self.capture.upper)
        source = "A–B" if use_cursors else "视窗"
        layout.addWidget(Qt.QLabel(
            f"{source} {lower * 1000:.9g} – {upper * 1000:.9g} ms   ·   "
            f"{duration_label((upper - lower) * 1000)}"))

        def signal_label(key):
            meta = self.capture.signals[key].describe()
            label = meta["label"] or key
            return f"{label} [{meta['unit']}]" if meta.get("unit") else label

        grid = Qt.QGridLayout()
        grid.setHorizontalSpacing(10)
        voltage = Qt.QComboBox()
        current = Qt.QComboBox()
        gate = Qt.QComboBox()
        for combo in (voltage, current, gate):
            for key in keys:
                combo.addItem(signal_label(key), key)
        grid.addWidget(Qt.QLabel("电压通道"), 0, 0)
        grid.addWidget(voltage, 0, 1)
        grid.addWidget(Qt.QLabel("电流通道"), 0, 2)
        grid.addWidget(current, 0, 3)
        grid.addWidget(Qt.QLabel("门极通道"), 1, 0)
        grid.addWidget(gate, 1, 1)
        grid.addWidget(Qt.QLabel("边沿窗口"), 1, 2)
        edge_window = Qt.QDoubleSpinBox()
        edge_window.setRange(1.0, 1_000_000.0)
        edge_window.setDecimals(1)
        edge_window.setSuffix(" ns")
        edge_window.setValue(200.0)
        edge_window.setToolTip("门极边沿两侧各取该宽度参与 Eon/Eoff 积分")
        grid.addWidget(edge_window, 1, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout.addLayout(grid)

        def pick(combo, unit, hints):
            for index in range(combo.count()):
                key = combo.itemData(index)
                meta = self.capture.signals[key].describe()
                text = f"{meta.get('label', '')} {key}".lower()
                if (meta.get("unit") == unit) or any(hint in text for hint in hints):
                    combo.setCurrentIndex(index)
                    return

        pick(voltage, "V", ("vout", "vin", "vbus", "vsw", "vsec", "v_in", "v_out"))
        pick(current, "A", ("iout", "iin", "ir_", "il_", "i_in", "i_out", "current"))
        for index in range(gate.count()):
            key = gate.itemData(index)
            signal = self.capture.signals[key]
            if signal.kind == "step" or signal.binary:
                gate.setCurrentIndex(index)
                break

        table = Qt.QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["对象", "指标", "数值"])
        table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, Qt.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table, 1)
        status_label = Qt.QLabel(objectName="hint")
        status_label.setWordWrap(True)
        layout.addWidget(status_label)
        rows = []

        def append_row(target, metric, value):
            rows.append((target, metric, value))
            row = table.rowCount()
            table.insertRow(row)
            for column, text in enumerate((target, metric, value)):
                table.setItem(row, column, Qt.QTableWidgetItem(text))

        def recalc():
            table.setRowCount(0)
            rows.clear()
            status_label.setText("")
            v_key, i_key, g_key = voltage.currentData(), current.currentData(), gate.currentData()
            if v_key is None or i_key is None or g_key is None:
                status_label.setText("请选择电压、电流和门极通道")
                return
            v_signal = self.capture.signals[v_key]
            i_signal = self.capture.signals[i_key]
            g_signal = self.capture.signals[g_key]
            window = min(edge_window.value() * 1e-9, (upper - lower) / 4.0)
            if window <= 0:
                window = 1e-12
            try:
                result = switching_loss_metrics(
                    v_signal.time, v_signal.value, i_signal.time, i_signal.value,
                    g_signal.time, g_signal.value, lower, upper, window)
            except ValueError as error:
                status_label.setText(str(error))
                return
            append_row("开通边沿", "Eon / 周期",
                       "—" if result["eon_j"] is None else engineering_value(result["eon_j"], "J"))
            append_row("关断边沿", "Eoff / 周期（含换流）",
                       "—" if result["eoff_j"] is None else engineering_value(result["eoff_j"], "J"))
            append_row("导通区间", "Econd / 周期",
                       "—" if result["econd_j"] is None else engineering_value(result["econd_j"], "J"))
            append_row("关断区间", "Eoff-state / 周期",
                       "—" if result["eoffstate_j"] is None
                       else engineering_value(result["eoffstate_j"], "J"))
            append_row("窗口合计", "平均功率", engineering_value(result["avg_power_w"], "W"))
            append_row("窗口合计", "积分能量", engineering_value(result["energy_j"], "J"))
            append_row("窗口合计", "周期数", str(result["cycles"]))
            append_row("窗口合计", "实际边沿窗口", f"{result['edge_window_s'] * 1e9:.4g} ns")
            status_label.setText(
                "近似：按门极上升/下降沿 ±窗口 划分 V×I 能量；"
                "Eoff 含换流/反向恢复能量，未单独分离 Erec。")

        for combo in (voltage, current, gate):
            combo.currentIndexChanged.connect(lambda _index: recalc())
        edge_window.valueChanged.connect(lambda _value: recalc())

        buttons = Qt.QHBoxLayout()
        copy_button = Qt.QPushButton("复制到剪贴板")
        export_button = Qt.QPushButton("导出 CSV…")
        close_button = Qt.QPushButton("关闭")
        buttons.addStretch()
        buttons.addWidget(copy_button)
        buttons.addWidget(export_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def copy_rows():
            Qt.QApplication.clipboard().setText("\n".join("\t".join(row) for row in rows))
            self.statusBar().showMessage(f"已复制 {len(rows)} 条开关损耗结果")

        def export_rows():
            filename, _ = Qt.QFileDialog.getSaveFileName(
                dialog, "导出开关损耗结果", "switching_loss.csv", "CSV (*.csv)")
            if not filename:
                return
            try:
                with Path(filename).open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(("对象", "指标", "数值"))
                    writer.writerows(rows)
                self.statusBar().showMessage(f"已保存 {filename}")
            except OSError as error:
                self.statusBar().showMessage(f"导出失败：{error}")

        copy_button.clicked.connect(copy_rows)
        export_button.clicked.connect(export_rows)
        close_button.clicked.connect(dialog.close)
        recalc()
        dialog.show()
        return dialog

    def _active_cursor_bounds_s(self):
        if self.ab.isChecked() and self.times is not None and len(self.times) >= 2:
            t0, t1 = sorted((float(self.times[0]) / 1000.0, float(self.times[1]) / 1000.0))
            if t1 > t0:
                return (t0, t1)
        return None

    def _pick_default_power_signals(self):
        keys = list(self.capture.signals.keys())
        pane_keys = []
        setup = self._active_pane_setup()
        if setup is not None:
            pane_keys = [k for k in setup.keys if k in self.capture.signals]
        search = pane_keys + [k for k in keys if k not in pane_keys]
        analog = [k for k in search if self.capture.signals[k].kind == "analog"]
        steps = [k for k in search if self.capture.signals[k].kind == "step"]
        default_sig = analog[0] if analog else (search[0] if search else None)
        default_y = analog[1] if len(analog) > 1 else (search[1] if len(search) > 1 else default_sig)
        default_trig = steps[0] if steps else default_sig
        return default_sig, default_y, default_trig

    def add_virtual_signals(self, signals, *, add_to_pane=True):
        if self.capture is None or not signals:
            return []
        added_ids = []
        for sig in signals:
            self.capture.signals[sig.id] = sig
            added_ids.append(sig.id)
        if self.page is not None and added_ids:
            if add_to_pane:
                self.save_page()
                self.page.panes.append(PaneSetup(added_ids))
                self.page.selected = len(self.page.panes) - 1
                self.page.maximized_pane = None
                self.rebuild_panes()
            elif 0 <= self.page.selected < len(self.page.panes):
                setup = self.page.panes[self.page.selected]
                for sid in added_ids:
                    if sid not in setup.keys:
                        setup.keys.append(sid)
                self.set_traces(self.panes[self.page.selected], setup.keys, self.page.selected, setup)
                self.refresh_measure_signal()
                self.refresh_headers()
                self.update_view()
            self.statusBar().showMessage(f"已添加 {len(added_ids)} 条趋势通道到示波器")
        return added_ids

    def show_xy_trajectory(self):
        if self.capture is None or self.active_bode_path is not None or not self.panes:
            self.statusBar().showMessage("请先打开时域波形")
            return None
        lower, upper = self.time_range()
        default_x, default_y, _ = self._pick_default_power_signals()
        dialog = XYTrajectoryDialog(
            self,
            self.capture,
            (lower / 1000.0, upper / 1000.0),
            cursor_bounds=self._active_cursor_bounds_s(),
            default_x=default_x,
            default_y=default_y,
        )
        dialog.show()
        return dialog

    def show_cycle_overlay(self):
        if self.capture is None or self.active_bode_path is not None or not self.panes:
            self.statusBar().showMessage("请先打开时域波形")
            return None
        lower, upper = self.time_range()
        default_sig, _, default_trig = self._pick_default_power_signals()
        dialog = CycleOverlayDialog(
            self,
            self.capture,
            (lower / 1000.0, upper / 1000.0),
            cursor_bounds=self._active_cursor_bounds_s(),
            default_sig=default_sig,
            default_trig=default_trig,
        )
        dialog.show()
        return dialog

    def show_cycle_trends(self):
        if self.capture is None or self.active_bode_path is not None or not self.panes:
            self.statusBar().showMessage("请先打开时域波形")
            return None
        lower, upper = self.time_range()
        default_sig, _, default_trig = self._pick_default_power_signals()
        dialog = CycleTrendDialog(
            self,
            self.capture,
            (lower / 1000.0, upper / 1000.0),
            on_add_signals=self.add_virtual_signals,
            cursor_bounds=self._active_cursor_bounds_s(),
            default_sig=default_sig,
            default_trig=default_trig,
        )
        dialog.show()
        return dialog

    def _active_pane_setup(self):
        if self.active_bode_path is not None or not self.panes:
            raise ValueError("请先选择时域窗格")
        return self.page.panes[self.page.selected]

    def _set_bench_overlay(self, signal):
        setup = self._active_pane_setup()
        setup.bench_overlay = signal
        if signal is None:
            setup.bench_diff = False
            self.diff.setChecked(False)
        else:
            with QtCore.QSignalBlocker(self.diff):
                self.diff.setChecked(bool(setup.bench_diff))
        self.clear_bench_action.setEnabled(signal is not None)
        self.refresh_headers()
        self.update_view()

    def diff_changed(self):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            self.diff.setChecked(False)
            return
        setup = self.page.panes[self.page.selected]
        if self.diff.isChecked() and setup.bench_overlay is None:
            self.diff.setChecked(False)
            self.statusBar().showMessage("请先叠加参考波形（波形测量 → 叠加参考波形）")
            return
        setup.bench_diff = self.diff.isChecked()
        self.update_view()
        self.statusBar().showMessage("参考差值：开（当前−参考）" if setup.bench_diff else "参考差值：关")

    def load_bench_overlay(self, path, bench_col=None):
        """Replace the active pane's bench overlay with a time-normalized CSV trace."""
        self._active_pane_setup()
        channels = {signal.id: signal for signal in read_csv(Source(Path(path), "", "Bench"))}
        key = self.measure_signal.currentData()
        names = (key, key.rsplit(".", 1)[-1]) if key is not None else ()
        if bench_col is not None:
            names = (bench_col,)
        elif len(channels) == 1:
            names = tuple(channels)
        signal = next((channels[name] for name in names if name in channels), None)
        if signal is None:
            available = ", ".join(channels)
            raise ValueError(f"请选择实测 CSV 信号列（{available or '没有可用信号'}）")
        self._set_bench_overlay(signal)
        return True

    def overlay_wfs_signal(self, wfs_path, signal_id=None):
        """Overlay a signal from another WFS archive onto the active pane without replacing primary data."""
        path = Path(wfs_path)
        if not path.is_file():
            return False
        try:
            self._active_pane_setup()
            case = file_case(str(path))
            capture = Store({case.id: case}).get(case.id)
            channels = dict(capture.signals)
            if not channels:
                return False
            chosen = None
            if signal_id is not None:
                for key, sig in channels.items():
                    if key == signal_id or key.rsplit(".", 1)[-1] == signal_id:
                        chosen = sig
                        break
            if chosen is None:
                cur_key = self.measure_signal.currentData() if hasattr(self, "measure_signal") else None
                if cur_key:
                    short = cur_key.rsplit(".", 1)[-1]
                    for key, sig in channels.items():
                        if key == cur_key or key.rsplit(".", 1)[-1] == short:
                            chosen = sig
                            break
            if chosen is None:
                chosen = next(iter(channels.values()))
            self._set_bench_overlay(chosen)
            self.statusBar().showMessage(f"已叠加对比波形: {path.name} ({chosen.id})")
            return True
        except Exception as exc:
            self.statusBar().showMessage(f"叠加波形失败: {exc}")
            return False

    def _emit_counterfactual_request(self):
        try:
            t0_s, t1_s, _ = self._measurement_window()
        except Exception:
            t0_s, t1_s = 0.0, 0.001
        sig_id = ""
        if self.page is not None and 0 <= self.page.selected < len(self.page.panes):
            setup = self.page.panes[self.page.selected]
            if setup.keys:
                sig_id = str(setup.keys[0]).rsplit(".", 1)[-1]
        if not sig_id and hasattr(self, "measure_signal") and self.measure_signal.currentData():
            sig_id = str(self.measure_signal.currentData()).rsplit(".", 1)[-1]
        self.counterfactualRequested.emit(sig_id or "vout_v", float(t0_s), float(t1_s))

    def _emit_time_travel_fork_request(self):
        try:
            t0_s, _, _ = self._measurement_window()
        except Exception:
            t0_s = 0.0
        self.timeTravelForkRequested.emit(float(t0_s))

    def envelope_changed(self):
        self.update_view()
        self.statusBar().showMessage(
            "min/max 包络降采样：开" if self.envelope.isChecked() else "全精度渲染：开")

    def sinc_changed(self):
        self.update_view()
        self.statusBar().showMessage(
            "显示插值：sin(x)/x（边沿回退线性）" if self.sinc.isChecked()
            else "显示插值：线性折线")

    def prompt_bench_overlay(self):
        path, _ = Qt.QFileDialog.getOpenFileName(
            self, "叠加参考波形", str(self.directory), "波形文件 (*.wfs *.csv *.csv.gz)")
        if not path:
            return
        try:
            if Path(path).suffix.lower() == ".wfs":
                case = file_case(path)
                capture = Store({case.id: case}).get(case.id)
                channels = list(capture.signals.values())
            else:
                channels = read_csv(Source(Path(path), "", "Bench"))
            if not channels:
                raise ValueError("参考波形没有可用信号")
            key = self.measure_signal.currentData()
            names = (key, key.rsplit(".", 1)[-1]) if key is not None else ()
            signal = next((ch for ch in channels for name in names if ch.id == name), None)
            if signal is None and len(channels) == 1:
                signal = channels[0]
            if signal is None:
                selected, ok = Qt.QInputDialog.getItem(self, "参考波形", "信号列",
                                                       [channel.id for channel in channels], editable=False)
                if not ok:
                    return
                signal = next(channel for channel in channels if channel.id == selected)
            self._set_bench_overlay(signal)
        except (OSError, ValueError) as error:
            self.statusBar().showMessage(f"无法叠加参考波形：{error}")

    def clear_bench_overlay(self):
        self._set_bench_overlay(None)

    def load_diagnosis_windows(self, path):
        """Load and expose zoom windows for the active time-domain capture."""
        self._active_pane_setup()
        diagnosis = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(diagnosis, dict) or diagnosis.get("schema") not in ("sim_ys.diagnosis.v1", "diagnosis.v1"):
            raise ValueError("需要 sim_ys.diagnosis.v1 / diagnosis.v1 JSON")
        entries = diagnosis.get("suggested_zoom_windows")
        if not isinstance(entries, list):
            raise ValueError("诊断缺少 suggested_zoom_windows 列表")
        windows = []
        for index, entry in enumerate(entries):
            try:
                lower, upper = entry["t_start_s"], entry["t_stop_s"]
                if (type(lower) not in (int, float) or type(upper) not in (int, float)
                        or not np.isfinite([float(lower), float(upper)]).all() or lower >= upper):
                    raise ValueError("无效的时间范围")
                reason = str(entry.get("reason", ""))
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                raise ValueError(f"无效的 suggested_zoom_windows[{index}]") from error
            windows.append((lower, upper, reason))
        self.workspace.diagnosis_windows = windows
        self.refresh_diagnosis_menu()
        if self.panes and self.capture is not None:
            self.update_view()
        return tuple(windows)

    def prompt_diagnosis_windows(self):
        path, _ = Qt.QFileDialog.getOpenFileName(self, "打开诊断 JSON", str(self.directory), "JSON (*.json)")
        if path:
            try:
                windows = self.load_diagnosis_windows(path)
                self.statusBar().showMessage(f"已载入 {len(windows)} 个诊断时间窗")
            except (OSError, ValueError) as error:
                self.statusBar().showMessage(f"无法读取诊断 JSON：{error}")

    def refresh_diagnosis_menu(self):
        self.diagnosis_menu.clear()
        windows = self.workspace.diagnosis_windows if self.workspace else ()
        for index, (lower, upper, reason) in enumerate(windows):
            label = f"{lower * 1000:.9g} – {upper * 1000:.9g} ms"
            if reason:
                label += f" · {reason}"
            action = self.diagnosis_menu.addAction(label, partial(self.jump_to_diagnosis_window, index))
            action.setEnabled(max(lower, self.capture.lower) < min(upper, self.capture.upper))
        self.diagnosis_menu.setEnabled(bool(windows))

    def jump_to_diagnosis_window(self, index):
        self._active_pane_setup()
        lower, upper, _ = self.workspace.diagnosis_windows[index]
        lower, upper = max(self.capture.lower, lower), min(self.capture.upper, upper)
        if lower >= upper:
            return False
        self.set_range(lower * 1000, upper * 1000)
        self.refresh_zoom()
        return True


    def apply_focus(self, diagnosis_path=None, zoom_range=None, focus_meta=None):
        """Load diagnosis zoom windows, jump to [t_start_s, t_stop_s], and apply optional focus metadata."""
        if self.capture is None or not self.panes:
            self._pending_focus = (diagnosis_path, zoom_range, focus_meta)
            return False
        self._pending_focus = None
        if diagnosis_path:
            try:
                windows = self.load_diagnosis_windows(diagnosis_path)
                self.statusBar().showMessage(f"已载入 {len(windows)} 个诊断时间窗")
            except (OSError, ValueError) as error:
                self.statusBar().showMessage(f"无法读取诊断 JSON：{error}")
                windows = ()
        else:
            windows = ()
        did_zoom = False
        if zoom_range is not None and self.capture is not None:
            lower, upper = float(zoom_range[0]), float(zoom_range[1])
            lower, upper = max(self.capture.lower, lower), min(self.capture.upper, upper)
            if lower < upper:
                self.set_range(lower * 1000, upper * 1000)
                self.refresh_zoom()
                did_zoom = True
        elif windows:
            did_zoom = bool(self.jump_to_diagnosis_window(0))

        if isinstance(focus_meta, dict) and self.capture is not None:
            wanted_sigs = focus_meta.get("signals")
            if isinstance(wanted_sigs, (list, tuple)) and wanted_sigs:
                avail = list(self.capture.signals.keys())
                resolved = []
                for w in wanted_sigs:
                    m = resolve_signal_key(str(w), avail)
                    if m and m not in resolved:
                        resolved.append(m)
                if resolved and self.page is not None:
                    matched_pane = next(
                        (i for i, p in enumerate(self.page.panes) if resolved[0] in p.keys),
                        None,
                    )
                    if matched_pane is not None:
                        self.select_pane(matched_pane)
                    else:
                        self.save_page()
                        self.page.panes.append(PaneSetup(resolved))
                        self.page.selected = len(self.page.panes) - 1
                        self.page.maximized_pane = None
                        self.rebuild_panes()

            cursors = focus_meta.get("cursors")
            if isinstance(cursors, (list, tuple)) and len(cursors) == 2:
                ta = max(self.capture.lower, min(self.capture.upper, float(cursors[0])))
                tb = max(self.capture.lower, min(self.capture.upper, float(cursors[1])))
                if tb < ta:
                    ta, tb = tb, ta
                self.ab.setChecked(True)
                self.times = [ta * 1000.0, tb * 1000.0]
                self.sync_cursors()
                self.refresh_measurements()

            annotation = focus_meta.get("annotation")
            if annotation:
                self.set_annotation(str(annotation))

            open_view = str(focus_meta.get("open_view") or "").lower()
            view_map = {
                "xy": ("X-Y 开关轨迹与 SOA", self.show_xy_trajectory),
                "overlay": ("周期叠加 / 余辉视图", self.show_cycle_overlay),
                "trends": ("逐周期趋势提取", self.show_cycle_trends),
            }
            if open_view in view_map:
                label, opener = view_map[open_view]
                allow_popup = bool(focus_meta.get("allow_popup", False)) or self._auto_popup_analysis
                if allow_popup:
                    self._last_focus_dialog = opener()
                else:
                    self._last_focus_dialog = None
                    self.statusBar().showMessage(
                        f"已抑制自动弹出：可在 Measure / 波形测量 → {label} 中手动打开（可在 视图 菜单开启自动弹出）"
                    )
            return True
        return did_zoom

    def apply_scope_config(self, config):
        """Apply a validated ScopeConfig (or path to JSON) without touching Scope internals."""
        cfg = config if isinstance(config, ScopeConfig) else load_scope_config(config)
        config_path = str(cfg.source_path) if cfg.source_path is not None else None
        if self.capture is None or self.busy:
            self._pending_config = cfg
            self.last_config_result = {
                "ok": False, "pending": True, "config": config_path, "errors": [],
            }
            return False

        self._pending_config = None
        report, derived = prepare_scope_config(cfg, self.capture.signals)
        report["config"] = config_path
        self.last_config_result = report
        if not report["ok"]:
            self.statusBar().showMessage(f"配置未应用：{report['errors'][0]['message']}")
            return False

        # Commit derived signals only after the complete config has validated.
        self.capture.signals.update(derived)
        if cfg.title:
            self.base_title = cfg.title
            self.setWindowTitle(
                f"{self.base_title} [临时会话 · 关闭将自动清理]" if self.ephemeral_paths else self.base_title
            )
        if cfg.ephemeral is True:
            candidate = self.capture.case.archive_path or (
                self.capture.case.sources[0].path if self.capture.case.sources else None
            )
            if candidate:
                self.register_ephemeral_path(str(candidate))
        disp = cfg.display
        if disp.sinc is not None and self.sinc.isChecked() != disp.sinc:
            self.sinc.setChecked(disp.sinc)
        if disp.envelope is not None and self.envelope.isChecked() != disp.envelope:
            self.envelope.setChecked(disp.envelope)
        if disp.markers is not None and self.markers.isChecked() != disp.markers:
            self.markers.setChecked(disp.markers)
        if disp.measure is not None and self.measure.isChecked() != disp.measure:
            self.measure.setChecked(disp.measure)
        if disp.snap is not None and self.snap.isChecked() != disp.snap:
            self.snap.setChecked(disp.snap)
        if disp.show_zoom_bar is not None:
            self.toggle_zoom_bar(disp.show_zoom_bar)
        if disp.show_directory_bar is not None:
            self.toggle_directory_bar(disp.show_directory_bar)
        if disp.hud is not None:
            self.toggle_hud(disp.hud)
        if disp.zen_mode is not None:
            self.toggle_zen_mode(disp.zen_mode)

        if cfg.pages:
            avail = list(self.capture.signals.keys())
            pages = []
            for pcfg in cfg.pages:
                panes = []
                for pane_cfg in pcfg.panes:
                    resolved_keys = []
                    resolved_styles = {}
                    for wanted in pane_cfg.signals:
                        matched = resolve_signal_key(wanted, avail)
                        if matched and matched not in resolved_keys:
                            resolved_keys.append(matched)
                            if wanted in pane_cfg.styles:
                                resolved_styles[matched] = dict(pane_cfg.styles[wanted])
                    if resolved_keys:
                        panes.append(PaneSetup(
                            keys=resolved_keys,
                            y_range=pane_cfg.y_range,
                            y_locked=pane_cfg.y_range is not None,
                            styles=resolved_styles,
                        ))
                if panes:
                    pages.append(Page(
                        title=pcfg.title,
                        panes=panes,
                        bounds=pcfg.bounds,
                        columns=pcfg.columns,
                        auto_y=pcfg.auto_y,
                        show_cursors=pcfg.show_cursors,
                    ))
            if pages:
                active = min(cfg.active_page, len(pages) - 1)
                self.workspace = Workspace(pages=pages, active=active)
                self.workspaces[self.capture.case.id] = self.workspace
                self.page = self.workspace.pages[active]
                self.refresh_tabs()
                self.show_page()

        if disp.y_cursors is not None:
            self.toggle_y_cursors(disp.y_cursors)
        if cfg.zoom is not None:
            self.apply_focus(zoom_range=cfg.zoom)
        return True

    def _on_ipc_open_options(self, _path, diagnosis_path, zoom_range):
        self.apply_focus(diagnosis_path=diagnosis_path, zoom_range=zoom_range)

    def _on_ipc_focus(self, _path, focus_meta):
        if isinstance(focus_meta, dict):
            self.apply_focus(focus_meta=focus_meta)

    @QtCore.Slot(str)
    def _on_ipc_config(self, config_path):
        try:
            cfg = load_scope_config(config_path)
            if self.pending_documents:
                self.pending_documents[-1] = (self.pending_documents[-1], cfg)
            else:
                self.apply_scope_config(cfg)
        except (OSError, ValueError) as exc:
            self.last_config_result = {"ok": False, "pending": False, "config": config_path,
                                       "errors": [{"kind": "input", "message": str(exc)}]}
            self.statusBar().showMessage(f"配置 JSON 加载失败：{exc}")
    @staticmethod
    def button(title, callback, shortcut=None):
        button = Qt.QPushButton(title)
        button.clicked.connect(lambda: callback())
        if shortcut:
            button.setShortcut(QtGui.QKeySequence(shortcut))
        return button

    def activate_empty(self):
        if self.capture is None:
            self.open_file()
        else:
            self.add_pane()

    def open_file(self):
        if self.busy:
            return
        filename, _ = Qt.QFileDialog.getOpenFileName(
            self, "打开结果文件", str(self.directory), "波形文件 (*.wfs *.csv *.csv.gz *.npz)"
        )
        if filename:
            self.add_file(filename)

    def add_file(self, filename, *, follow_directory=True):
        if self.busy:
            return False
        try:
            case = file_case(filename)
        except (OSError, RuntimeError, ValueError) as error:
            self.statusBar().showMessage(str(error))
            return False
        index = self.cases.findData(case.id)
        self.store.cases[case.id] = case
        with QtCore.QSignalBlocker(self.cases):
            if index < 0:
                self.cases.addItem(case.label, case.id)
                index = self.cases.count() - 1
            else:
                self.cases.setItemText(index, case.label)
            self.cases.setCurrentIndex(index)
        self.load_case(follow_directory=follow_directory)
        return True

    def refine_view(self):
        self.refine_timer.stop()
        if (self.capture is None or self.detail_running or not self.panes or self.busy
                or self.active_bode_path is not None or self.detail_builder is None
                or (self.detail_supported and not self.detail_supported(self.capture))):
            return
        start, stop = self.time_range()
        self.detail_request = (self.capture, self.page, start, stop)
        self.detail_running = True
        self.detail_button.setEnabled(False)
        self.statusBar().showMessage("正在从工程检查点重算所选区间…")
        self.workers.start(Job(partial(self.detail_builder, self.capture, start / 1000, stop / 1000),
                               self.refined))

    @QtCore.Slot(object, object)
    def refined(self, result, error):
        self.detail_running = False
        self.detail_button.setEnabled(True)
        source, page, start, stop = self.detail_request
        self.detail_request = None
        if (source is not self.capture or page is not self.page or tuple(self.time_range()) != (start, stop)
                or self.active_bode_path is not None):
            return
        if error:
            self.statusBar().showMessage(error)
        elif self.add_file(result):
            self.detail_page = (str(Path(result).resolve()), [list(p.keys) for p in page.panes], page.columns)

    def _remember_opened_path(self, path: Path):
        if path.is_absolute() and path.is_file():
            filename = str(path)
            self.recent_files = [filename, *(item for item in self.recent_files if item != filename)][:RECENT_LIMIT]
            self.settings.setValue("files/recent", self.recent_files)
            if self.follow_directory and path.parent != self.directory and self.show_directory(path.parent):
                self.settings.setValue("files/directory", str(path.parent))
            self.settings.sync()
            self.refresh_recent_menu()

    def _show_bode_case(self, case, *, follow_directory=True):
        self.save_page()
        self.follow_directory = follow_directory
        try:
            self.bode_panel.load_fra_file(case.id)
        except Exception as error:
            self.statusBar().showMessage(f"无法读取 Bode/FRA CSV：{error}")
            return
        self.close_magnetic_view()
        self.active_bode_path = str(case.id)
        path = Path(case.id)
        self._remember_opened_path(path)
        self._watch_file(path if path.is_file() else None)
        self.layout_tools.setVisible(False)
        self.measure_panel.setVisible(False)
        self.waveform_menu.setEnabled(False)
        self.overview.hide()
        self.overview_caption.hide()
        self.cursor_readout.hide()
        self.display.setCurrentWidget(self.bode_panel)
        self.reload_button.setEnabled(True)
        self.statusBar().showMessage(f"Bode / 扫频视图 · {case.label}")

    def load_case(self, *, follow_directory=True):
        if self.busy:
            return
        case_id = self.cases.currentData()
        if not case_id:
            return
        case = self.store.cases.get(case_id)
        if case is not None and getattr(case, "kind", "waveform") == "bode":
            self._show_bode_case(case, follow_directory=follow_directory)
            return
        self.busy = True
        self.follow_directory = follow_directory
        self.cases.setEnabled(False)
        self.open_button.setEnabled(False)
        self.recent_button.setEnabled(False)
        self.recent_menu.setEnabled(False)
        self.navigation.setEnabled(False)
        self.layout_tools.setEnabled(False)
        self.waveform_menu.setEnabled(False)
        self.display.setEnabled(False)
        self.statusBar().showMessage("读取仿真记录…")
        self.workers.start(Job(partial(self.store.get, case_id), self.loaded))

    @QtCore.Slot(object, object)
    def loaded(self, capture, error):
        self.busy = False
        if self.pending_documents:
            QtCore.QTimer.singleShot(0, self.open_pending_documents)
        self.cases.setEnabled(True)
        self.open_button.setEnabled(True)
        self.recent_button.setEnabled(True)
        self.recent_menu.setEnabled(True)
        self.navigation.setEnabled(True)
        self.display.setEnabled(True)
        if error:
            if self._pending_config is not None:
                self._pending_config = None
                self.last_config_result.update(pending=False, ok=False,
                                               errors=[{"kind": "input", "message": str(error)}])
            if self.capture:
                with QtCore.QSignalBlocker(self.cases):
                    self.cases.setCurrentIndex(self.cases.findData(self.capture.case.id))
                self.layout_tools.setVisible(True)
                self.layout_tools.setEnabled(True)
                self.waveform_menu.setEnabled(bool(self.panes) and self.active_bode_path is None)
                self.measure_panel.setVisible(self.measure.isChecked())
            self.statusBar().showMessage(error)
            return
        self.save_page()
        self.close_magnetic_view()
        self.active_bode_path = None
        self.capture = capture
        path = Path(capture.case.id)
        self._remember_opened_path(path)
        if self.detail_button:
            supported = self.detail_supported is None or self.detail_supported(capture)
            self.detail_button.setVisible(supported)
            self.auto_detail.setVisible(supported)
            self.refine_timer.stop()
        if capture.case.id not in self.workspaces or self.force_fit_next:
            restored = None
            if capture.case.id not in self.workspaces:
                restored = self.restore_workspace_layout(capture)
            self.workspaces[capture.case.id] = restored or self.default_workspace()
        self.force_fit_next = False
        self.workspace = self.workspaces[capture.case.id]
        if self.detail_page and self.detail_page[0] == capture.case.id:
            _, groups, columns = self.detail_page
            self.detail_page = None
            panes = [PaneSetup([k for k in group if k in capture.signals]) for group in groups]
            panes = [pane for pane in panes if pane.keys]
            if panes:
                self.workspace.pages.insert(0, Page("区间重算", panes, self.full_range(), columns))
                self.workspace.active = 0
        self._watch_file(path if path.is_file() else None)
        self.reload_button.setEnabled(self.capture is not None)
        self.refresh_tabs()
        self.empty_button.setText("+ 添加第一个窗格")
        self.empty_button.setEnabled(True)
        self.layout_tools.setVisible(True)
        self.layout_tools.setEnabled(True)
        self.measure_panel.setVisible(self.measure.isChecked())
        self.refresh_diagnosis_menu()
        pending_cfg = getattr(self, "_pending_config", None)
        if pending_cfg is not None:
            self._pending_config = None
            self.apply_scope_config(pending_cfg)
        pending = getattr(self, "_pending_focus", None)
        if pending is not None:
            self._pending_focus = None
            fm = pending[2] if len(pending) > 2 else None
            self.apply_focus(diagnosis_path=pending[0], zoom_range=pending[1], focus_meta=fm)
        warning = f" · {len(capture.warnings)} 个来源无法读取" if capture.warnings else ""
        if pending_cfg is None or self.last_config_result["ok"]:
            self.statusBar().showMessage(f"{len(capture.signals)} 个可用信号 · {capture.case.label}{warning}")
        QtCore.QTimer.singleShot(150, self.check_renderer)

    def default_workspace(self):
        keys = self.capture.signals
        pages = []
        for preset in self.capture.case.presets:
            panes = [PaneSetup([key for key in overlay if key in keys]) for overlay in preset.panes]
            panes = [pane for pane in panes if pane.keys]
            if panes:
                bounds = None
                if preset.bounds_s:
                    lower, upper = preset.bounds_s
                    if self.capture.lower <= lower < upper <= self.capture.upper:
                        bounds = lower * 1000, upper * 1000
                pages.append(Page(preset.title, panes, bounds, columns=preset.columns))
        if not pages:
            pages.append(Page("全程波形", [PaneSetup([key]) for key in list(keys)[:4]]))
        return Workspace(pages)

    def _layout_key(self, case_id=None):
        ident = self.capture.case.id if case_id is None else case_id
        return "layouts/" + hashlib.sha1(str(ident).encode("utf-8")).hexdigest()

    def restore_workspace_layout(self, capture):
        raw = self.settings.value(self._layout_key(capture.case.id), "", type=str)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return self._workspace_layout_from_data(data, capture)

    def apply_workspace_data(self, data):
        """Apply a saved layout snapshot to the currently loaded capture."""
        if self.capture is None or not isinstance(data, dict):
            return False
        workspace = self._workspace_layout_from_data(data, self.capture)
        if workspace is None:
            return False
        self.workspaces[self.capture.case.id] = workspace
        self.workspace = workspace
        self.refresh_tabs()
        return True

    def _workspace_layout_from_data(self, data, capture):
        try:
            available = set(capture.signals)
            pages = []
            for entry in data.get("pages", []):
                panes = []
                for pane in entry.get("panes", []):
                    keys = [key for key in pane.get("keys", []) if key in available]
                    if not keys:
                        continue
                    hidden = set(pane.get("hidden", [])) & set(keys)
                    y_range = pane.get("y_range")
                    if not isinstance(y_range, list) or len(y_range) != 2:
                        y_range = None
                    styles = pane.get("styles") if isinstance(pane.get("styles"), dict) else {}
                    clean_styles = {}
                    for style_key, style in styles.items():
                        if style_key not in keys or not isinstance(style, dict):
                            continue
                        cleaned = {}
                        if isinstance(style.get("color"), str):
                            cleaned["color"] = style["color"]
                        if isinstance(style.get("width"), (int, float)):
                            cleaned["width"] = float(style["width"])
                        if cleaned:
                            clean_styles[style_key] = cleaned
                    panes.append(PaneSetup(
                        keys, tuple(y_range) if y_range else None,
                        hidden=hidden, styles=clean_styles))
                if not panes:
                    continue
                bounds = entry.get("bounds")
                if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                    bounds = None
                times = entry.get("times")
                if not isinstance(times, (list, tuple)) or len(times) != 2:
                    times = None
                columns = 2 if entry.get("columns") == 2 else 1
                selected = min(max(int(entry.get("selected", 0)), 0), len(panes) - 1)
                bookmarks = []
                for item in entry.get("bookmarks", []):
                    if (isinstance(item, (list, tuple)) and len(item) == 2
                            and all(isinstance(value, (int, float)) for value in item)):
                        bookmarks.append([float(item[0]), float(item[1])])
                    else:
                        bookmarks.append(None)
                pages.append(Page(
                    str(entry.get("title", "波形页")), panes,
                    tuple(bounds) if bounds else None, columns, selected,
                    list(times) if times else None,
                    bool(entry.get("show_cursors", False)), bool(entry.get("auto_y", True)),
                    bookmarks=bookmarks))
            if not pages:
                return None
            active = min(max(int(data.get("active", 0)), 0), len(pages) - 1)
            workspace = Workspace(pages, active)
            windows = []
            for item in data.get("diagnosis_windows", []):
                if isinstance(item, (list, tuple)) and len(item) == 3:
                    windows.append((float(item[0]), float(item[1]), str(item[2])))
            workspace.diagnosis_windows = windows
            return workspace
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def configure_evidence_tracks(self, keys=("vout_v", "il_a", "pwm_h", "pwm_l")):
        """Show the evidence channels as one track per signal."""
        if self.capture is None:
            return False
        available = [key for key in keys if key in self.capture.signals]
        if not available:
            return False
        panes = [PaneSetup([key]) for key in available]
        page = Page("验收分轨", panes, self.full_range(), 1)
        workspace = Workspace([page], 0)
        self.workspaces[self.capture.case.id] = workspace
        self.workspace = workspace
        self.refresh_tabs()
        return True

    def focus_signal_window(self, signal_id, t_start_s=None, t_stop_s=None):
        """Select a signal, zoom to a data-seconds window and place A/B cursors."""
        if self.capture is None or self.workspace is None:
            return False
        if signal_id not in self.capture.signals:
            return False
        self._active_pane_setup()
        page = self.page
        if page is None or not page.panes:
            return False
        changed = False
        found = False
        for setup in page.panes:
            if signal_id in setup.keys:
                found = True
                if signal_id in setup.hidden:
                    setup.hidden.discard(signal_id)
                    changed = True
                break
        if not found:
            page.panes[0].keys.append(signal_id)
            changed = True
        if changed:
            self.rebuild_panes()
        index = self.measure_signal.findData(signal_id)
        if index >= 0:
            self.measure_signal.setCurrentIndex(index)
        if t_start_s is not None and t_stop_s is not None:
            lo = max(self.capture.lower, float(t_start_s))
            hi = min(self.capture.upper, float(t_stop_s))
            if lo < hi:
                self.set_range(lo * 1000.0, hi * 1000.0)
                self.refresh_zoom()
                self.times = [lo * 1000.0, hi * 1000.0]
                self.ab.setChecked(True)
                self.toggle_cursors()
                self.measure.setChecked(True)
                self.toggle_measurements()
        self.refresh_cursor_readout()
        return True

    def clear_document(self, message=""):
        """Return Scope to its empty state without presenting stale waveforms."""
        self.pending_documents.clear()
        self.capture = None
        self.workspace = None
        self.page = None
        self.panes = []
        self.times = None
        self.watched_file = None
        self.display.setCurrentWidget(self.empty)
        self.empty_button.setText("打开波形文件…")
        self.empty_button.setEnabled(True)
        self.cursor_readout.hide()
        if message:
            self.statusBar().showMessage(message)

    def workspace_to_json(self):
        if self.workspace is None:
            return None
        self.save_page()
        pages = []
        for page in self.workspace.pages:
            panes = [
                {
                    "keys": list(setup.keys),
                    "hidden": sorted(setup.hidden),
                    "y_range": list(setup.y_range) if setup.y_range else None,
                    "styles": dict(setup.styles),
                }
                for setup in page.panes
            ]
            pages.append({
                "title": page.title, "panes": panes, "columns": page.columns,
                "selected": page.selected,
                "bounds": list(page.bounds) if page.bounds else None,
                "times": list(page.times) if page.times else None,
                "show_cursors": page.show_cursors, "auto_y": page.auto_y,
                "bookmarks": list(page.bookmarks),
            })
        return {
            "active": self.workspace.active, "pages": pages,
            "diagnosis_windows": [list(window) for window in self.workspace.diagnosis_windows],
        }

    def schedule_layout_save(self):
        if self.capture is not None and self.workspace is not None:
            self.layout_save.start()

    def persist_workspace(self):
        if self.capture is None or self.workspace is None:
            return
        data = self.workspace_to_json()
        if data is None:
            return
        try:
            self.settings.setValue(self._layout_key(), json.dumps(data, ensure_ascii=False))
            self.settings.sync()
        except (TypeError, ValueError):
            pass

    def refresh_tabs(self):
        with QtCore.QSignalBlocker(self.tabs):
            while self.tabs.count():
                self.tabs.removeTab(self.tabs.count() - 1)
            for page in self.workspace.pages:
                self.tabs.addTab(page.title)
            self.tabs.setCurrentIndex(self.workspace.active)
        self.page = self.workspace.pages[self.workspace.active]
        self.show_page()

    def select_page(self, index):
        if self.workspace is None or index < 0 or index == self.workspace.active:
            return
        self.save_page()
        self.workspace.active = index
        self.page = self.workspace.pages[index]
        self.show_page()

    def new_page(self):
        if self.workspace is None:
            return
        self.save_page()
        pages = self.workspace.pages
        number = 1
        titles = {page.title for page in pages}
        while f"波形页 {number}" in titles:
            number += 1
        pages.append(Page(f"波形页 {number}"))
        self.workspace.active = len(pages) - 1
        self.refresh_tabs()

    def rename_page(self, index):
        if self.workspace is None or not 0 <= index < len(self.workspace.pages):
            return
        page = self.workspace.pages[index]
        title, ok = Qt.QInputDialog.getText(self, "重命名页面", "页面名称", text=page.title)
        if ok and title.strip():
            page.title = title.strip()
            self.tabs.setTabText(index, page.title)

    def close_page(self, index):
        self.save_page()
        pages = self.workspace.pages
        active = self.workspace.active
        pages.pop(index)
        if not pages:
            pages.append(Page("波形页 1"))
        self.workspace.active = min(active - (index < active), len(pages) - 1)
        self.refresh_tabs()

    def save_page(self):
        if self.page is None:
            return
        self.page.times = None if self.times is None else self.times.copy()
        self.page.show_cursors = self.ab.isChecked()
        self.page.show_y_cursors = self.y_cursors_action.isChecked()
        self.page.auto_y = self.auto_y.isChecked()
        for setup, pane in zip(self.page.panes, self.panes):
            if setup.y_locked or not self.page.auto_y:
                setup.y_range = tuple(pane.plot.viewRange()[1])

    def show_page(self):
        self.times = None if self.page.times is None else self.page.times.copy()
        if self.playing:
            self.playback.stop()
            self.playing = False
        self.view_history.clear()
        self.view_forward.clear()
        self.ab.setChecked(self.page.show_cursors)
        with QtCore.QSignalBlocker(self.y_cursors_action):
            self.y_cursors_action.setChecked(bool(self.page.show_y_cursors))
        if hasattr(self, "y_cur_btn"):
            with QtCore.QSignalBlocker(self.y_cur_btn):
                self.y_cur_btn.setChecked(bool(self.page.show_y_cursors))
        with QtCore.QSignalBlocker(self.auto_y):
            self.auto_y.setChecked(self.page.auto_y)
        self.rebuild_panes()

    def check_renderer(self):
        view = self.canvas.viewport()
        if not self.use_gl:
            return
        if isinstance(view, QOpenGLWidget) and view.isValid():
            self.renderer.setText("OpenGL 绘图")
        else:
            self.canvas.useOpenGL(False)
            self.use_gl = False
            self.renderer.setText("CPU 绘图")
            self.settings.setValue("ui/use_gl", False)
            self.settings.sync()
            if self.cpu_render_action is not None:
                with QtCore.QSignalBlocker(self.cpu_render_action):
                    self.cpu_render_action.setChecked(True)
            self.statusBar().showMessage("OpenGL 初始化失败，已切换到 CPU 绘图")
            self.canvas.viewport().installEventFilter(self)
            self.canvas.viewport().update()

    def toggle_toolbar(self, visible):
        widget = getattr(self, "toolbar_widget", None)
        if widget is not None:
            widget.setVisible(bool(visible))
        self.settings.setValue("ui/toolbar", bool(visible))
        self.settings.sync()

    def toggle_zoom_bar(self, visible):
        self._zoom_bar_enabled = bool(visible)
        if hasattr(self, "show_zoom_bar_action"):
            with QtCore.QSignalBlocker(self.show_zoom_bar_action):
                self.show_zoom_bar_action.setChecked(self._zoom_bar_enabled)
        if hasattr(self, "overview_container"):
            self.overview_container.setVisible(self._zoom_bar_enabled and not self._zen_mode)
        self.settings.setValue("ui/zoom_bar", self._zoom_bar_enabled)
        self.settings.sync()
        self.statusBar().showMessage(
            "Zoom Bar: Shown (F9) / 缩放总览栏：已显示" if self._zoom_bar_enabled
            else "Zoom Bar: Hidden (F9) / 缩放总览栏：已隐藏"
        )

    def toggle_directory_bar(self, visible):
        self._directory_bar_enabled = bool(visible)
        if hasattr(self, "show_directory_action"):
            with QtCore.QSignalBlocker(self.show_directory_action):
                self.show_directory_action.setChecked(self._directory_bar_enabled)
        if hasattr(self, "navigation"):
            self.navigation.setVisible(self._directory_bar_enabled and not self._zen_mode)
        self.settings.setValue("ui/directory_bar", self._directory_bar_enabled)
        self.settings.sync()
        self.statusBar().showMessage(
            "Directory Bar: Shown (F8) / 波形目录栏：已显示" if self._directory_bar_enabled
            else "Directory Bar: Hidden (F8) / 波形目录栏：已隐藏"
        )

    def toggle_hud(self, visible):
        self._hud_enabled = bool(visible)
        if hasattr(self, "show_hud_action"):
            with QtCore.QSignalBlocker(self.show_hud_action):
                self.show_hud_action.setChecked(self._hud_enabled)
        self.settings.setValue("ui/hud", self._hud_enabled)
        self.settings.sync()
        self.refresh_hud()

    def toggle_auto_popup_analysis(self, enabled):
        self._auto_popup_analysis = bool(enabled)
        if hasattr(self, "auto_popup_analysis_action"):
            with QtCore.QSignalBlocker(self.auto_popup_analysis_action):
                self.auto_popup_analysis_action.setChecked(self._auto_popup_analysis)
        self.settings.setValue("ui/auto_popup_analysis", self._auto_popup_analysis)
        self.settings.sync()
        self.statusBar().showMessage(
            "Auto-Popup Analysis Dialogs: Enabled / 自动弹出分析弹窗：已开启"
            if self._auto_popup_analysis
            else "Auto-Popup Analysis Dialogs: Disabled / 自动弹出分析弹窗：已关闭（默认）"
        )

    def toggle_zen_mode(self, enabled):
        enabled = bool(enabled)
        if enabled == self._zen_mode:
            return
        self._zen_mode = enabled
        if hasattr(self, "zen_mode_action"):
            with QtCore.QSignalBlocker(self.zen_mode_action):
                self.zen_mode_action.setChecked(enabled)
        if enabled:
            self._zen_saved_state = {
                "header": self.header_widget.isVisible(),
                "nav": self.navigation.isVisible(),
                "tools": self.layout_tools.isVisible(),
                "zoom": self.overview_container.isVisible(),
                "measure": self.measure_panel.isVisible(),
            }
            self.header_widget.hide()
            self.navigation.hide()
            self.layout_tools.hide()
            self.overview_container.hide()
            self.measure_panel.hide()
            self.statusBar().showMessage("Zen Mode ON (F11 / Esc to exit) / 极简看图模式已开启")
        else:
            self.header_widget.setVisible(self._zen_saved_state.get("header", True))
            self.navigation.setVisible(self._directory_bar_enabled)
            self.layout_tools.setVisible(self._zen_saved_state.get("tools", True))
            self.overview_container.setVisible(self._zoom_bar_enabled)
            self.measure_panel.setVisible(self.measure.isChecked())
            self.statusBar().showMessage("Zen Mode OFF / 已退出极简看图模式")
        self._position_hud()

    def show_shortcuts_dialog(self):
        html = (
            "<h3>SIM_YS Waveform Scope — Keyboard Shortcuts &amp; Controls / 快捷键与操作说明</h3>"
            "<table cellspacing='6' cellpadding='3'>"
            "<tr><td><b>F1 / ?</b></td><td>Show this shortcuts guide / 显示快捷键说明</td></tr>"
            "<tr><td><b>F11 / Esc</b></td><td>Toggle Zen Mode (clean full canvas) / 一键极简看图模式</td></tr>"
            "<tr><td><b>F10</b></td><td>Show / Hide Toolbar / 显示或隐藏工具栏</td></tr>"
            "<tr><td><b>F9</b></td><td>Show / Hide Zoom Overview &amp; Progress Bar / 显示或隐藏底部缩放栏</td></tr>"
            "<tr><td><b>F8 / Ctrl+L</b></td><td>Show / Focus Waveform Directory Bar / 显示或聚焦波形目录栏</td></tr>"
            "<tr><td><b>F7</b></td><td>Show / Hide Floating Measurement HUD / 显示或隐藏悬浮测量角标</td></tr>"
            "<tr><td><b>Z / Double-Click Plot</b></td><td>Maximize / Restore Active Pane / 放大或还原当前窗格</td></tr>"
            "<tr><td><b>Double-Click Header</b></td><td>Edit Pane Signals / 编辑当前窗格信号</td></tr>"
            "<tr><td><b>C</b></td><td>Toggle Vertical A/B Time Cursors / 开启或关闭 A/B 时间游标</td></tr>"
            "<tr><td><b>H</b></td><td>Toggle Horizontal Y1/Y2 Reference Cursors / 开启或关闭水平参考游标</td></tr>"
            "<tr><td><b>S / E / I / D</b></td><td>Snap / Edge Markers / Sinc Interpolation / Envelope</td></tr>"
            "<tr><td><b>M</b></td><td>Toggle Bottom Measurement Table / 展开或收起底部测量表格</td></tr>"
            "<tr><td><b>Ctrl+M</b></td><td>Add Math Channel (e.g. vds * id, moving_avg) / 新建数学运算通道</td></tr>"
            "<tr><td><b>F / + / -</b></td><td>Fit Full Range / Zoom In / Zoom Out / 全览与缩放</td></tr>"
            "<tr><td><b>Alt+← / Alt+→</b></td><td>View History Back / Forward / 视窗历史后退与前进</td></tr>"
            "<tr><td><b>Ctrl+Shift+1..3 / Ctrl+1..3</b></td><td>Save / Jump Zoom Bookmarks / 保存与跳转缩放书签</td></tr>"
            "<tr><td><b>Shift + Drag Zoom Bar</b></td><td>10x Ultra-Fine Scrubbing / 10 倍超精细拖动进度条</td></tr>"
            "<tr><td><b>Ctrl+S / Ctrl+R</b></td><td>Save .wfs Archive / Reload File / 保存波形或刷新文件</td></tr>"
            "</table>"
        )
        box = Qt.QMessageBox(self)
        box.setWindowTitle("Shortcuts & Guide / 快捷键说明")
        box.setTextFormat(QtCore.Qt.TextFormat.RichText)
        box.setText(html)
        box.exec()

    def toggle_maximize_pane(self):
        if self.page is None or not self.panes:
            return
        if self.page.maximized_pane is not None:
            self.page.maximized_pane = None
            self.statusBar().showMessage("Restored multi-pane layout / 已还原多窗格布局")
        else:
            self.page.maximized_pane = self.page.selected
            self.statusBar().showMessage(
                f"Maximized Pane {self.page.selected + 1} (Z or Esc to restore) / 已全屏放大窗格 {self.page.selected + 1}"
            )
        self.rebuild_panes()

    def _on_y_cur_btn(self):
        self.toggle_y_cursors(self.y_cur_btn.isChecked())

    def toggle_y_cursors(self, checked):
        checked = bool(checked)
        if hasattr(self, "y_cursors_action"):
            with QtCore.QSignalBlocker(self.y_cursors_action):
                self.y_cursors_action.setChecked(checked)
        if hasattr(self, "y_cur_btn"):
            with QtCore.QSignalBlocker(self.y_cur_btn):
                self.y_cur_btn.setChecked(checked)
        if self.page is None:
            return
        self.page.show_y_cursors = checked
        if checked and 0 <= self.page.selected < len(self.panes):
            idx = self.page.selected
            if idx not in self.page.y_cursor_values:
                y0, y1 = self.panes[idx].plot.viewRange()[1]
                span = y1 - y0
                self.page.y_cursor_values[idx] = (y0 + 0.25 * span, y0 + 0.75 * span)
        self.sync_y_cursors()
        self.refresh_hud()
        self.refresh_cursor_readout()

    def sync_y_cursors(self):
        if self.page is None:
            return
        show = bool(self.page.show_y_cursors)
        for idx, pane in enumerate(self.panes):
            active_show = show and idx == self.page.selected
            if active_show:
                if idx not in self.page.y_cursor_values:
                    y0, y1 = pane.plot.viewRange()[1]
                    span = y1 - y0
                    self.page.y_cursor_values[idx] = (y0 + 0.25 * span, y0 + 0.75 * span)
                vals = self.page.y_cursor_values[idx]
                for slot, line in enumerate(pane.y_cursors):
                    with QtCore.QSignalBlocker(line):
                        line.setValue(vals[slot])
                    line.show()
            else:
                for line in pane.y_cursors:
                    line.hide()

    def y_cursor_moved(self, pane_index, slot, line):
        if self.page is None or not 0 <= pane_index < len(self.panes):
            return
        cur = list(self.page.y_cursor_values.get(pane_index, (0.0, 1.0)))
        cur[slot] = float(line.value())
        self.page.y_cursor_values[pane_index] = (cur[0], cur[1])
        self.refresh_hud()
        self.refresh_cursor_readout()

    def toggle_y_lock(self, locked=None):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        idx = self.page.selected
        setup = self.page.panes[idx]
        pane = self.panes[idx]
        new_locked = (not setup.y_locked) if locked is None else bool(locked)
        setup.y_locked = new_locked
        if new_locked:
            setup.y_range = tuple(pane.plot.viewRange()[1])
            pane.plot.getViewBox().setMouseEnabled(x=True, y=True)
            self.statusBar().showMessage(
                f"Pane {idx + 1} Y-axis locked [{setup.y_range[0]:.4g}, {setup.y_range[1]:.4g}] / 已锁定窗格 {idx + 1} Y 轴"
            )
        else:
            setup.y_range = None
            pane.plot.getViewBox().setMouseEnabled(x=True, y=not self.auto_y.isChecked())
            self.statusBar().showMessage(f"Pane {idx + 1} Y-axis unlocked (Auto) / 已解除窗格 {idx + 1} Y 轴锁定")
        self.refresh_headers()
        self.update_view()

    def prompt_y_range(self):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        idx = self.page.selected
        setup = self.page.panes[idx]
        pane = self.panes[idx]
        y0, y1 = setup.y_range if setup.y_range is not None else pane.plot.viewRange()[1]
        dialog = Qt.QDialog(self)
        dialog.setWindowTitle(f"Set Y Range — Pane {idx + 1} / 设置 Y 轴范围")
        form = Qt.QFormLayout(dialog)
        min_edit = Qt.QLineEdit(f"{y0:.6g}")
        max_edit = Qt.QLineEdit(f"{y1:.6g}")
        form.addRow("Y Min / 下限:", min_edit)
        form.addRow("Y Max / 上限:", max_edit)
        buttons = Qt.QDialogButtonBox(
            Qt.QDialogButtonBox.StandardButton.Ok | Qt.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != Qt.QDialog.DialogCode.Accepted:
            return
        try:
            lo = float(min_edit.text().strip())
            hi = float(max_edit.text().strip())
            if lo >= hi:
                raise ValueError("Y Min must be less than Y Max / 下限必须小于上限")
        except ValueError as err:
            Qt.QMessageBox.warning(self, "Invalid Y Range / 无效范围", str(err))
            return
        setup.y_range = (lo, hi)
        setup.y_locked = True
        pane.plot.setYRange(lo, hi, padding=0)
        self.refresh_headers()
        self.update_view()

    def reset_y_range(self):
        self.toggle_y_lock(False)

    def add_math_channel(self, name, expr, *, unit="", label=None, add_to_pane=True):
        if self.capture is None:
            raise ValueError("No waveform loaded / 尚未加载波形")
        sig = evaluate_math_channel(name, expr, self.capture.signals, unit=unit, label=label)
        self.capture.signals[sig.id] = sig
        if add_to_pane and self.page is not None:
            self.save_page()
            self.page.panes.append(PaneSetup([sig.id]))
            self.page.selected = len(self.page.panes) - 1
            self.page.maximized_pane = None
            self.rebuild_panes()
            self.statusBar().showMessage(f"Added Math Channel '{sig.id}' = {expr} / 已创建数学通道")
        return sig

    def prompt_math_channel(self):
        if self.capture is None:
            self.statusBar().showMessage("Load a waveform first / 请先加载波形文件")
            return
        dialog = Qt.QDialog(self)
        dialog.setWindowTitle("Add Math Channel / 新建数学运算通道")
        dialog.resize(460, 240)
        layout = Qt.QVBoxLayout(dialog)
        hint = Qt.QLabel(
            "信号短名或完整键 · 函数名大小写均可 · 时间单位 s，角度 rad\n"
            "+ − * / **  abs sqrt clip pow exp ln log10 sin cos tan asin acos atan atan2\n"
            "diff(x)  integrate(x)  moving_avg(x,n)  rms_window(x,n)\n"
            "AVG(x) 时间平均 · MEAN(x) 采样平均 · RMS(x) · min max p2p\n"
            "PF(v,i)  THD(i,50,40) [%]  FFT(i,150) [150 Hz 峰值幅度]\n"
            "统计量覆盖公共时段，显示为水平线。完整频谱请打开区间测量 / FFT。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = Qt.QFormLayout()
        name_edit = Qt.QLineEdit("math_1")
        expr_edit = Qt.QLineEdit()
        expr_edit.setPlaceholderText("e.g. vds * id  or  vout - 12.0")
        unit_edit = Qt.QLineEdit()
        unit_edit.setPlaceholderText("e.g. W, V, A (optional)")
        add_new_pane = Qt.QCheckBox("Add to new pane / 新建窗格显示")
        add_new_pane.setChecked(True)
        form.addRow("Name / 通道名:", name_edit)
        form.addRow("Expression / 表达式:", expr_edit)
        form.addRow("Unit / 单位:", unit_edit)
        form.addRow("", add_new_pane)
        layout.addLayout(form)
        buttons = Qt.QDialogButtonBox(
            Qt.QDialogButtonBox.StandardButton.Ok | Qt.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != Qt.QDialog.DialogCode.Accepted:
            return
        try:
            sig = self.add_math_channel(
                name_edit.text(),
                expr_edit.text(),
                unit=unit_edit.text(),
                add_to_pane=add_new_pane.isChecked(),
            )
            if not add_new_pane.isChecked() and self.page is not None and 0 <= self.page.selected < len(self.page.panes):
                setup = self.page.panes[self.page.selected]
                if sig.id not in setup.keys:
                    setup.keys.append(sig.id)
                    self.set_traces(self.panes[self.page.selected], setup.keys, self.page.selected, setup)
                    self.refresh_measure_signal()
                    self.refresh_headers()
                    self.update_view()
        except ValueError as err:
            Qt.QMessageBox.warning(self, "Math Channel Error / 表达式错误", str(err))

    def toggle_cpu_renderer(self, checked):
        self.settings.setValue("ui/use_gl", not bool(checked))
        self.settings.sync()
        self.statusBar().showMessage(
            "CPU 绘图：下个窗口生效" if checked else "OpenGL 绘图：下个窗口生效")

    def save_bookmark(self, index):
        if self.page is None:
            return
        bookmarks = list(self.page.bookmarks or [])
        while len(bookmarks) < 3:
            bookmarks.append(None)
        lower, upper = self.time_range()
        bookmarks[index] = [lower, upper]
        self.page.bookmarks = bookmarks
        self.schedule_layout_save()
        self.statusBar().showMessage(
            f"已保存书签 {index + 1}：{lower:.9g} – {upper:.9g} ms")

    def jump_bookmark(self, index):
        if self.page is None or not self.page.bookmarks:
            return
        bookmarks = self.page.bookmarks
        if index >= len(bookmarks) or not bookmarks[index]:
            self.statusBar().showMessage(f"书签 {index + 1} 尚未保存")
            return
        lower, upper = bookmarks[index]
        full_lower, full_upper = self.full_range()
        lower = max(full_lower, min(float(lower), full_upper))
        upper = max(full_lower, min(float(upper), full_upper))
        if upper <= lower:
            return
        self.set_range(lower, upper)
        self.refresh_zoom()
        self.statusBar().showMessage(
            f"已跳到书签 {index + 1}：{lower:.9g} – {upper:.9g} ms")

    def set_annotation(self, text):
        if self.page is None or not 0 <= self.page.selected < len(self.panes):
            return
        pane = self.panes[self.page.selected]
        if pane.annotation is None:
            item = pg.TextItem(
                anchor=(0, 0), color="#f7d58b",
                fill=pg.mkBrush(16, 27, 40, 210), border=pg.mkPen("#7c8a99"))
            item.setZValue(20)
            pane.plot.addItem(item, ignoreBounds=True)
            pane.annotation = item
        pane.annotation_text = text
        pane.annotation.setText(text)
        self.update_view()
        self.statusBar().showMessage("已把测量摘要标注到当前窗格")

    def clear_annotation(self):
        if self.page is None or not 0 <= self.page.selected < len(self.panes):
            return
        pane = self.panes[self.page.selected]
        pane.annotation_text = ""
        if pane.annotation is not None:
            pane.annotation.setVisible(False)
        self.statusBar().showMessage("已清除波形标注")

    def rebuild_panes(self):
        self.updating_range = True
        try:
            self.canvas.clear()
            self.panes.clear()
            self.sampling_notes.clear()
            count = len(self.page.panes)
            max_idx = self.page.maximized_pane
            if max_idx is not None and not (0 <= max_idx < count):
                self.page.maximized_pane = None
                max_idx = None
            columns = 1 if max_idx is not None else self.page.columns
            grid = self.canvas.ci.layout
            for index, setup in enumerate(self.page.panes):
                row, col = divmod(index, columns)
                is_visible = (max_idx is None) or (index == max_idx)
                is_bottom = (index == max_idx) if max_idx is not None else (index + columns >= count)
                self.create_plot(setup, index, row, col, is_bottom)
                pane = self.panes[-1]
                if not is_visible:
                    pane.label.setVisible(False)
                    pane.plot.setVisible(False)
                    pane.label.setMinimumHeight(0)
                    pane.label.setMaximumHeight(0)
                    pane.plot.setMinimumHeight(0)
                    pane.plot.setMaximumHeight(0)
                    grid.setRowMaximumHeight(row * 2, 0)
                    grid.setRowMaximumHeight(row * 2 + 1, 0)
                    grid.setRowStretchFactor(row * 2 + 1, 0)
                else:
                    grid.setRowMaximumHeight(row * 2, 24)
                    grid.setRowMaximumHeight(row * 2 + 1, 16777215)
                    grid.setRowStretchFactor(row * 2 + 1, 1)
            if max_idx is not None:
                self.canvas.setMinimumHeight(max(240, self.scroll.viewport().height() - 8))
            else:
                self.canvas.setMinimumHeight(134 * ((count + columns - 1) // columns))
        finally:
            self.updating_range = False
        self.display.setCurrentWidget(self.scroll if self.panes else self.empty)
        self.grid.setChecked(self.page.columns == 2)
        self.select_pane(min(self.page.selected, len(self.panes) - 1))
        self.mouse_mode()
        self.y_mode()
        self.set_range(*(self.page.bounds or self.full_range()))
        self.sync_cursors()
        self.sync_y_cursors()
        self.update_view()

    def create_plot(self, setup, index, row, col, bottom):
        label = self.canvas.addLabel("", row=row * 2, col=col, justify="left")
        label.setMinimumHeight(20)
        label.setPreferredHeight(20)
        label.setToolTip(
            "Double-click header to edit signals; double-click plot to maximize/restore; right-click for pane menu / "
            "双击标题编辑信号，双击波形区放大/还原窗格，右键管理窗格"
        )
        view = ScopeViewBox()
        view.box_applied.connect(self.refresh_zoom)
        plot = self.canvas.addPlot(row=row * 2 + 1, col=col, viewBox=view)
        plot.setMinimumHeight(100)
        try:
            plot.getAxis("left").enableAutoSIPrefix(True)
        except AttributeError:
            pass
        plot.setMenuEnabled(False)
        plot.hideButtons()
        plot.showGrid(x=True, y=True, alpha=0.26)
        plot.getAxis("left").setWidth(62)
        plot.getAxis("left").enableAutoSIPrefix(False)
        axis = plot.getAxis("bottom")
        axis.enableAutoSIPrefix(False)
        axis.setLabel("时间 / Time", units="ms")
        axis.showLabel(bottom)
        axis.setStyle(showValues=bottom)
        lower, upper = self.full_range()
        plot.setLimits(xMin=lower, xMax=upper, minXRange=1e-7)
        plot.getViewBox().disableAutoRange(pg.ViewBox.XAxis)
        plot.sigXRangeChanged.connect(self.sync_range)
        cursors = []
        for slot, color in enumerate(CURSOR_COLORS):
            line = pg.InfiniteLine(movable=True, pen=pg.mkPen(color, width=1), label="AB"[slot],
                                   labelOpts={"color": color, "position": 0.88})
            line.sigPositionChanged.connect(partial(self.cursor_moved, slot))
            plot.addItem(line, ignoreBounds=True)
            line.hide()
            cursors.append(line)
        y_cursors = []
        for slot, (y_color, y_lbl) in enumerate((("#ffd166", "Y1"), ("#ff6b6b", "Y2"))):
            y_pen = pg.mkPen(y_color, width=1.1, style=QtCore.Qt.PenStyle.DashLine)
            y_line = pg.InfiniteLine(
                angle=0, movable=True, pen=y_pen, label=y_lbl,
                labelOpts={"color": y_color, "position": 0.06},
            )
            y_line.sigPositionChanged.connect(partial(self.y_cursor_moved, index, slot))
            plot.addItem(y_line, ignoreBounds=True)
            y_line.hide()
            y_cursors.append(y_line)
        pane = Pane(plot, label, cursors, y_cursors=y_cursors)
        self.panes.append(pane)
        diff_curve = pg.PlotCurveItem(pen=pg.mkPen("#ff9f43", width=1.2), connect="finite")
        diff_curve.setVisible(False)
        plot.addItem(diff_curve)
        pane.diff_curve = diff_curve
        self.set_traces(pane, setup.keys, index, setup)
        if setup.y_range and (setup.y_locked or not self.auto_y.isChecked()):
            plot.setYRange(*setup.y_range, padding=0)

    def choose_signals(self, index, selected=()):
        prompt = f"{self.page.title} · 窗格 {index + 1} · 曲线选择"
        dialog = SignalPicker(self, prompt, self.capture.signals, selected)
        return dialog.keys() if dialog.exec() == Qt.QDialog.DialogCode.Accepted else None

    def add_pane(self):
        if self.page is None:
            return
        index = len(self.page.panes)
        keys = self.choose_signals(index)
        if keys:
            self.save_page()
            self.page.panes.append(PaneSetup(keys))
            self.page.selected = index
            self.rebuild_panes()
            pane = self.panes[index]
            self.scroll.ensureVisible(0, int(pane.label.geometry().top()), 0, 24)

    def edit_selected(self):
        if not self.panes:
            return
        index = self.page.selected
        setup = self.page.panes[index]
        keys = self.choose_signals(index, setup.keys)
        if keys is not None and keys != setup.keys:
            setup.keys = keys
            setup.hidden &= set(keys)
            setup.styles = {key: value for key, value in setup.styles.items() if key in keys}
            self.set_traces(self.panes[index], keys, index, setup)
            self.refresh_measure_signal()
            self.refresh_headers()
            self.update_view()

    def set_traces(self, pane, keys, index, setup=None):
        if setup is None:
            setup = self.page.panes[index]
        for curve, _ in pane.traces.values():
            pane.plot.removeItem(curve)
        for points in pane.points.values():
            pane.plot.removeItem(points)
        pane.traces.clear()
        pane.points.clear()
        for offset, key in enumerate(keys):
            if key not in self.capture.signals:
                continue
            style = setup.styles.get(key, {})
            color = style.get("color") or PALETTE[(index + offset) % len(PALETTE)]
            width = float(style.get("width", 1.0))
            curve = pg.PlotCurveItem(pen=pg.mkPen(color, width=width), connect="finite")
            curve.setVisible(key not in setup.hidden)
            pane.plot.addItem(curve)
            pane.traces[key] = curve, color
        pane.binary = len(pane.traces) == 1 and self.capture.signals[next(iter(pane.traces))].binary

    def select_pane(self, index):
        self.page.selected = index
        enabled = 0 <= index < len(self.panes)
        self.edit.setEnabled(enabled)
        self.pane_options.setEnabled(enabled)
        self.waveform_menu.setEnabled(enabled and self.active_bode_path is None)
        self.clear_bench_action.setEnabled(enabled and self.page.panes[index].bench_overlay is not None)
        if enabled and self.diff is not None:
            setup = self.page.panes[index]
            with QtCore.QSignalBlocker(self.diff):
                self.diff.setChecked(bool(setup.bench_diff and setup.bench_overlay is not None))
        self.refresh_measure_signal()
        self.refresh_headers()
        self.sync_y_cursors()
        self.refresh_hud()

    def refresh_measure_signal(self):
        key = self.measure_signal.currentData()
        with QtCore.QSignalBlocker(self.measure_signal):
            self.measure_signal.clear()
            if 0 <= self.page.selected < len(self.panes):
                pane = self.panes[self.page.selected]
                hidden = self.page.panes[self.page.selected].hidden
                for signal_id in pane.traces:
                    if signal_id in hidden:
                        continue
                    meta = self.capture.signals[signal_id].describe()
                    self.measure_signal.addItem(meta["label"], signal_id)
            self.measure_signal.setCurrentIndex(max(0, self.measure_signal.findData(key)))
        has_signal = self.measure_signal.count() > 0
        self.fft_button.setEnabled(has_signal)
        self.fft_action.setEnabled(has_signal)
        self.refresh_cursor_readout()

    def refresh_headers(self):
        for index, pane in enumerate(self.panes):
            active = index == self.page.selected
            marker = "#4fdcc4" if active else "#9aafc2"
            tags = [f'<b style="color:{marker}">窗格 {index + 1}</b>']
            units = set()
            setup = self.page.panes[index]
            signals = [self.capture.signals[key].describe() for key in pane.traces]
            for key, signal, (_, color) in zip(pane.traces, signals, pane.traces.values()):
                hidden = key in setup.hidden
                unit = signal["unit"]
                if not hidden:
                    units.add(unit)
                title = signal["label"]
                if sum(other["label"] == title for other in signals) > 1:
                    title += f" · {signal['group']}"
                suffix = f" [{unit}]" if unit else ""
                if hidden:
                    color = "#64778b"
                    title += "（隐）"
                note = self.sampling_notes.get(signal["id"], "")
                mag_badge = ""
                if self.magnetic_dock is not None and self.magnetic_dock.replay.signal_id == signal["id"]:
                    mag_badge = f' <b style="color:#4fdcc4">[3D磁场·{escape(self.magnetic_dock.replay.device_id)}]</b>'
                tags.append(f'<span style="color:{color}">{escape(title + suffix + note)}</span>{mag_badge}')
            bench = self.page.panes[index].bench_overlay
            if bench is not None:
                name = escape(f"实测 {bench.source.path.name} · {bench.column}")
                tags.append(f'<span style="color:{BENCH_COLOR}">{name}</span>')
            if setup.y_locked:
                tags.append('<b style="color:#ffd166">[Y Locked]</b>')
            if self.page.maximized_pane == index:
                tags.append('<b style="color:#ff9f1c">[Maximized · Z]</b>')
            pane.label.setText("　".join(tags))
            pane.plot.setLabel("left", next(iter(units)) if len(units) == 1 else "")
            pane.plot.getAxis("left").setTicks([[(0, "0"), (1, "1")]] if pane.binary else None)

    def chart_clicked(self, event):
        for index, pane in enumerate(self.panes):
            if not pane.plot.isVisible():
                continue
            pos = event.scenePos()
            on_header = pane.label.sceneBoundingRect().contains(pos)
            on_plot = pane.plot.sceneBoundingRect().contains(pos)
            if on_header or on_plot:
                self.select_pane(index)
                if event.button() == QtCore.Qt.MouseButton.RightButton:
                    self.pane_options.menu().popup(QtGui.QCursor.pos())
                elif event.double() and event.button() == QtCore.Qt.MouseButton.LeftButton:
                    if on_header:
                        self.edit_selected()
                    else:
                        self.toggle_maximize_pane()
                return

    def pane_menu(self):
        menu = Qt.QMenu(self)
        menu.addAction("Edit Signals… / 添加／移除曲线…", self.edit_selected)
        max_action = menu.addAction("Maximize / Restore Pane (Z) / 放大或还原此窗格", self.toggle_maximize_pane)
        menu.addSeparator()
        lock_y_action = menu.addAction("Lock Y Range / 锁定此窗格 Y 轴", lambda: self.toggle_y_lock())
        lock_y_action.setCheckable(True)
        menu.addAction("Set Y Range… / 手动设置 Y 轴范围…", self.prompt_y_range)
        reset_y_action = menu.addAction("Reset Y Range (Auto) / 恢复 Y 轴自适应", self.reset_y_range)
        menu.addSeparator()
        channel_menu = menu.addMenu("Visible Channels / 通道显示")
        solo_menu = menu.addMenu("Solo Channel / 仅显示")
        style_menu = menu.addMenu("Trace Style / 曲线样式")
        menu.addAction("Split by Unit (Sync) / 按单位拆分窗格", self.group_panes)
        menu.addAction("Add Math Channel… / 新建数学通道…", self.prompt_math_channel)
        menu.addAction("反事实因果实验 (Counterfactual Lab)…", self._emit_counterfactual_request)
        menu.addAction("从此处时间旅行分叉 (Time-Travel Fork)…", self._emit_time_travel_fork_request)
        up = menu.addAction("Move Pane Up / 窗格上移", partial(self.move_pane, -1))
        down = menu.addAction("Move Pane Down / 窗格下移", partial(self.move_pane, 1))
        menu.addSeparator()
        menu.addAction("Remove Pane / 移除此窗格", self.remove_pane)

        def available_moves():
            up.setEnabled(self.page.selected > 0)
            down.setEnabled(self.page.selected < len(self.panes) - 1)
            if self.page is not None and 0 <= self.page.selected < len(self.page.panes):
                setup = self.page.panes[self.page.selected]
                with QtCore.QSignalBlocker(lock_y_action):
                    lock_y_action.setChecked(bool(setup.y_locked))
                reset_y_action.setEnabled(bool(setup.y_locked))
                max_action.setText(
                    "Restore Multi-Pane (Z) / 还原多窗格布局"
                    if self.page.maximized_pane is not None
                    else "Maximize Pane (Z) / 全屏放大此窗格"
                )

        def refresh_channels():
            channel_menu.clear()
            solo_menu.clear()
            style_menu.clear()
            if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
                return
            setup = self.page.panes[self.page.selected]
            for key in setup.keys:
                if key not in self.capture.signals:
                    continue
                meta = self.capture.signals[key].describe()
                label = meta["label"]
                if meta.get("unit"):
                    label += f" [{meta['unit']}]"
                action = channel_menu.addAction(label, partial(self.set_trace_visible, key))
                action.setCheckable(True)
                action.setChecked(key not in setup.hidden)
                solo = solo_menu.addAction(label, partial(self.solo_trace, key))
                solo.setEnabled(len(setup.keys) > 1)
                style = style_menu.addMenu(label)
                style.addAction("选择颜色…", partial(self.pick_trace_color, key))
                widths = style.addMenu("线宽")
                for width in (1.0, 1.5, 2.0, 3.0):
                    widths.addAction(f"{width:g} px", partial(self.set_trace_width, key, width))
                style.addAction("恢复默认样式", partial(self.reset_trace_style, key))
            channel_menu.addSeparator()
            channel_menu.addAction("全部显示", self.show_all_traces)
            solo_menu.setEnabled(len(setup.keys) > 1)

        def refresh_menu():
            available_moves()
            refresh_channels()

        menu.aboutToShow.connect(refresh_menu)
        return menu

    def group_panes(self):
        """Split the active pane into synchronized panes grouped by unit."""
        if self.page is None or not self.panes:
            return
        if not 0 <= self.page.selected < len(self.page.panes):
            return
        self.save_page()
        index = self.page.selected
        setup = self.page.panes[index]
        if len(setup.keys) < 2:
            self.statusBar().showMessage("当前窗格只有一个信号，无需分组")
            return
        groups = {}
        for key in setup.keys:
            meta = self.capture.signals[key].describe()
            label = meta.get("unit") or meta.get("group") or "其他"
            groups.setdefault(label, []).append(key)
        if len(groups) <= 1:
            self.statusBar().showMessage("当前窗格的信号单位相同，无需分组")
            return
        grouped = [
            PaneSetup(list(keys), hidden=set(setup.hidden) & set(keys))
            for keys in groups.values()
        ]
        self.page.panes[index:index + 1] = grouped
        self.page.selected = index
        self.page.columns = 1
        self.rebuild_panes()
        self.statusBar().showMessage(f"已按单位拆分为 {len(grouped)} 个同步窗格")

    def set_trace_visible(self, key, visible):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        pane = self.panes[self.page.selected]
        if key not in pane.traces:
            return
        if visible:
            setup.hidden.discard(key)
        else:
            setup.hidden.add(key)
        pane.traces[key][0].setVisible(visible)
        self.refresh_measure_signal()
        self.refresh_headers()
        self.sync_y_cursors()
        self.refresh_hud()
        self.update_view()

    def solo_trace(self, key):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        pane = self.panes[self.page.selected]
        setup.hidden = {item for item in setup.keys if item != key}
        for item, (curve, _) in pane.traces.items():
            curve.setVisible(item not in setup.hidden)
        self.refresh_measure_signal()
        self.refresh_headers()
        self.sync_y_cursors()
        self.refresh_hud()
        self.update_view()

    def show_all_traces(self):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        setup.hidden.clear()
        if self.page.selected < len(self.panes):
            for curve, _ in self.panes[self.page.selected].traces.values():
                curve.setVisible(True)
        self.refresh_measure_signal()
        self.refresh_headers()
        self.sync_y_cursors()
        self.refresh_hud()
        self.update_view()

    def apply_trace_style(self, key):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        pane = self.panes[self.page.selected]
        if key not in pane.traces:
            return
        style = setup.styles.get(key, {})
        offset = setup.keys.index(key) if key in setup.keys else 0
        color = style.get("color") or PALETTE[(self.page.selected + offset) % len(PALETTE)]
        width = float(style.get("width", 1.0))
        curve, _ = pane.traces[key]
        curve.setPen(pg.mkPen(color, width=width))
        pane.traces[key] = (curve, color)
        dots = pane.points.get(key)
        if dots is not None:
            dots.setBrush(pg.mkBrush(color))
        self.refresh_headers()
        self.schedule_layout_save()

    def pick_trace_color(self, key):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        pane = self.panes[self.page.selected]
        if key not in pane.traces:
            return
        current = setup.styles.get(key, {}).get("color") or pane.traces[key][1]
        color = Qt.QColorDialog.getColor(QtGui.QColor(current), self, "选择曲线颜色")
        if not color.isValid():
            return
        setup.styles.setdefault(key, {})["color"] = color.name()
        self.apply_trace_style(key)

    def set_trace_width(self, key, width):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        setup.styles.setdefault(key, {})["width"] = float(width)
        self.apply_trace_style(key)

    def reset_trace_style(self, key):
        if self.page is None or not 0 <= self.page.selected < len(self.page.panes):
            return
        setup = self.page.panes[self.page.selected]
        setup.styles.pop(key, None)
        self.apply_trace_style(key)

    def change_columns(self):
        self.save_page()
        self.page.columns = 2 if self.grid.isChecked() else 1
        self.rebuild_panes()

    def move_pane(self, step):
        index = self.page.selected
        new_index = index + step
        if 0 <= new_index < len(self.panes):
            self.save_page()
            setups = self.page.panes
            setups.insert(new_index, setups.pop(index))
            self.page.selected = new_index
            self.rebuild_panes()

    def remove_pane(self):
        index = self.page.selected
        if 0 <= index < len(self.panes):
            self.save_page()
            self.page.panes.pop(index)
            self.rebuild_panes()

    def mouse_mode(self):
        for pane in self.panes:
            pane.plot.getViewBox().setMouseMode(pg.ViewBox.RectMode if self.rect.isChecked()
                                               else pg.ViewBox.PanMode)

    def y_mode(self):
        if self.page is None:
            return
        for setup, pane in zip(self.page.panes, self.panes):
            allow_manual_y = setup.y_locked or not self.auto_y.isChecked()
            pane.plot.getViewBox().setMouseEnabled(x=True, y=allow_manual_y)
        self.schedule_view()

    def full_range(self):
        if self.capture is None:
            return 0, 1
        lower = self.capture.lower * 1000
        return lower, max(lower + 1e-6, self.capture.upper * 1000)

    def time_range(self):
        return self.page.bounds if self.page and self.page.bounds else self.full_range()

    def sync_range(self, source, bounds):
        if self.updating_range:
            return
        previous = self.page.bounds
        self.updating_range = True
        try:
            self.page.bounds = tuple(bounds)
            for pane in self.panes:
                if pane.plot.getViewBox() is not source:
                    pane.plot.setXRange(*bounds, padding=0)
        finally:
            self.updating_range = False
        if (not self.ignore_history and previous is not None
                and (abs(previous[0] - bounds[0]) > 1e-12
                     or abs(previous[1] - bounds[1]) > 1e-12)):
            self.view_history.append(tuple(previous))
            if len(self.view_history) > 50:
                self.view_history.pop(0)
            self.view_forward.clear()
        self.schedule_view()

    def undo_view(self):
        if not self.view_history:
            return
        target = self.view_history.pop()
        current = self.page.bounds
        self.ignore_history = True
        try:
            self.set_range(*target)
        finally:
            self.ignore_history = False
        if current is not None:
            self.view_forward.append(tuple(current))
        self.refresh_zoom()

    def redo_view(self):
        if not self.view_forward:
            return
        target = self.view_forward.pop()
        current = self.page.bounds
        self.ignore_history = True
        try:
            self.set_range(*target)
        finally:
            self.ignore_history = False
        if current is not None:
            self.view_history.append(tuple(current))
        self.refresh_zoom()

    def set_range(self, lower, upper):
        if self.panes:
            first = self.panes[0].plot
            first.setXRange(lower, upper, padding=0)
            self.sync_range(first.getViewBox(), first.viewRange()[0])

    def fit(self):
        self.set_range(*self.full_range())

    def zoom_by(self, scale):
        start, stop = self.time_range()
        center = (start + stop) / 2
        span = (stop - start) * scale / 2
        self.set_range(center - span, center + span)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Resize:
            self.schedule_view()
        overview = getattr(self, "overview", None)
        if overview is not None and watched in (overview, overview.viewport()):
            if (event.type() == QtCore.QEvent.Type.MouseButtonDblClick
                    and event.button() == QtCore.Qt.MouseButton.LeftButton):
                self.fit()
                return True
            if event.type() == QtCore.QEvent.Type.Wheel:
                delta = event.angleDelta().y()
                if delta:
                    self.zoom_by(0.8 if delta > 0 else 1.25)
                    return True
        return super().eventFilter(watched, event)

    def schedule_view(self):
        self.refine_timer.stop()
        self.zoom.start()

    def refresh_zoom(self):
        self.zoom.stop()
        self.update_view()

    def active_signals(self):
        keys = []
        for index, pane in enumerate(self.panes):
            hidden = self.page.panes[index].hidden if self.page and index < len(self.page.panes) else set()
            keys.extend(key for key in pane.traces if key not in hidden)
        return list(dict.fromkeys(keys))

    def _update_diagnosis_markers(self, pane):
        windows = self.workspace.diagnosis_windows if self.workspace else ()
        while len(pane.diagnosis_regions) < len(windows):
            region = pg.LinearRegionItem(
                values=(0.0, 0.0), movable=False,
                brush=pg.mkBrush(244, 198, 108, 28),
                pen=pg.mkPen("#b8924a"),
            )
            region.setZValue(-10)
            region.setVisible(False)
            pane.plot.addItem(region, ignoreBounds=True)
            pane.diagnosis_regions.append(region)
        for index, region in enumerate(pane.diagnosis_regions):
            if index < len(windows):
                lower, upper = windows[index][0], windows[index][1]
                region.setRegion((lower * 1000.0, upper * 1000.0))
                region.setVisible(True)
            else:
                region.setVisible(False)

    def markers_changed(self):
        self.update_view()
        self.statusBar().showMessage("事件标记：开" if self.markers.isChecked() else "事件标记：关")

    def _edge_times_ms(self, signal, lower, upper):
        start, stop = signal.bounds(lower / 1000, upper / 1000)
        if stop - start < 2:
            return []
        first = max(0, start - 1)
        last = min(len(signal.value), stop + 1)
        values = signal.value[first:last]
        changes = np.flatnonzero(values[1:] != values[:-1]) + 1 + first
        times = signal.time[changes] * 1000.0
        return times[(times >= lower) & (times <= upper)].tolist()

    def event_items(self, lower, upper, include_extra=False):
        items = []
        for key in self.active_signals():
            signal = self.capture.signals[key]
            if signal.kind != "step":
                continue
            meta = signal.describe()
            label = meta["label"] or key
            for time_ms in self._edge_times_ms(signal, lower, upper):
                items.append((float(time_ms), f"{label} 边沿"))
        for key, signal in self.capture.signals.items():
            meta = signal.describe()
            name = key.rsplit(".", 1)[-1].lower()
            if name not in ("mode_mask", "mode") and "mode" not in meta.get("label", "").lower():
                continue
            label = meta["label"] or key
            for time_ms in self._edge_times_ms(signal, lower, upper):
                items.append((float(time_ms), f"{label} 模式切换"))
        if include_extra:
            for key, signal in self.capture.signals.items():
                meta = signal.describe()
                name = key.rsplit(".", 1)[-1].lower()
                label = meta["label"] or key
                if "reject" not in name and "reject" not in label.lower():
                    continue
                for time_ms in self._edge_times_ms(signal, lower, upper):
                    items.append((float(time_ms), f"{label} 变化"))
            if self.workspace is not None:
                for lower_s, upper_s, reason in self.workspace.diagnosis_windows:
                    label = f"诊断窗 {reason}".strip() if reason else "诊断窗"
                    for marker, point in ((lower_s * 1000.0, "起点"), (upper_s * 1000.0, "终点")):
                        if lower <= marker <= upper:
                            items.append((float(marker), f"{label} {point}"))
        by_time = {}
        for time_ms, label in items:
            by_time.setdefault(round(time_ms, 9), set()).add(label)
        return [(time_ms, " / ".join(sorted(labels))) for time_ms, labels in sorted(by_time.items())]

    def collect_events(self, lower, upper):
        items = self.event_items(lower, upper)
        if not items:
            return np.empty(0)
        return np.asarray([item[0] for item in items], dtype=float)

    def show_events(self):
        if self.capture is None or self.active_bode_path is not None or not self.panes:
            self.statusBar().showMessage("请先打开时域波形")
            return None
        lower, upper = self.time_range()
        items = self.event_items(lower, upper, include_extra=True)
        if not items:
            self.statusBar().showMessage("当前时间窗没有可列出的事件")
            return None
        dialog = Qt.QDialog(self)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("事件列表")
        dialog.resize(680, 500)
        layout = Qt.QVBoxLayout(dialog)
        shown = min(len(items), 500)
        note = f"当前视窗 {lower:.9g} – {upper:.9g} ms · {len(items)} 个事件"
        if len(items) > shown:
            note += f"（仅列前 {shown} 个）"
        layout.addWidget(Qt.QLabel(note))
        table = Qt.QTableWidget(shown, 4)
        table.setHorizontalHeaderLabels(["#", "时间 (ms)", "Δ上一事件", "来源"])
        table.setEditTriggers(Qt.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(Qt.QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(Qt.QAbstractItemView.SelectionMode.SingleSelection)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, Qt.QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, Qt.QHeaderView.ResizeMode.Stretch)
        for row in range(shown):
            time_ms, source = items[row]
            delta = "" if row == 0 else duration_label(time_ms - items[row - 1][0])
            values = (str(row + 1), f"{time_ms:.9g}", delta, source)
            for column, text in enumerate(values):
                table.setItem(row, column, Qt.QTableWidgetItem(text))
        layout.addWidget(table, 1)
        buttons = Qt.QHBoxLayout()
        jump_button = Qt.QPushButton("跳到所选事件")
        close_button = Qt.QPushButton("关闭")
        buttons.addStretch()
        buttons.addWidget(jump_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def jump_to_event(row):
            if row is None or not 0 <= row < len(items):
                return
            event_time = items[row][0]
            span = upper - lower
            full_lower, full_upper = self.full_range()
            target_lower = max(full_lower, event_time - span / 2)
            target_upper = min(full_upper, target_lower + span)
            if target_upper - target_lower < span:
                target_lower = max(full_lower, target_upper - span)
            self.set_range(target_lower, target_upper)
            self.refresh_zoom()
            if self.ab.isChecked() and self.times is not None:
                self.times[0] = float(event_time)
                self.sync_cursors()
                self.refresh_measurements()
            self.statusBar().showMessage(
                f"已跳到事件 {row + 1}：{event_time:.9g} ms · {items[row][1]}")
            dialog.close()

        def jump_selected():
            jump_to_event(table.currentRow())

        table.cellDoubleClicked.connect(lambda row, _column: jump_to_event(row))
        jump_button.clicked.connect(jump_selected)
        close_button.clicked.connect(dialog.close)
        if table.rowCount():
            table.selectRow(0)
        dialog.show()
        return dialog

    def _update_event_markers(self, pane):
        times = self.event_times if self.markers.isChecked() else np.empty(0)
        if times.size > 128:
            times = np.empty(0)
        while len(pane.event_lines) < len(times):
            line = pg.InfiniteLine(
                angle=90, movable=False,
                pen=pg.mkPen("#e8b04a", width=1, style=QtCore.Qt.PenStyle.DashLine))
            line.setZValue(-5)
            line.setVisible(False)
            pane.plot.addItem(line, ignoreBounds=True)
            pane.event_lines.append(line)
        for index, line in enumerate(pane.event_lines):
            if index < len(times):
                line.setValue(float(times[index]))
                line.setVisible(True)
            else:
                line.setVisible(False)

    def update_view(self):
        if not self.panes:
            self.stats.clear()
            self.overview.hide()
            self.overview_caption.hide()
            self.refresh_measurements()
            return
        started_at = perf_counter()
        lower, upper = self.time_range()
        sinc_enabled = self.sinc.isChecked()
        if self.envelope.isChecked():
            budget = max(256, min(16384, 2 * self.canvas.viewport().width() // self.page.columns))
        else:
            budget = 1_000_000
        try:
            results = {
                key: self.capture.signals[key].view(
                    lower / 1000, upper / 1000, budget,
                    context=(SINC_HALF_WIDTH if sinc_enabled
                             and self.capture.signals[key].kind == "analog" else 0))
                for key in self.active_signals()
            }
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return
        self.stats = {key: record[2:] for key, record in results.items()}
        self.density_note = ""
        selected_key = self.measure_signal.currentData()
        tracked_key = selected_key if selected_key in results else next(iter(results), None)
        if tracked_key is not None:
            tracked = results[tracked_key]
            tracked_label = self.capture.signals[tracked_key].describe()["label"]
            displayed = int(np.count_nonzero((tracked[0] >= lower) & (tracked[0] <= upper)))
            if displayed == 0:
                displayed = len(tracked[0])
            self.density_note = f"{tracked_label}: {tracked[2]:,} 点/通道 → 显示 {displayed:,} 点"
            if displayed < tracked[2]:
                self.density_note += "（min/max 包络）"
            caption = f"总览 · {tracked_label} · {tracked[2]:,} 点 → {displayed:,} 点"
            if displayed < tracked[2]:
                caption += "（min/max 包络）"
            self.overview_caption.setText(caption)
        snap_times = []
        for key, (time_s, value_s, _samples, _y0, _y1) in results.items():
            signal = self.capture.signals[key]
            in_view = (time_s * 1000 >= lower) & (time_s * 1000 <= upper)
            if not bool(in_view.any()):
                continue
            time_s, value_s = time_s[in_view], value_s[in_view]
            if signal.kind == "step" and len(value_s) > 1:
                changes = np.flatnonzero(value_s[1:] != value_s[:-1]) + 1
                snap_times.extend((time_s[changes] * 1000).tolist())
            elif key == selected_key and len(value_s) > 2:
                middle = value_s[1:-1]
                local = ((middle > value_s[:-2]) & (middle > value_s[2:])) | (
                    (middle < value_s[:-2]) & (middle < value_s[2:]))
                snap_times.extend((time_s[1:-1][local] * 1000).tolist())
        self.snap_candidates = np.unique(np.asarray(snap_times)) if snap_times else np.empty(0)
        if self.markers.isChecked():
            self.event_times = self.collect_events(lower, upper)
            if self.event_times.size:
                suffix = "（过多，放大查看）" if self.event_times.size > 128 else ""
                self.density_note += f" · 事件 {self.event_times.size} 个{suffix}"
        else:
            self.event_times = np.empty(0)
        notes = {}
        sinc_traces = 0
        edge_traces = 0
        sinc_rendered = {}
        for pane, setup in zip(self.panes, self.page.panes):
            extrema = []
            diff_active = setup.bench_overlay is not None and setup.bench_diff
            current_diff_key = None
            if diff_active:
                if (selected_key in results and selected_key in pane.traces
                        and selected_key not in setup.hidden):
                    current_diff_key = selected_key
                else:
                    current_diff_key = next(
                        (key for key in pane.traces
                         if key not in setup.hidden and key in results), None)
                diff_active = current_diff_key is not None
            for key, (curve, color) in pane.traces.items():
                if key in setup.hidden or diff_active:
                    curve.setVisible(False)
                    dots = pane.points.get(key)
                    if dots is not None:
                        dots.setVisible(False)
                    continue
                curve.setVisible(True)
                time, value, samples, y0, y1 = results[key]
                x, y = time * 1000, value
                raw_x, raw_y = x, y
                mode = self.capture.signals[key].kind
                sparse = False
                connect = "finite"
                used_sinc = False
                edge_fallback = False
                show_dots = False
                if mode == "step" and x.size:
                    x, y = step_vertices(x, y)
                elif mode == "analog":
                    gaps = np.diff(x)
                    limit = (upper - lower) / 32
                    visible_gaps = np.minimum(x[1:], upper) - np.maximum(x[:-1], lower)
                    largest = max(0.0, float(visible_gaps.max())) if gaps.size else 0
                    sparse = samples < 2 or largest > limit
                    decimated = len(time) < samples
                    if sinc_enabled and not decimated and samples >= 2 and x.size >= 2:
                        try:
                            plot_width = float(pane.plot.getViewBox().width())
                        except Exception:
                            plot_width = 0.0
                        if not np.isfinite(plot_width) or plot_width < 160.0:
                            plot_width = max(320.0, self.canvas.viewport().width()
                                             / max(1, self.page.columns))
                        finite_gaps = gaps[np.isfinite(gaps) & (gaps > 0)]
                        spacing = (float(np.median(finite_gaps)) if finite_gaps.size else 0.0)
                        # Avoid walking a dense 1M-sample full-precision trace:
                        # sub-pixel spacing cannot show a difference from sinc.
                        if spacing > 0.0 and (spacing / max(upper - lower, 1e-30)
                                              * plot_width >= MIN_SINC_PIXELS):
                            rendered = build_display_trace(
                                x, y, lower, upper, plot_width, samples=samples)
                            if rendered.used_sinc or rendered.edge_fallback:
                                x, y, connect = rendered.x, rendered.y, rendered.connect
                                used_sinc = rendered.used_sinc
                                edge_fallback = rendered.edge_fallback
                                if used_sinc:
                                    sinc_rendered[key] = int(np.count_nonzero(
                                        (x >= lower) & (x <= upper)))
                    if not used_sinc and not edge_fallback:
                        # Keep measured vertices visible while breaking genuinely
                        # sparse stretches; the curve itself is the raw polyline.
                        connect = np.r_[
                            (gaps <= (upper - lower) / 8)
                            & np.isfinite(y[:-1]) & np.isfinite(y[1:]), False
                        ]
                    show_dots = sparse or (used_sinc and samples <= 2000) or (
                        edge_fallback and samples <= 512)
                    notes_parts = []
                    if sparse:
                        notes_parts.append(
                            f"{samples} 点" + (f"，间隔至 {duration_label(largest)}" if largest else ""))
                    if used_sinc:
                        notes_parts.append("sin(x)/x")
                        sinc_traces += 1
                    if edge_fallback:
                        notes_parts.append("边沿→线性")
                        edge_traces += 1
                    if notes_parts:
                        notes[key] = " · " + "，".join(notes_parts)
                else:
                    show_dots = False
                curve.setData(x=x, y=y, connect=connect)
                dots = pane.points.get(key)
                if show_dots and dots is None:
                    dots = pg.ScatterPlotItem(size=4.5, pen=None, brush=pg.mkBrush(color))
                    dots.setZValue(10)
                    pane.plot.addItem(dots)
                    pane.points[key] = dots
                if dots is not None:
                    if show_dots:
                        visible = (raw_x >= lower) & (raw_x <= upper) & np.isfinite(raw_y)
                        dots.setData(x=raw_x[visible], y=raw_y[visible])
                    dots.setVisible(show_dots)
                shown = (x >= lower) & (x <= upper) & np.isfinite(y)
                if used_sinc and bool(shown.any()):
                    extrema.extend((float(y[shown].min()), float(y[shown].max())))
                elif y0 is not None:
                    extrema.extend((y0, y1))
                elif len(y) and np.isfinite(y).any():
                    extrema.extend((np.nanmin(y), np.nanmax(y)))
            bench = setup.bench_overlay
            if bench is not None:
                if pane.bench_curve is None:
                    pen = pg.mkPen(BENCH_COLOR, width=1.5, style=QtCore.Qt.PenStyle.DashLine)
                    pane.bench_curve = pg.PlotCurveItem(pen=pen, connect="finite")
                    pane.plot.addItem(pane.bench_curve)
                if diff_active:
                    pane.bench_curve.setVisible(False)
                else:
                    bt, by, _, minimum, maximum = bench.view(lower / 1000, upper / 1000, budget)
                    pane.bench_curve.setData(x=bt * 1000, y=by)
                    pane.bench_curve.setVisible(True)
                    if minimum is not None:
                        extrema.extend((minimum, maximum))
            elif pane.bench_curve is not None:
                pane.plot.removeItem(pane.bench_curve)
                pane.bench_curve = None
            if diff_active:
                time, value, _samples, _y0, _y1 = results[current_diff_key]
                bench = setup.bench_overlay
                if bench.kind == "step":
                    indices = np.clip(
                        np.searchsorted(bench.time, time, side="right") - 1,
                        0, len(bench.value) - 1)
                    reference = bench.value[indices]
                else:
                    reference = np.interp(
                        time, bench.time, bench.value, left=np.nan, right=np.nan)
                difference = value - reference
                if pane.diff_curve is None:
                    pane.diff_curve = pg.PlotCurveItem(
                        pen=pg.mkPen("#ff9f43", width=1.2), connect="finite")
                    pane.plot.addItem(pane.diff_curve)
                pane.diff_curve.setData(x=time * 1000.0, y=difference, connect="finite")
                pane.diff_curve.setVisible(True)
                finite = difference[np.isfinite(difference)]
                if finite.size:
                    extrema.extend((float(finite.min()), float(finite.max())))
            elif pane.diff_curve is not None:
                pane.diff_curve.setVisible(False)
            if setup.y_locked and setup.y_range is not None:
                pane.plot.setYRange(*setup.y_range, padding=0)
            elif pane.binary and self.auto_y.isChecked() and bench is None:
                pane.plot.setYRange(-0.08, 1.08, padding=0)
            elif extrema and self.auto_y.isChecked():
                y0, y1 = min(extrema), max(extrema)
                pad = 0.08 * (y1 - y0) if y0 != y1 else 0.04 * max(1, abs(y0))
                pane.plot.setYRange(y0 - pad, y1 + pad, padding=0)
            self._update_diagnosis_markers(pane)
            self._update_event_markers(pane)
            if pane.annotation is not None:
                if pane.annotation_text:
                    (x0, x1), (y0, y1) = pane.plot.getViewBox().viewRange()
                    pane.annotation.setPos(x0 + 0.008 * (x1 - x0), y1 - 0.02 * (y1 - y0))
                    pane.annotation.setVisible(True)
                else:
                    pane.annotation.setVisible(False)
        if tracked_key is not None and tracked_key in sinc_rendered:
            self.density_note = self.density_note.replace(
                f"→ 显示 {displayed:,} 点",
                f"→ 显示 {sinc_rendered[tracked_key]:,} 点（sin(x)/x）")
        if sinc_traces:
            self.density_note += f" · sin(x)/x {sinc_traces} 通道"
        if edge_traces:
            self.density_note += f" · 边沿线性 {edge_traces} 通道"
        self._update_overview(tracked_key, lower, upper)
        self.refine_timer.stop()
        if (notes and self.auto_detail is not None and self.auto_detail.isChecked()
                and self.auto_detail.isVisible() and not self.detail_running
                and upper - lower >= 1e-8 and lower < self.capture.upper * 1000
                and upper > self.capture.lower * 1000):
            self.refine_timer.start()
        if notes != self.sampling_notes:
            self.sampling_notes = notes
            self.refresh_headers()
        self.last_render_ms = (perf_counter() - started_at) * 1000.0
        if self.density_note:
            self.density_note += f" · 渲染 {self.last_render_ms:.0f} ms"
        self.refresh_measurements()
        self.refresh_hud()
        self.schedule_layout_save()

    def _update_overview(self, key, lower, upper):
        if (self.capture is None or not self.panes or self.active_bode_path is not None
                or key is None or key not in self.capture.signals):
            self.overview.hide()
            self.overview_caption.hide()
            self.zoom_progress.hide()
            return
        full_lo = self.capture.lower * 1000.0
        full_hi = self.capture.upper * 1000.0
        if key != self.overview_key:
            try:
                time_s, value_s, _samples, _y0, _y1 = self.capture.signals[key].view(
                    self.capture.lower, self.capture.upper, 2048)
            except ValueError:
                self.overview.hide()
                self.overview_caption.hide()
                self.zoom_progress.hide()
                return
            self.overview_curve.setData(x=time_s * 1000.0, y=value_s)
            self.overview.setXRange(full_lo, full_hi, padding=0)
            self.overview_key = key
        self.updating_overview = True
        try:
            self.overview_region.setRegion((lower, upper))
            self.zoom_progress.set_bounds(full_lo, full_hi, lower, upper)
        finally:
            self.updating_overview = False
        self.overview.show()
        self.overview_caption.show()
        self.zoom_progress.show()
        self.overview_container.setVisible(self._zoom_bar_enabled and not self._zen_mode)

    def zoom_progress_changed(self, lower, upper):
        if self.updating_overview or self.capture is None or not self.panes:
            return
        if upper <= lower:
            return
        self.set_range(lower, upper)

    def _position_hud(self):
        hud = getattr(self, "hud_overlay", None)
        if hud is None or not hud.isVisible():
            return
        hud.adjustSize()
        vp = self.scroll.viewport()
        x = max(8, vp.width() - hud.width() - 12)
        hud.move(x, 8)
        hud.raise_()

    def refresh_hud(self):
        hud = getattr(self, "hud_overlay", None)
        if hud is None:
            return
        if (not self._hud_enabled or self.capture is None or not self.panes
                or self.active_bode_path is not None or self.page is None):
            hud.hide()
            return
        lower, upper = self.time_range()
        span = max(0.0, upper - lower)
        freq = (1000.0 / span) if span > 0 else None
        lines = [f"Win ΔT {duration_label(span)}  ({engineering_value(freq, 'Hz')})"]
        key = self.measure_signal.currentData()
        if key and key in self.capture.signals:
            sig = self.capture.signals[key]
            meta = sig.describe()
            unit = meta.get("unit", "")
            try:
                t_arr = sig.time
                v_arr = sig.value
            except (OSError, ValueError):
                t_arr = v_arr = None
            if t_arr is not None and v_arr is not None:
                i0 = int(t_arr.searchsorted(lower / 1000.0))
                i1 = int(t_arr.searchsorted(upper / 1000.0, side="right"))
                seg = v_arr[i0:i1]
                fin = seg[np.isfinite(seg)]
                if fin.size:
                    vmin = float(fin.min())
                    vmax = float(fin.max())
                    vpp = vmax - vmin
                    vmean = float(fin.mean())
                    vrms = float(np.sqrt(np.mean(np.square(fin))))
                    u = f" {unit}" if unit else ""
                    lines.append(f"{meta['label']}: Min {vmin:.4g}{u} | Max {vmax:.4g}{u} | Vpp {vpp:.4g}{u}")
                    lines.append(f"Mean {vmean:.4g}{u} | RMS {vrms:.4g}{u}")
        if self.ab.isChecked() and self.times is not None:
            a, b = self.times
            dt = b - a
            f_ab = (1000.0 / abs(dt)) if dt else None
            lines.append(f"A/B Δt {duration_label(dt)} | 1/Δt {engineering_value(f_ab, 'Hz')}")
        if self.page.show_y_cursors and self.page.selected in self.page.y_cursor_values:
            y1, y2 = self.page.y_cursor_values[self.page.selected]
            lines.append(f"Y1 {y1:.4g} | Y2 {y2:.4g} | ΔY {y2 - y1:.4g}")
        hud.setText("\n".join(lines))
        hud.show()
        self._position_hud()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_hud()

    def overview_region_changed(self):
        if self.updating_overview or self.capture is None or not self.panes:
            return
        lower, upper = self.overview_region.getRegion()
        full_lower, full_upper = self.full_range()
        lower = max(full_lower, min(lower, full_upper))
        upper = max(full_lower, min(upper, full_upper))
        if upper <= lower:
            return
        self.set_range(lower, upper)

    def toggle_cursors(self):
        if self.ab.isChecked():
            start, stop = self.time_range()
            if self.times is None or not all(start <= time <= stop for time in self.times):
                self.times = [start + ratio * (stop - start) for ratio in (0.34, 0.66)]
                self.active_cursor = 0
        self.sync_cursors()
        self.refresh_measurements()

    def _nearest_snap(self, value):
        if not self.snap_candidates.size:
            return value
        start, stop = self.time_range()
        nearest = float(self.snap_candidates[np.argmin(np.abs(self.snap_candidates - value))])
        tolerance = max((stop - start) * 0.02, 1e-9)
        return nearest if abs(nearest - value) <= tolerance else value

    def snap_changed(self):
        if self.snap.isChecked() and self.times is not None:
            self.times = [self._nearest_snap(value) for value in self.times]
            self.sync_cursors()
            self.refresh_measurements()
        self.statusBar().showMessage("光标吸附：开 (S)" if self.snap.isChecked() else "光标吸附：关")

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Question:
            self.show_shortcuts_dialog()
            event.accept()
            return
        if event.key() == QtCore.Qt.Key.Key_Escape:
            if self._zen_mode:
                self.toggle_zen_mode(False)
                event.accept()
                return
            if self.page is not None and self.page.maximized_pane is not None:
                self.toggle_maximize_pane()
                event.accept()
                return
        if (event.key() == QtCore.Qt.Key.Key_Space and self.panes
                and self.active_bode_path is None):
            self.toggle_playback()
            event.accept()
            return
        if (self.ab.isChecked() and self.times is not None and not self.busy
                and self.active_bode_path is None
                and event.key() in (QtCore.Qt.Key.Key_BracketLeft,
                                    QtCore.Qt.Key.Key_BracketRight)):
            lower, upper = self.time_range()
            events = self.event_times if self.event_times.size else self.collect_events(lower, upper)
            index = min(max(self.active_cursor, 0), len(self.times) - 1)
            current = float(self.times[index])
            if events.size:
                if event.key() == QtCore.Qt.Key.Key_BracketLeft:
                    before = events[events < current - 1e-12]
                    moved = float(before[-1]) if before.size else current
                else:
                    after = events[events > current + 1e-12]
                    moved = float(after[0]) if after.size else current
                if moved != current:
                    self.times[index] = moved
                    self.sync_cursors()
                    self.refresh_measurements()
            event.accept()
            return
        if (self.ab.isChecked() and self.times is not None and not self.busy
                and self.active_bode_path is None
                and event.key() in (QtCore.Qt.Key.Key_Left, QtCore.Qt.Key.Key_Right)):
            index = min(max(self.active_cursor, 0), len(self.times) - 1)
            current = float(self.times[index])
            moved = None
            if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier:
                start, stop = self.time_range()
                step = (stop - start) * 0.002
                moved = current + (step if event.key() == QtCore.Qt.Key.Key_Right else -step)
                moved = min(stop, max(start, moved))
            elif self.snap_candidates.size:
                if event.key() == QtCore.Qt.Key.Key_Left:
                    before = self.snap_candidates[self.snap_candidates < current - 1e-12]
                    if before.size:
                        moved = float(before[-1])
                else:
                    after = self.snap_candidates[self.snap_candidates > current + 1e-12]
                    if after.size:
                        moved = float(after[0])
            if moved is None:
                start, stop = self.time_range()
                step = (stop - start) * 0.01
                moved = current + (step if event.key() == QtCore.Qt.Key.Key_Right else -step)
                moved = min(stop, max(start, moved))
            if moved != current:
                self.times[index] = moved
                self.sync_cursors()
                self.refresh_measurements()
                event.accept()
                return
        if event.key() == QtCore.Qt.Key.Key_Home:
            self.fit()
            event.accept()
            return
        super().keyPressEvent(event)

    def toggle_playback(self):
        if self.playing:
            self.playback.stop()
            self.playing = False
            self.statusBar().showMessage("回放暂停")
            return
        if not self.panes or self.capture is None:
            return
        self.playback.start()
        self.playing = True
        self.statusBar().showMessage("回放中：空格暂停")

    def _playback_step(self):
        if not self.panes or self.capture is None:
            self.playback.stop()
            self.playing = False
            return
        lower, upper = self.time_range()
        span = upper - lower
        if span <= 0:
            return
        full_lower, full_upper = self.full_range()
        step = span * 0.02
        if upper + step > full_upper:
            new_lower, new_upper = full_lower, min(full_upper, full_lower + span)
        else:
            new_lower, new_upper = lower + step, upper + step
        self.ignore_history = True
        try:
            self.set_range(new_lower, new_upper)
        finally:
            self.ignore_history = False

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if any(Path(url.toLocalFile()).name.lower().endswith(FILE_SUFFIXES) for url in urls):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        paths = [
            url.toLocalFile() for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).name.lower().endswith(FILE_SUFFIXES)
        ]
        if paths:
            for path in paths:
                self.open_document(path)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def sync_cursors(self):
        visible = self.ab.isChecked() and self.times is not None
        for pane in self.panes:
            for slot, line in enumerate(pane.cursors):
                line.setVisible(visible)
                if visible:
                    with QtCore.QSignalBlocker(line):
                        line.setValue(self.times[slot])
        if visible and self.magnetic_dock is not None and self.magnetic_dock.isVisible():
            self.magnetic_dock.schedule_time_s(self.times[0] / 1000)

    def cursor_moved(self, slot, line):
        if self.times is None:
            return
        self.active_cursor = slot
        value = float(line.value())
        if self.snap.isChecked():
            value = self._nearest_snap(value)
        self.times[slot] = value
        if value != float(line.value()):
            with QtCore.QSignalBlocker(line):
                line.setValue(value)
        self.sync_cursors()
        self.refresh_measurements()

    def refresh_cursor_readout(self):
        show_ab = self.ab.isChecked() and self.times is not None and bool(self.panes) and self.active_bode_path is None
        show_y = (
            self.page is not None and self.page.show_y_cursors
            and self.page.selected in self.page.y_cursor_values
            and bool(self.panes) and self.active_bode_path is None
        )
        visible = show_ab or show_y
        self.cursor_readout.setVisible(visible)
        if not visible:
            return
        parts = []
        if show_ab:
            a, b = self.times
            delta = b - a
            freq = 1000 / abs(delta) if delta else None
            ab_text = (f"tA {a:.9g} ms   ·   tB {b:.9g} ms   ·   Δt {duration_label(delta)}"
                       f"   ·   1/Δt {engineering_value(freq, 'Hz')}")
            key = self.measure_signal.currentData()
            if key is not None:
                signal = self.capture.signals[key]
                style = (
                    self.page.panes[self.page.selected].styles.get(key, {})
                    if self.page is not None and 0 <= self.page.selected < len(self.page.panes)
                    else {}
                )
                try:
                    va = cursor_value(signal, a / 1000, np.inf)
                    vb = cursor_value(signal, b / 1000, np.inf)
                    dy = vb - va
                except ValueError:
                    va = vb = dy = None
                meta = signal.describe()
                if any(k in style for k in ("radix", "enum_map", "q_scale")):
                    fa = format_digital_value(va, radix=style.get("radix"), enum_map=style.get("enum_map"),
                                              q_scale=style.get("q_scale"), bits=style.get("bits"), unit=meta["unit"])
                    fb = format_digital_value(vb, radix=style.get("radix"), enum_map=style.get("enum_map"),
                                              q_scale=style.get("q_scale"), bits=style.get("bits"), unit=meta["unit"])
                    ab_text += f"   ·   {meta['label']}: A={fa} → B={fb}"
                else:
                    ab_text += f"   ·   ΔY {meta['label']} {display_value(dy)} {meta['unit']}".rstrip()
            parts.append(ab_text)
        if show_y:
            y1, y2 = self.page.y_cursor_values[self.page.selected]
            parts.append(f"Y1 {y1:.6g}   ·   Y2 {y2:.6g}   ·   ΔY(H) {y2 - y1:.6g}")
        self.cursor_readout.setText("   |   ".join(parts))

    def refresh_measurements(self):
        self.refresh_cursor_readout()
        if not self.measure.isChecked():
            return
        lower, upper = self.time_range()
        text = f"视窗 {lower:.9g} – {upper:.9g} ms   ·   {duration_label(upper - lower)}"
        if self.density_note:
            text += f"   ·   {self.density_note}"
        times = self.times if self.ab.isChecked() else None
        self.readout.setText(text)
        keys = self.active_signals()
        self.table.setRowCount(len(keys))
        for row, key in enumerate(keys):
            signal = self.capture.signals[key]
            meta = signal.describe()
            count, minimum, maximum = self.stats.get(key, (0, None, None))
            values = [cursor_value(signal, t / 1000, (upper - lower) / 32_000) for t in times] if times else [None, None]
            label = f"{meta['label']} [{meta['unit']}]" if meta["unit"] else meta["label"]
            fields = [label, f"{count:,}", display_value(minimum), display_value(maximum),
                      *(display_value(value) for value in values)]
            for col, value in enumerate(fields):
                item = self.table.item(row, col)
                if item is None:
                    item = Qt.QTableWidgetItem()
                    self.table.setItem(row, col, item)
                item.setText(value)
                item.setToolTip(meta["id"])

    def save_png(self):
        if self.active_bode_path is None and not self.panes:
            return
        default_name = "bode.png" if self.active_bode_path is not None else "scope.png"
        filename, _ = Qt.QFileDialog.getSaveFileName(self, "保存波形图", default_name, "PNG (*.png)")
        if filename:
            self.export_png(filename)

    def export_png(self, filename):
        if self.active_bode_path is not None:
            self.bode_panel.export_png(filename)
            self.statusBar().showMessage(f"已保存 {filename}")
            return
        exporter = ImageExporter(self.canvas.ci)
        exporter.parameters()["width"] = max(1400, int(self.canvas.ci.width()))
        exporter.export(str(filename))
        self.statusBar().showMessage(f"已保存 {filename}")

    def save_svg(self):
        if self.active_bode_path is not None:
            self.statusBar().showMessage("Bode 视图暂不支持 SVG 导出")
            return
        if not self.panes:
            return
        filename, _ = Qt.QFileDialog.getSaveFileName(self, "保存波形图（矢量）", "scope.svg", "SVG (*.svg)")
        if filename:
            self.export_svg(filename)

    def export_svg(self, filename):
        if self.active_bode_path is not None:
            self.statusBar().showMessage("Bode 视图暂不支持 SVG 导出")
            return
        try:
            exporter = SVGExporter(self.canvas.ci)
            exporter.export(str(filename))
            self.statusBar().showMessage(f"已保存 {filename}")
        except Exception:
            # pyqtgraph's SVG path simplifier can reject some curve paths; keep
            # the export usable by embedding the rendered pixmap in an SVG.
            with tempfile.TemporaryDirectory() as folder:
                image_path = Path(folder) / "scope.png"
                exporter = ImageExporter(self.canvas.ci)
                exporter.parameters()["width"] = max(1400, int(self.canvas.ci.width()))
                exporter.export(str(image_path))
                image = QtGui.QImage(str(image_path))
                width, height = max(1, image.width()), max(1, image.height())
                data = base64.b64encode(image_path.read_bytes()).decode("ascii")
            document = (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
                f'viewBox="0 0 {width} {height}">'
                f'<image width="{width}" height="{height}" href="data:image/png;base64,{data}"/>'
                '</svg>')
            Path(filename).write_text(document, encoding="utf-8")
            self.statusBar().showMessage(f"已保存 {filename}（SVG 位图回退）")

    def export_report(self):
        """Export the current view and automatic measurements as a standalone HTML report."""
        if self.capture is None or self.active_bode_path is not None or not self.panes:
            self.statusBar().showMessage("请先打开时域波形")
            return
        filename, _ = Qt.QFileDialog.getSaveFileName(
            self, "导出 HTML 报告", "scope_report.html", "HTML (*.html)")
        if not filename:
            return
        try:
            with tempfile.TemporaryDirectory() as folder:
                image_path = Path(folder) / "scope.png"
                exporter = ImageExporter(self.canvas.ci)
                exporter.parameters()["width"] = max(1400, int(self.canvas.ci.width()))
                exporter.export(str(image_path))
                image_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
            auto_rows = []
            auto_error = ""
            auto_window = ""
            try:
                auto_rows, lower, upper, use_cursors = self.compute_auto_measurements()
                auto_window = (f"{'A–B' if use_cursors else '视窗'} "
                               f"{lower * 1000:.9g} – {upper * 1000:.9g} ms")
            except ValueError as error:
                auto_error = str(error)
            rows_html = "".join(
                f"<tr><td>{escape(str(name))}</td><td>{escape(str(metric))}</td>"
                f"<td>{escape(str(value))}</td></tr>"
                for name, metric, value in auto_rows)
            error_html = (f'<p class="note">未生成自动测量：{escape(auto_error)}</p>'
                          if auto_error else "")
            html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>SIM_YS 波形报告 · {escape(self.capture.case.label)}</title>
<style>
body {{ background:#0f1621; color:#e6edf5; font-family:Segoe UI, Microsoft YaHei, sans-serif; margin:24px; }}
h1,h2 {{ color:#7fe3d0; }} h2 {{ margin-top:26px; font-size:17px; }}
.meta {{ color:#9fb3c8; font-size:13px; margin-bottom:14px; }}
img {{ max-width:100%; border:1px solid #31455a; border-radius:6px; }}
table {{ border-collapse:collapse; margin-top:10px; font-size:13px; }}
th,td {{ border:1px solid #31455a; padding:6px 22px 6px 8px; text-align:left; }}
th {{ background:#182536; color:#9fe7d8; }}
.note {{ color:#d6b273; font-size:13px; }}
</style></head><body>
<h1>SIM_YS 波形报告</h1>
<div class="meta">文件：{escape(self.capture.case.label)}<br>
生成时间：{escape(time.strftime('%Y-%m-%d %H:%M:%S'))}<br>
测量窗口：{escape(auto_window or '—')}</div>
<img src="data:image/png;base64,{image_b64}" alt="波形截图">
<h2>自动测量</h2>
{error_html}
<table><thead><tr><th>信号 / 对象</th><th>指标</th><th>数值</th></tr></thead>
<tbody>{rows_html}</tbody></table>
</body></html>
"""
            Path(filename).write_text(html, encoding="utf-8")
            self.statusBar().showMessage(f"已保存报告 {filename}")
        except OSError as error:
            self.statusBar().showMessage(f"导出报告失败：{error}")
        except Exception as error:
            self.statusBar().showMessage(f"导出报告失败：{error}")

    def _register_initial_ephemeral(self, store, explicit_paths):
        for raw in (explicit_paths or ()):
            p = Path(raw).expanduser().resolve()
            self.ephemeral_paths.add(p)
            claim_session_owner(p)
        for case in store.cases.values():
            candidate = case.archive_path or (case.sources[0].path if case.sources else None)
            if candidate and is_ephemeral_path(candidate):
                p = Path(candidate).expanduser().resolve()
                self.ephemeral_paths.add(p)
                claim_session_owner(p)

    @QtCore.Slot(str)
    def register_ephemeral_path(self, path_str):
        p = Path(path_str).expanduser().resolve()
        self.ephemeral_paths.add(p)
        claim_session_owner(p)
        self.setWindowTitle(f"{self.base_title} [临时会话 · 关闭将自动清理]")

    def save_wfs(self):
        if self.capture is None:
            return
        case = self.capture.case
        src = case.archive_path
        default_dir = str(self.directory if self.directory.is_dir() else Path.home())
        default_name = str(Path(default_dir) / f"{case.label or 'waveform'}.wfs")
        filename, _ = Qt.QFileDialog.getSaveFileName(self, "保存波形归档", default_name, "WFS (*.wfs)")
        if not filename:
            return
        dst = Path(filename).expanduser().resolve()
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src is not None and Path(src).is_file():
                shutil.copy2(src, dst)
            else:
                from .archive import write_archive
                write_archive(dst, case, list(self.capture.signals.values()))
        except OSError as exc:
            self.statusBar().showMessage(f"保存失败：{exc}")
            return
        self.statusBar().showMessage(f"已永久保存波形：{dst}")

    def save_csv(self):
        if not self.active_signals():
            return
        filename, _ = Qt.QFileDialog.getSaveFileName(self, "导出当前时间窗口", "scope.csv", "CSV (*.csv)")
        if not filename:
            return
        lower, upper = self.time_range()
        signals = [self.capture.signals[key] for key in self.active_signals()]
        self.statusBar().showMessage("导出原始样本…")
        self.workers.start(Job(partial(export_csv, filename, signals, lower / 1000, upper / 1000),
                               self.exported))

    @QtCore.Slot(object, object)
    def exported(self, filename, error):
        self.statusBar().showMessage(error if error else f"已保存 {filename}")

    def closeEvent(self, event):
        self.refine_timer.stop()
        self.close_magnetic_view()
        self.workers.waitForDone()
        self.zoom.stop()
        self.watch_debounce.stop()
        if self.watched_dir:
            self.dir_watcher.removePath(str(self.watched_dir))
            self.watched_dir = None
        if self.ipc_server is not None:
            self.ipc_server.close()
            self.ipc_server = None
        self.save_page()
        self.persist_workspace()
        self.settings.setValue("ui/measure", self.measure.isChecked())
        self.settings.setValue("ui/snap", self.snap.isChecked())
        self.settings.setValue("ui/envelope", self.envelope.isChecked())
        self.settings.setValue("ui/sinc", self.sinc.isChecked())
        self.settings.setValue("ui/markers", self.markers.isChecked())
        self.settings.sync()
        self.updating_range = True
        self.canvas.viewport().removeEventFilter(self)
        self.canvas.clear()
        self.panes.clear()
        # Explicitly release waveform arrays from RAM and purge unsaved ephemeral caches.
        self.capture = None
        self.times = None
        self.snap_candidates = np.empty(0)
        self.event_times = np.empty(0)
        self.stats.clear()
        self.sampling_notes.clear()
        self.store.clear_memory()
        if self.ephemeral_paths:
            cleanup_ephemeral_paths(self.ephemeral_paths)
            self.ephemeral_paths.clear()
        gc.collect()
        super().closeEvent(event)


def run_app(cases, cpu=False, title="波形示波器", detail_builder=None, detail_supported=None,
            *, settings_app="WaveformScope", directory=None, restore_previous=True,
            enable_ipc=True, ipc_server_name=None, new_window=False,
            diagnosis_path=None, zoom_range=None, ephemeral_paths=None, config_path=None,
            focus_meta=None):
    # Claim ownership of incoming session files BEFORE cleaning stale sessions so
    # an ephemeral session handed off by an already-exited simulator is never deleted.
    for p in (ephemeral_paths or ()):
        claim_session_owner(p)
    for case in cases.values():
        cand = case.archive_path or (case.sources[0].path if case.sources else None)
        if cand:
            claim_session_owner(cand)
    cleanup_stale_sessions()
    resolved_config = Path(config_path).expanduser().resolve() if config_path else None
    if resolved_config is None and len(cases) == 1:
        only_case = next(iter(cases.values()))
        candidate = only_case.archive_path or (only_case.sources[0].path if only_case.sources else None)
        if candidate:
            resolved_config = discover_sidecar_config(candidate)
    loaded_cfg = load_scope_config(resolved_config) if resolved_config is not None else None
    effective_ephemeral = list(ephemeral_paths or ())
    if loaded_cfg is not None and loaded_cfg.ephemeral is True:
        for case in cases.values():
            cand = case.archive_path or (case.sources[0].path if case.sources else None)
            if cand:
                effective_ephemeral.append(Path(cand).expanduser().resolve())
    if enable_ipc and not new_window and cases and os.environ.get("SIMYS_SCOPE_NO_IPC") != "1":
        from .scope_ipc import notify_running_scope
        if notify_running_scope(list(cases.keys()), server_name=ipc_server_name,
                                diagnosis=diagnosis_path, zoom=zoom_range,
                                ephemeral=bool(effective_ephemeral),
                                config=resolved_config,
                                focus_meta=focus_meta):
            return 0
    app = ScopeApplication(sys.argv[:1])
    app.setApplicationName(loaded_cfg.title if (loaded_cfg and loaded_cfg.title) else title)
    if icon_path := (os.environ.get("SIMYS_SCOPE_APP_ICON") or os.environ.get("PFC_SCOPE_APP_ICON")):
        app.setWindowIcon(QtGui.QIcon(icon_path))
    pg.setConfigOptions(foreground="#b9cadb", antialias=True)
    settings = QtCore.QSettings("PowerDesignTools", settings_app)
    use_gl = False if cpu else bool(settings.value("ui/use_gl", True, type=bool))
    window = Scope(
        Store(cases), use_gl, loaded_cfg.title if (loaded_cfg and loaded_cfg.title) else title,
        detail_builder, detail_supported, settings=settings,
        directory=directory, restore_previous=restore_previous,
        ephemeral_paths=effective_ephemeral or None,
    )
    if loaded_cfg is not None:
        window.apply_scope_config(loaded_cfg)
    if enable_ipc and not new_window and os.environ.get("SIMYS_SCOPE_NO_IPC") != "1":
        from .scope_ipc import ScopeIpcServer
        server = ScopeIpcServer(server_name=ipc_server_name, parent=window)
        if server.start():
            server.ephemeral_registered.connect(window.register_ephemeral_path)
            server.config_requested.connect(window._on_ipc_config)
            server.open_requested.connect(window.reload_document)
            server.open_with_options.connect(window._on_ipc_open_options)
            server.focus_requested.connect(window._on_ipc_focus)
            window.ipc_server = server
    if diagnosis_path is not None or zoom_range is not None or focus_meta is not None:
        QtCore.QTimer.singleShot(
            0,
            lambda: window.apply_focus(diagnosis_path=diagnosis_path, zoom_range=zoom_range, focus_meta=focus_meta),
        )
    app.attach_scope(window)
    window.show()
    return app.exec()
