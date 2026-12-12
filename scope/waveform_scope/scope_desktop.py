#!/usr/bin/env python3
"""Desktop waveform viewer."""

from collections import deque
from dataclasses import dataclass, field
from functools import partial
from html import escape
import json
import os
from pathlib import Path
import sys
from threading import Thread

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets as Qt
from PySide6.QtOpenGLWidgets import QOpenGLWidget
import pyqtgraph as pg
from pyqtgraph.exporters import ImageExporter

from .bode_view import BodeWidget
from .power_measurements import compute_fft_thd, window_power_stats
from .scope_data import FILE_SUFFIXES, Signal, Source, Store, export_csv, file_case, read_csv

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
    bench_overlay: Signal | None = None


@dataclass
class Page:
    title: str
    panes: list = field(default_factory=list)
    bounds: tuple | None = None
    columns: int = 1
    selected: int = 0
    times: list | None = None
    show_cursors: bool = False
    auto_y: bool = True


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
    traces: dict = field(default_factory=dict)

    binary: bool = False
    points: dict = field(default_factory=dict)
    bench_curve: pg.PlotCurveItem | None = None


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
    def __init__(self, store, use_gl, title="波形示波器", detail_builder=None, detail_supported=None,
                 *, settings=None, directory=None, restore_previous=True):
        super().__init__()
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
        self.workers = QtCore.QThreadPool(self, maxThreadCount=1)
        self.setWindowTitle(title)
        file_menu = self.menuBar().addMenu("文件")
        self.open_action = file_menu.addAction("打开结果文件…", self.open_file)
        self.open_action.setShortcut(QtGui.QKeySequence.StandardKey.Open)
        self.recent_menu = file_menu.addMenu("最近打开")
        self.recent_menu.setToolTipsVisible(True)
        self.directory_action = file_menu.addAction("输入波形目录", self.focus_directory)
        self.directory_action.setShortcut(QtGui.QKeySequence("Ctrl+L"))
        file_menu.addSeparator()
        file_menu.addAction("保存 PNG…", self.save_png)
        file_menu.addAction("导出 CSV…", self.save_csv)
        self.waveform_menu = self.menuBar().addMenu("波形测量")
        self.fft_action = self.waveform_menu.addAction("区间测量 / FFT…", self.show_window_measurements)
        self.waveform_menu.addAction("叠加实测 CSV…", self.prompt_bench_overlay)
        self.clear_bench_action = self.waveform_menu.addAction("清除实测叠加", self.clear_bench_overlay)
        self.waveform_menu.addAction("打开诊断 JSON…", self.prompt_diagnosis_windows)
        self.waveform_menu.addAction("新建磁场分析…（快捷向导）", self.launch_magnetic_wizard)
        self.waveform_menu.addAction("打开磁场绑定…（JSON Sidecar）", self.open_magnetic_binding)
        self.diagnosis_menu = self.waveform_menu.addMenu("跳转诊断时间窗")
        self.waveform_menu.setEnabled(False)
        self.resize(1370, 860)
        self.setMinimumSize(900, 595)
        self.setStyleSheet(STYLE)
        body = Qt.QWidget(objectName="surface")
        self.setCentralWidget(body)
        layout = Qt.QVBoxLayout(body)
        layout.setContentsMargins(10, 8, 10, 4)
        layout.setSpacing(5)

        header = Qt.QHBoxLayout()
        header.addWidget(Qt.QLabel(title, objectName="brand"))
        header.addStretch()
        self.renderer = Qt.QLabel("OpenGL 初始化中" if use_gl else "CPU 绘图", objectName="renderer")
        header.addWidget(self.renderer)
        self.cases = Qt.QComboBox()
        self.cases.setToolTip("选择已完成的仿真记录")
        self.cases.setMinimumWidth(205)
        for case in store.cases.values():
            self.cases.addItem(case.label, case.id)
        self.cases.currentIndexChanged.connect(self.load_case)
        header.addWidget(self.cases)
        self.open_button = self.button("打开文件…", self.open_file)
        header.addWidget(self.open_button)
        self.reload_button = self.button("刷新", self.reload_current, "Ctrl+R")
        self.reload_button.setToolTip("从磁盘重新载入当前波形文件 (Ctrl+R)")
        self.reload_button.setEnabled(False)
        header.addWidget(self.reload_button)
        self.recent_button = Qt.QPushButton("最近打开")
        self.recent_button.setMenu(self.recent_menu)
        header.addWidget(self.recent_button)
        layout.addLayout(header)
        layout.addWidget(self.file_navigation())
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
        rows.addLayout(self.toolbar())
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
        self.cursor_readout = Qt.QLabel(objectName="hint")
        self.cursor_readout.setToolTip("ΔY 使用连续信号的线性插值或阶跃信号的保持值")
        self.cursor_readout.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cursor_readout.hide()
        layout.addWidget(self.cursor_readout)
        layout.addWidget(self.measurements())
        self.empty_button.setText("打开波形文件…")
        self.empty_button.setEnabled(True)
        self.display.setCurrentWidget(self.empty)
        self.statusBar().showMessage("可从目录文件列表选择波形")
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
        if self.isMinimized():
            self.showNormal()
        if self.isVisible():
            self.raise_()
            self.activateWindow()
        self.pending_documents.append(path)
        self.open_pending_documents()

    def open_pending_documents(self):
        while self.pending_documents and not self.busy:
            target = str(self.pending_documents.popleft())
            self.store.invalidate(target)
            self.add_file(target)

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
        row.addSpacing(9)
        row.addWidget(self.button("全览", self.fit, "F"))
        row.addWidget(self.button("＋", partial(self.zoom_by, 0.5), "+"))
        row.addWidget(self.button("−", partial(self.zoom_by, 2.0), "-"))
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
        self.ab.setToolTip("显示或隐藏 A/B 游标")
        row.addWidget(self.ab)
        row.addStretch()
        self.measure = self.button("测量", self.toggle_measurements, "M")
        self.measure.setCheckable(True)
        self.measure.setToolTip("显示或收起视窗、原始样本统计和游标读数")
        row.addWidget(self.measure)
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
                      f_fund_hz=None, thd_pct=None, freqs_hz=None, mag_db=None, fft_error=None)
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
        dialog.resize(680, 430)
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
        close = Qt.QDialogButtonBox(Qt.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.close)
        layout.addWidget(close)
        dialog.show()
        return dialog

    def _active_pane_setup(self):
        if self.active_bode_path is not None or not self.panes:
            raise ValueError("请先选择时域窗格")
        return self.page.panes[self.page.selected]

    def _set_bench_overlay(self, signal):
        setup = self._active_pane_setup()
        setup.bench_overlay = signal
        self.clear_bench_action.setEnabled(signal is not None)
        self.refresh_headers()
        self.update_view()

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

    def prompt_bench_overlay(self):
        path, _ = Qt.QFileDialog.getOpenFileName(self, "叠加实测 CSV", str(self.directory), "CSV (*.csv *.csv.gz)")
        if not path:
            return
        try:
            channels = read_csv(Source(Path(path), "", "Bench"))
            if not channels:
                raise ValueError("实测 CSV 没有可用信号")
            selected = channels[0].id
            if len(channels) > 1:
                selected, ok = Qt.QInputDialog.getItem(self, "实测 CSV", "信号列",
                                                       [channel.id for channel in channels], editable=False)
                if not ok:
                    return
            self._set_bench_overlay(next(channel for channel in channels if channel.id == selected))
        except (OSError, ValueError) as error:
            self.statusBar().showMessage(f"无法叠加实测 CSV：{error}")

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


    def apply_focus(self, diagnosis_path=None, zoom_range=None):
        """Load diagnosis zoom windows and/or jump directly to a [t_start_s, t_stop_s] window."""
        if self.capture is None or not self.panes:
            self._pending_focus = (diagnosis_path, zoom_range)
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
        if zoom_range is not None and self.capture is not None:
            lower, upper = float(zoom_range[0]), float(zoom_range[1])
            lower, upper = max(self.capture.lower, lower), min(self.capture.upper, upper)
            if lower < upper:
                self.set_range(lower * 1000, upper * 1000)
                self.refresh_zoom()
                return True
        elif windows:
            return self.jump_to_diagnosis_window(0)
        return False

    def _on_ipc_open_options(self, _path, diagnosis_path, zoom_range):
        self.apply_focus(diagnosis_path=diagnosis_path, zoom_range=zoom_range)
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
            self.workspaces[capture.case.id] = self.default_workspace()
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
        pending = getattr(self, "_pending_focus", None)
        if pending is not None:
            self._pending_focus = None
            self.apply_focus(diagnosis_path=pending[0], zoom_range=pending[1])
        warning = f" · {len(capture.warnings)} 个来源无法读取" if capture.warnings else ""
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
        self.page.auto_y = self.auto_y.isChecked()
        if not self.page.auto_y:
            for setup, pane in zip(self.page.panes, self.panes):
                setup.y_range = tuple(pane.plot.viewRange()[1])

    def show_page(self):
        self.times = None if self.page.times is None else self.page.times.copy()
        self.ab.setChecked(self.page.show_cursors)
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
            self.canvas.viewport().installEventFilter(self)
            self.canvas.viewport().update()

    def rebuild_panes(self):
        self.updating_range = True
        try:
            self.canvas.clear()
            self.panes.clear()
            self.sampling_notes.clear()
            columns = self.page.columns
            count = len(self.page.panes)
            for index, setup in enumerate(self.page.panes):
                row, col = divmod(index, columns)
                self.create_plot(setup, index, row, col, index + columns >= count)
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
        self.update_view()

    def create_plot(self, setup, index, row, col, bottom):
        label = self.canvas.addLabel("", row=row * 2, col=col, justify="left")
        label.setMinimumHeight(20)
        label.setPreferredHeight(20)
        label.setToolTip("双击编辑信号，右键管理窗格")
        view = ScopeViewBox()
        view.box_applied.connect(self.refresh_zoom)
        plot = self.canvas.addPlot(row=row * 2 + 1, col=col, viewBox=view)
        plot.setMinimumHeight(100)
        plot.setMenuEnabled(False)
        plot.hideButtons()
        plot.showGrid(x=True, y=True, alpha=0.26)
        plot.getAxis("left").setWidth(62)
        plot.getAxis("left").enableAutoSIPrefix(False)
        axis = plot.getAxis("bottom")
        axis.enableAutoSIPrefix(False)
        axis.setLabel("时间", units="ms")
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
        pane = Pane(plot, label, cursors)
        self.panes.append(pane)
        self.set_traces(pane, setup.keys, index)
        if setup.y_range and not self.auto_y.isChecked():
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
            self.set_traces(self.panes[index], keys, index)
            self.refresh_measure_signal()
            self.refresh_headers()
            self.update_view()

    def set_traces(self, pane, keys, index):
        for curve, _ in pane.traces.values():
            pane.plot.removeItem(curve)
        for points in pane.points.values():
            pane.plot.removeItem(points)
        pane.traces.clear()
        pane.points.clear()
        for offset, key in enumerate(keys):
            if key not in self.capture.signals:
                continue
            color = PALETTE[(index + offset) % len(PALETTE)]
            curve = pg.PlotCurveItem(pen=pg.mkPen(color, width=1), connect="finite")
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
        self.refresh_measure_signal()
        self.refresh_headers()

    def refresh_measure_signal(self):
        key = self.measure_signal.currentData()
        with QtCore.QSignalBlocker(self.measure_signal):
            self.measure_signal.clear()
            if 0 <= self.page.selected < len(self.panes):
                pane = self.panes[self.page.selected]
                for signal_id in pane.traces:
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
            signals = [self.capture.signals[key].describe() for key in pane.traces]
            for signal, (_, color) in zip(signals, pane.traces.values()):
                unit = signal["unit"]
                units.add(unit)
                title = signal["label"]
                if sum(other["label"] == title for other in signals) > 1:
                    title += f" · {signal['group']}"
                suffix = f" [{unit}]" if unit else ""
                note = self.sampling_notes.get(signal["id"], "")
                mag_badge = ""
                if self.magnetic_dock is not None and self.magnetic_dock.replay.signal_id == signal["id"]:
                    mag_badge = f' <b style="color:#4fdcc4">[3D磁场·{escape(self.magnetic_dock.replay.device_id)}]</b>'
                tags.append(f'<span style="color:{color}">{escape(title + suffix + note)}</span>{mag_badge}')
            bench = self.page.panes[index].bench_overlay
            if bench is not None:
                name = escape(f"实测 {bench.source.path.name} · {bench.column}")
                tags.append(f'<span style="color:{BENCH_COLOR}">{name}</span>')
            pane.label.setText("　".join(tags))
            pane.plot.setLabel("left", next(iter(units)) if len(units) == 1 else "")
            pane.plot.getAxis("left").setTicks([[(0, "0"), (1, "1")]] if pane.binary else None)

    def chart_clicked(self, event):
        for index, pane in enumerate(self.panes):
            pos = event.scenePos()
            on_header = pane.label.sceneBoundingRect().contains(pos)
            if on_header or pane.plot.sceneBoundingRect().contains(pos):
                self.select_pane(index)
                if event.button() == QtCore.Qt.MouseButton.RightButton:
                    self.pane_options.menu().popup(QtGui.QCursor.pos())
                elif event.double() and event.button() == QtCore.Qt.MouseButton.LeftButton:
                    self.edit_selected()
                return

    def pane_menu(self):
        menu = Qt.QMenu(self)
        menu.addAction("添加／移除曲线", self.edit_selected)
        up = menu.addAction("窗格上移", partial(self.move_pane, -1))
        down = menu.addAction("窗格下移", partial(self.move_pane, 1))
        menu.addSeparator()
        menu.addAction("移除此窗格", self.remove_pane)

        def available_moves():
            up.setEnabled(self.page.selected > 0)
            down.setEnabled(self.page.selected < len(self.panes) - 1)

        menu.aboutToShow.connect(available_moves)
        return menu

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
        for pane in self.panes:
            pane.plot.getViewBox().setMouseEnabled(x=True, y=not self.auto_y.isChecked())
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
        self.updating_range = True
        try:
            self.page.bounds = tuple(bounds)
            for pane in self.panes:
                if pane.plot.getViewBox() is not source:
                    pane.plot.setXRange(*bounds, padding=0)
        finally:
            self.updating_range = False
        self.schedule_view()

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
        return super().eventFilter(watched, event)

    def schedule_view(self):
        self.refine_timer.stop()
        self.zoom.start()

    def refresh_zoom(self):
        self.zoom.stop()
        self.update_view()

    def active_signals(self):
        return list(dict.fromkeys(key for pane in self.panes for key in pane.traces))

    def update_view(self):
        if not self.panes:
            self.stats.clear()
            self.refresh_measurements()
            return
        lower, upper = self.time_range()
        budget = max(256, min(8192, 2 * self.canvas.viewport().width() // self.page.columns))
        try:
            results = {
                key: self.capture.signals[key].view(lower / 1000, upper / 1000, budget)
                for key in self.active_signals()
            }
        except ValueError as error:
            self.statusBar().showMessage(str(error))
            return
        self.stats = {key: record[2:] for key, record in results.items()}
        notes = {}
        for pane, setup in zip(self.panes, self.page.panes):
            extrema = []
            for key, (curve, color) in pane.traces.items():
                time, value, samples, y0, y1 = results[key]
                x, y = time * 1000, value
                mode = self.capture.signals[key].kind
                sparse = False
                connect = "finite"
                if mode == "step" and x.size:
                    x, y = step_vertices(x, y)
                elif mode == "analog":
                    gaps = np.diff(x)
                    limit = (upper - lower) / 32
                    visible_gaps = np.minimum(x[1:], upper) - np.maximum(x[:-1], lower)
                    largest = max(0.0, float(visible_gaps.max())) if gaps.size else 0
                    sparse = samples < 2 or largest > limit
                    if sparse:
                        notes[key] = (f" · {samples} 点"
                                      + (f"，间隔至 {duration_label(largest)}" if largest else ""))
                        # Keep measured vertices visible while breaking genuinely sparse stretches.
                        connect = np.r_[(gaps <= (upper - lower) / 8) & np.isfinite(y[:-1]) & np.isfinite(y[1:]), False]
                curve.setData(x=x, y=y, connect=connect)
                dots = pane.points.get(key)
                if sparse and dots is None:
                    dots = pg.ScatterPlotItem(size=5, pen=None, brush=pg.mkBrush(color))
                    pane.plot.addItem(dots)
                    pane.points[key] = dots
                if dots is not None:
                    if sparse:
                        visible = (x >= lower) & (x <= upper) & np.isfinite(y)
                        dots.setData(x=x[visible], y=y[visible])
                    dots.setVisible(sparse)
                if y0 is not None:
                    extrema.extend((y0, y1))
                elif len(y) and np.isfinite(y).any():
                    extrema.extend((np.nanmin(y), np.nanmax(y)))
            bench = setup.bench_overlay
            if bench is not None:
                if pane.bench_curve is None:
                    pen = pg.mkPen(BENCH_COLOR, width=1.5, style=QtCore.Qt.PenStyle.DashLine)
                    pane.bench_curve = pg.PlotCurveItem(pen=pen, connect="finite")
                    pane.plot.addItem(pane.bench_curve)
                bt, by, _, minimum, maximum = bench.view(lower / 1000, upper / 1000, budget)
                pane.bench_curve.setData(x=bt * 1000, y=by)
                if minimum is not None:
                    extrema.extend((minimum, maximum))
            elif pane.bench_curve is not None:
                pane.plot.removeItem(pane.bench_curve)
                pane.bench_curve = None
            if pane.binary and self.auto_y.isChecked() and bench is None:
                pane.plot.setYRange(-0.08, 1.08, padding=0)
            elif extrema and self.auto_y.isChecked():
                y0, y1 = min(extrema), max(extrema)
                pad = 0.08 * (y1 - y0) if y0 != y1 else 0.04 * max(1, abs(y0))
                pane.plot.setYRange(y0 - pad, y1 + pad, padding=0)
        self.refine_timer.stop()
        if (notes and self.auto_detail is not None and self.auto_detail.isChecked()
                and self.auto_detail.isVisible() and not self.detail_running
                and upper - lower >= 1e-8 and lower < self.capture.upper * 1000
                and upper > self.capture.lower * 1000):
            self.refine_timer.start()
        if notes != self.sampling_notes:
            self.sampling_notes = notes
            self.refresh_headers()
        self.refresh_measurements()

    def toggle_cursors(self):
        if self.ab.isChecked():
            start, stop = self.time_range()
            if self.times is None or not all(start <= time <= stop for time in self.times):
                self.times = [start + ratio * (stop - start) for ratio in (0.34, 0.66)]
        self.sync_cursors()
        self.refresh_measurements()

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
        self.times[slot] = float(line.value())
        self.sync_cursors()
        self.refresh_measurements()

    def refresh_cursor_readout(self):
        visible = self.ab.isChecked() and self.times is not None and bool(self.panes) and self.active_bode_path is None
        self.cursor_readout.setVisible(visible)
        if not visible:
            return
        a, b = self.times
        delta = b - a
        freq = 1000 / abs(delta) if delta else None
        text = (f"tA {a:.9g} ms   ·   tB {b:.9g} ms   ·   Δt {duration_label(delta)}"
                f"   ·   1/Δt {display_value(freq)} Hz")
        key = self.measure_signal.currentData()
        if key is not None:
            signal = self.capture.signals[key]
            try:
                dy = cursor_value(signal, b / 1000, np.inf) - cursor_value(signal, a / 1000, np.inf)
            except ValueError:
                dy = None
            meta = signal.describe()
            text += f"   ·   ΔY {meta['label']} {display_value(dy)} {meta['unit']}".rstrip()
        self.cursor_readout.setText(text)

    def refresh_measurements(self):
        self.refresh_cursor_readout()
        if not self.measure.isChecked():
            return
        lower, upper = self.time_range()
        text = f"视窗 {lower:.9g} – {upper:.9g} ms   ·   {duration_label(upper - lower)}"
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
        self.updating_range = True
        self.canvas.viewport().removeEventFilter(self)
        self.canvas.clear()
        self.panes.clear()
        super().closeEvent(event)


def run_app(cases, cpu=False, title="波形示波器", detail_builder=None, detail_supported=None,
            *, settings_app="WaveformScope", directory=None, restore_previous=True,
            enable_ipc=True, ipc_server_name=None, new_window=False,
            diagnosis_path=None, zoom_range=None):
    if enable_ipc and not new_window and cases and os.environ.get("SIMYS_SCOPE_NO_IPC") != "1":
        from .scope_ipc import notify_running_scope
        if notify_running_scope(list(cases.keys()), server_name=ipc_server_name,
                                diagnosis=diagnosis_path, zoom=zoom_range):
            return 0
    app = ScopeApplication(sys.argv[:1])
    app.setApplicationName(title)
    if icon_path := (os.environ.get("SIMYS_SCOPE_APP_ICON") or os.environ.get("PFC_SCOPE_APP_ICON")):
        app.setWindowIcon(QtGui.QIcon(icon_path))
    pg.setConfigOptions(foreground="#b9cadb", antialias=False)
    settings = QtCore.QSettings("PowerDesignTools", settings_app)
    window = Scope(
        Store(cases), not cpu, title, detail_builder, detail_supported, settings=settings,
        directory=directory, restore_previous=restore_previous,
    )
    if enable_ipc and not new_window and os.environ.get("SIMYS_SCOPE_NO_IPC") != "1":
        from .scope_ipc import ScopeIpcServer
        server = ScopeIpcServer(server_name=ipc_server_name, parent=window)
        if server.start():
            server.open_requested.connect(window.reload_document)
            server.open_with_options.connect(window._on_ipc_open_options)
            window.ipc_server = server
    if diagnosis_path is not None or zoom_range is not None:
        QtCore.QTimer.singleShot(0, lambda: window.apply_focus(diagnosis_path=diagnosis_path, zoom_range=zoom_range))
    app.attach_scope(window)
    window.show()
    return app.exec()
