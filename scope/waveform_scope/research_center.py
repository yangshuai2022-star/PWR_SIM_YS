"""Desktop Research Center widget backed by `tools/research_center.py`."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from PySide6 import QtCore, QtWidgets

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import research_center as rc_mod


class ResearchQueueWorker(QtCore.QThread):
    """Runs queued research tasks off the Qt UI thread."""

    finished_task = QtCore.Signal(object)
    failed_task = QtCore.Signal(str)

    def __init__(self, *, queue_path: Path | None = None, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._queue_path = queue_path or rc_mod.DEFAULT_QUEUE_PATH

    def run(self) -> None:
        try:
            task = rc_mod.run_next(queue_path=self._queue_path)
            self.finished_task.emit(task)
        except Exception as exc:
            self.failed_task.emit(str(exc))


class ResearchCenterWidget(QtWidgets.QWidget):
    """Persistent overnight research task queue & morning report launcher."""

    overlayRequested = QtCore.Signal(str, str)

    def __init__(
        self,
        *,
        queue_path: Path | str | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("researchCenterWidget")
        self._queue_path = Path(queue_path) if queue_path is not None else rc_mod.DEFAULT_QUEUE_PATH
        self._worker: ResearchQueueWorker | None = None
        self._tasks: list[dict[str, Any]] = []
        self._default_netlist: Path = ROOT / "user_config" / "template_mna" / "netlist.json"

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        hdr = QtWidgets.QLabel("Research Center · 夜间研究任务队列")
        hdr.setStyleSheet("font-weight: 600; color: #93c5fd;")
        layout.addWidget(hdr)

        form = QtWidgets.QHBoxLayout()
        self._title_edit = QtWidgets.QLineEdit()
        self._title_edit.setPlaceholderText("任务名称 (例如 Buck 48V→12V 瞬态优化研究)")
        self._loop_combo = QtWidgets.QComboBox()
        self._loop_combo.addItems(["research", "optimization", "adversarial", "debug", "design", "calibration"])
        form.addWidget(self._title_edit, 1)
        form.addWidget(self._loop_combo)
        layout.addLayout(form)

        btns = QtWidgets.QHBoxLayout()
        self._enqueue_btn = QtWidgets.QPushButton("加入研究任务")
        self._run_btn = QtWidgets.QPushButton("执行下一任务")
        self._pause_btn = QtWidgets.QPushButton("暂停")
        self._refresh_btn = QtWidgets.QPushButton("刷新")
        self._report_btn = QtWidgets.QPushButton("打开晨报")
        for b in (self._enqueue_btn, self._run_btn, self._pause_btn, self._refresh_btn, self._report_btn):
            btns.addWidget(b)
        layout.addLayout(btns)

        self._table = QtWidgets.QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["任务名称", "Loop 类型", "状态", "实验次数", "最优结果"])
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self._table, 1)

        self._status_lbl = QtWidgets.QLabel("就绪")
        self._status_lbl.setWordWrap(True)
        layout.addWidget(self._status_lbl)

        self._enqueue_btn.clicked.connect(self._on_enqueue)
        self._run_btn.clicked.connect(self._on_run_next)
        self._pause_btn.clicked.connect(self._on_pause)
        self._refresh_btn.clicked.connect(self.refresh_queue)
        self._report_btn.clicked.connect(self._on_open_report)

        self.refresh_queue()

    def set_default_netlist(self, path: Path | str) -> None:
        self._default_netlist = Path(path).resolve()

    def refresh_queue(self) -> None:
        self._tasks = rc_mod.list_tasks(queue_path=self._queue_path)
        self._table.setRowCount(len(self._tasks))
        for r, task in enumerate(self._tasks):
            best = task.get("summary_metrics") or {}
            best_str = json.dumps(best, ensure_ascii=False) if best else "-"
            vals = [
                str(task.get("title", "")),
                str(task.get("loop_type", "")),
                str(task.get("state", "")),
                str(task.get("evals_completed", 0)),
                best_str,
            ]
            for c, val in enumerate(vals):
                self._table.setItem(r, c, QtWidgets.QTableWidgetItem(val))
        st = rc_mod.status(queue_path=self._queue_path)
        self._status_lbl.setText(f"总任务: {st['total']} · 状态分布: {st['counts']}")

    def _selected_task(self) -> dict[str, Any] | None:
        row = self._table.currentRow()
        if 0 <= row < len(self._tasks):
            return self._tasks[row]
        return self._tasks[0] if self._tasks else None

    def _on_enqueue(self) -> None:
        title = self._title_edit.text().strip() or "LLC Mode-Switch Overnight Study"
        loop_type = self._loop_combo.currentText()
        if not self._default_netlist.is_file():
            self._status_lbl.setText(f"未找到默认网表: {self._default_netlist}")
            return
        task = rc_mod.enqueue(title, loop_type, self._default_netlist, queue_path=self._queue_path)
        self._title_edit.clear()
        self.refresh_queue()
        self._status_lbl.setText(f"已加入队列: {task['task_id']}")

    def _on_pause(self) -> None:
        task = self._selected_task()
        if not task:
            return
        rc_mod.pause(task["task_id"], queue_path=self._queue_path)
        self.refresh_queue()
        self._status_lbl.setText(f"已暂停: {task['task_id']}")

    def _on_run_next(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._status_lbl.setText("已有后台研究任务正在运行")
            return
        self._status_lbl.setText("后台执行下一研究任务中…")
        self._worker = ResearchQueueWorker(queue_path=self._queue_path, parent=self)
        self._worker.finished_task.connect(self._on_worker_done)
        self._worker.failed_task.connect(self._on_worker_fail)
        self._worker.start()

    def _on_worker_done(self, task: object) -> None:
        self.refresh_queue()
        if isinstance(task, dict):
            self._status_lbl.setText(f"完成: {task.get('task_id')} ({task.get('state')})")
        else:
            self._status_lbl.setText("队列中无待执行任务")

    def _on_worker_fail(self, message: str) -> None:
        self.refresh_queue()
        self._status_lbl.setText(f"任务执行失败: {message}")

    def _on_open_report(self) -> None:
        task = self._selected_task()
        if not task:
            return
        info = rc_mod.get_report(task["task_id"], queue_path=self._queue_path)
        html_path = info.get("morning_report_html")
        if html_path and Path(html_path).is_file():
            self._status_lbl.setText(f"晨报路径: {html_path}")
            report = info.get("report") or {}
            wfs = report.get("baseline_wfs")
            if wfs and Path(wfs).is_file():
                self.overlayRequested.emit(wfs, "vout_v")
        else:
            self._status_lbl.setText("该任务尚未生成晨报")
