"""SIM_YS AI-First Visual Companion (Route A: De-IDE waveform, Bode, topology & sign-off viewer)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
import shlex
from pathlib import Path
import subprocess
import sys
from typing import Any

from PySide6 import QtCore, QtGui, QtSvgWidgets, QtWidgets
import pyqtgraph as pg

from .scope_data import Store
from .scope_desktop import STYLE as SCOPE_STYLE, Scope, ScopeApplication


COMPANION_STYLE = SCOPE_STYLE + """
QMainWindow, QWidget#companionRoot { background: #0e141c; color: #dce5ef; }
QFrame#topBar { background: #131b26; border-bottom: 1px solid #263445; }
QFrame#reviewRail { background: #121a24; border-right: 1px solid #263445; }
QLabel#railHeading { color: #8ea4ba; font-size: 12px; font-weight: 600; }
QLabel#pillPass {
    background: #12382b; color: #5eead4; border: 1px solid #2f855a;
    border-radius: 11px; padding: 3px 10px; font-weight: 600;
}
QLabel#pillFail {
    background: #421b21; color: #fca5a5; border: 1px solid #b91c1c;
    border-radius: 11px; padding: 3px 10px; font-weight: 600;
}
QLabel#pillIdle {
    background: #1a2533; color: #9eb0c2; border: 1px solid #304256;
    border-radius: 11px; padding: 3px 10px; font-weight: 600;
}
QPushButton#primarySignoff {
    background: #184a45; border-color: #4fdcc4; color: #ebfffc; font-weight: 600;
}
QPushButton#primarySignoff:hover { background: #21635c; }
QSplitter::handle { background: #202c3b; }
"""


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    timestamp_utc: str
    project_name: str
    verdict: str
    passed_count: int
    total_count: int
    worst_hard_margin: float | None
    is_best: bool
    scenarios: list[dict[str, Any]] = field(default_factory=list)


def find_repo_root(start: Path | None = None) -> Path:
    cursor = (start or Path(__file__)).resolve()
    if cursor.is_file():
        cursor = cursor.parent
    for parent in (cursor, *cursor.parents):
        if (parent / "user_config").is_dir() and (parent / "peripherals").is_dir():
            return parent
    return Path(__file__).resolve().parents[2]


def discover_watch_projects(repo_root: Path) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()

    def _maybe_add(path: Path) -> None:
        resolved = path.resolve()
        if resolved in seen or not resolved.is_dir():
            return
        if resolved.name.startswith(".") or resolved.name == "template_step_by_step":
            return
        has_marker = any(
            (resolved / name).exists()
            for name in ("sim_spec.json", "01_sim_config.json", "runs", "out")
        )
        if has_marker:
            seen.add(resolved)
            found.append(resolved)

    projects_root = repo_root / "user_config" / "projects"
    if projects_root.is_dir():
        # Prefer demo_buck_48v12v first for clean initial focus
        _maybe_add(projects_root / "demo_buck_48v12v")
        for child in sorted(projects_root.iterdir()):
            _maybe_add(child)

    topologies_root = repo_root / "topologies"
    if topologies_root.is_dir():
        for child in sorted(topologies_root.iterdir()):
            if child.name.endswith("_mna") or (child / "sim_spec.json").is_file():
                _maybe_add(child)

    return found


def _project_names_for_dir(project_dir: Path) -> set[str]:
    names = {project_dir.name}
    spec_path = project_dir / "sim_spec.json"
    if spec_path.is_file():
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            if isinstance(spec.get("project_name"), str) and spec["project_name"]:
                names.add(spec["project_name"])
        except ValueError:
            pass
    return names


def load_project_runs(project_dir: Path, repo_root: Path | None = None) -> list[RunRecord]:
    target_names = _project_names_for_dir(project_dir)
    ledger_files = [project_dir / "runs" / "ledger.jsonl"]
    if repo_root is not None:
        repo_ledger = repo_root / "runs" / "ledger.jsonl"
        if repo_ledger.resolve() != ledger_files[0].resolve():
            ledger_files.append(repo_ledger)

    records: list[RunRecord] = []
    seen_ids: set[str] = set()
    for ledger_path in ledger_files:
        if not ledger_path.is_file():
            continue
        for raw_line in ledger_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("project_name") not in target_names:
                continue
            run_id = str(row.get("run_id", ""))
            if not run_id or run_id in seen_ids:
                continue
            seen_ids.add(run_id)
            scenarios = list(row.get("scenarios", []))
            records.append(
                RunRecord(
                    run_id=run_id,
                    timestamp_utc=str(row.get("timestamp_utc", "")),
                    project_name=str(row.get("project_name", project_dir.name)),
                    verdict=str(row.get("verdict", "UNKNOWN")),
                    passed_count=int(row.get("passed_count", 0)),
                    total_count=int(row.get("total_count", len(scenarios))),
                    worst_hard_margin=row.get("worst_hard_margin"),
                    is_best=bool(row.get("is_best", False)),
                    scenarios=scenarios,
                )
            )
    records.reverse()
    return records


def margin_delta_text(current: RunRecord, previous: RunRecord | None) -> str:
    base = f"{current.verdict} {current.passed_count}/{current.total_count}"
    if current.worst_hard_margin is None:
        return base
    if previous is None or previous.worst_hard_margin is None:
        return f"{base} · 最差裕度 {current.worst_hard_margin:+.3g}"
    delta = current.worst_hard_margin - previous.worst_hard_margin
    return f"{base} · 裕度 {current.worst_hard_margin:+.3g} (Δ {delta:+.3g} vs 上一轮)"


def _existing_path(raw: str | None, *bases: Path) -> Path | None:
    if not raw:
        return None
    p = Path(raw)
    if p.is_file():
        return p.resolve()
    for base in bases:
        candidate = base / raw
        if candidate.is_file():
            return candidate.resolve()
    return None


def find_project_artifacts(
    project_dir: Path,
    run: RunRecord | None = None,
    scenario_id: str | None = None,
    *,
    repo_root: Path | None = None,
) -> dict[str, Path | None]:
    bases = [project_dir] + ([repo_root] if repo_root is not None else [])
    diag_path: Path | None = None
    wfs_path: Path | None = None
    bode_path: Path | None = None

    if run is not None and run.scenarios:
        chosen = next((s for s in run.scenarios if s.get("scenario_id") == scenario_id), run.scenarios[0])
        diag_path = _existing_path(chosen.get("diagnosis_path"), *bases)
        wfs_path = _existing_path(chosen.get("wfs_path"), *bases)
        bode_path = _existing_path(chosen.get("bode_csv_path"), *bases)
        if diag_path is not None and (wfs_path is None or bode_path is None):
            try:
                diag_obj = json.loads(diag_path.read_text(encoding="utf-8"))
                arts = diag_obj.get("artifacts", {})
                wfs_path = wfs_path or _existing_path(arts.get("wfs_path"), *bases)
                bode_path = bode_path or _existing_path(arts.get("bode_csv_path"), *bases)
            except ValueError:
                pass

    if diag_path is None:
        for root in (project_dir / "runs", project_dir / "out"):
            if root.is_dir():
                cands = sorted(root.rglob("diagnosis.json"), key=lambda x: x.stat().st_mtime, reverse=True)
                if cands:
                    diag_path = cands[0].resolve()
                    break

    if wfs_path is None:
        for root in (project_dir / "runs", project_dir / "out", project_dir):
            if root.is_dir():
                cands = sorted(root.rglob("*.wfs"), key=lambda x: x.stat().st_mtime, reverse=True)
                if cands:
                    wfs_path = cands[0].resolve()
                    break

    if bode_path is None:
        for root in (project_dir / "runs", project_dir / "out"):
            if root.is_dir():
                cands = sorted(root.rglob("*bode*.csv"), key=lambda x: x.stat().st_mtime, reverse=True)
                if not cands:
                    cands = sorted(root.rglob("*.csv"), key=lambda x: x.stat().st_mtime, reverse=True)
                if cands:
                    bode_path = cands[0].resolve()
                    break

    svg_path: Path | None = None
    for folder in (project_dir, project_dir / "out"):
        if folder.is_dir():
            svgs = sorted(folder.glob("*.svg"), key=lambda x: x.stat().st_mtime, reverse=True)
            if svgs:
                svg_path = svgs[0].resolve()
                break

    netlist_path: Path | None = None
    net_cands: list[Path] = []
    spec_file = project_dir / "sim_spec.json"
    if spec_file.is_file():
        try:
            spec_obj = json.loads(spec_file.read_text(encoding="utf-8"))
            runner = spec_obj.get("runner", {})
            cfg_rel = runner.get("config_path")
            if runner.get("kind") == "mna_demo" and cfg_rel:
                for base in (project_dir, *([repo_root] if repo_root is not None else [])):
                    net_cands.append(base / cfg_rel)
        except ValueError:
            pass
    net_cands.extend(sorted(project_dir.glob("*netlist*.json")))
    if repo_root is not None:
        stem = project_dir.name.replace("_mna", "")
        net_cands.extend([
            repo_root / "configs" / f"{project_dir.name}.json",
            repo_root / "configs" / f"{stem}_mna_netlist.json",
        ])
    netlist_path = next((p.resolve() for p in net_cands if p.is_file()), None)

    return {
        "diagnosis_path": diag_path,
        "wfs_path": wfs_path,
        "bode_csv_path": bode_path,
        "svg_path": svg_path,
        "netlist_path": netlist_path,
    }


FIRST_RUN_MCP_PROMPT = (
    "请通过本地 sim-ys MCP 工具执行以下纯本地闭环验证（不要编造任何数值）：\n"
    "1. 调用 sim_validate 检查 user_config/projects/demo_buck_48v12v；\n"
    "2. 调用 sim_run 运行 nominal_load_step 工况；\n"
    "3. 调用 sim_inspect_window 核查稳态区间（0.007~0.00705 s）的 vout_v、直通与死区时间；\n"
    "4. 调用 sim_pack_review 生成离线 HTML 验收报告，并列出实际调用的文件路径、关键指标与求解器健康状态。"
)


def build_mcp_snippets(repo_root: Path, python_exe: str | None = None) -> dict[str, str]:
    root = repo_root.resolve()
    venv_cli = root / (".venv/Scripts/sim-ys.exe" if os.name == "nt" else ".venv/bin/sim-ys")
    if python_exe is None and venv_cli.is_file():
        cmd = venv_cli.as_posix()
        args = ["mcp"]
        cwd_line = f"cwd = {json.dumps(root.as_posix(), ensure_ascii=False)}\n"
        env_obj = None
    else:
        cmd = (python_exe or sys.executable).replace("\\", "/")
        args = ["-m", "sim_ys.cli", "mcp"]
        cwd_line = f"cwd = {json.dumps(root.as_posix(), ensure_ascii=False)}\n"
        env_obj = {"PYTHONPATH": os.pathsep.join([root.as_posix(), (root / "python").as_posix(), (root / "scope").as_posix()])}

    claude_cmd = " ".join([
        "claude mcp add --transport stdio sim-ys --",
        shlex.quote(cmd),
        *(shlex.quote(a) for a in args),
    ])
    json_entry: dict[str, object] = {"command": cmd, "args": args, "cwd": root.as_posix()}
    if env_obj:
        json_entry["env"] = env_obj
    json_payload = json.dumps({"mcpServers": {"sim-ys": json_entry}}, indent=2, ensure_ascii=False)
    codex_lines = [
        "[mcp_servers.sim-ys]",
        f"command = {json.dumps(cmd, ensure_ascii=False)}",
        f"args = {json.dumps(args, ensure_ascii=False)}",
        cwd_line.rstrip(),
        "tool_timeout_sec = 900",
    ]
    return {
        "Claude Code": claude_cmd,
        "Codex (~/.codex/config.toml)": "\n".join(codex_lines),
        "Cursor (.cursor/mcp.json)": json_payload,
        "Antigravity (mcp_config.json)": json_payload,
    }


class McpConfigDialog(QtWidgets.QDialog):
    """Focused 4-client zero-API-key MCP setup popup for SIM_YS Companion."""

    def __init__(self, repo_root: Path, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._repo_root = repo_root
        self.setWindowTitle("连接你的 AI 助手（零 API Key · 100% 本地 sim-ys mcp）")
        self.resize(740, 460)

        layout = QtWidgets.QVBoxLayout(self)
        hint = QtWidgets.QLabel(
            "零 API Key · 100% 纯本地运行，不上传任何源码或网表。也可在终端执行 "
            "`sim-ys mcp doctor` 体检或 `sim-ys mcp install --client cursor --apply` 一键写入配置。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._tabs = QtWidgets.QTabWidget()
        for name, snippet in build_mcp_snippets(repo_root, sys.executable).items():
            tab = QtWidgets.QWidget()
            v = QtWidgets.QVBoxLayout(tab)
            txt = QtWidgets.QPlainTextEdit(snippet)
            txt.setReadOnly(True)
            copy_btn = QtWidgets.QPushButton(f"复制 {name} 配置")
            copy_btn.clicked.connect(lambda _c=False, s=snippet, n=name: self._copy(s, n))
            v.addWidget(txt, 1)
            v.addWidget(copy_btn, alignment=QtCore.Qt.AlignmentFlag.AlignRight)
            self._tabs.addTab(tab, name)
        layout.addWidget(self._tabs, 1)

        footer = QtWidgets.QHBoxLayout()
        self._status = QtWidgets.QLabel("就绪")
        prompt_btn = QtWidgets.QPushButton("复制首跑验证 Prompt")
        prompt_btn.clicked.connect(lambda: self._copy(FIRST_RUN_MCP_PROMPT, "首跑验证 Prompt"))
        test_btn = QtWidgets.QPushButton("验证 sim-ys mcp 连通性")
        test_btn.clicked.connect(self._verify_mcp)
        close_btn = QtWidgets.QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(self._status, 1)
        footer.addWidget(prompt_btn)
        footer.addWidget(test_btn)
        footer.addWidget(close_btn)
        layout.addLayout(footer)

    def _copy(self, text: str, name: str) -> None:
        QtWidgets.QApplication.clipboard().setText(text)
        self._status.setText(f"已复制 {name}")

    def _verify_mcp(self) -> None:
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                        "clientInfo": {"name": "companion", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        try:
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join([
                    str(self._repo_root),
                    str(self._repo_root / "python"),
                    str(self._repo_root / "scope"),
                ]),
            }
            proc = subprocess.run(
                [sys.executable, "-m", "sim_ys.cli", "mcp"],
                input="".join(json.dumps(m) + "\n" for m in messages),
                cwd=self._repo_root, env=env, capture_output=True, text=True, timeout=15, check=True,
            )
            replies = [json.loads(line) for line in proc.stdout.splitlines()]
            names = {t["name"] for t in replies[-1]["result"]["tools"]}
            self._status.setText(f"MCP_OK tools={len(names)}")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError) as exc:
            self._status.setText(f"连接失败 {exc}")



class CompanionWindow(QtWidgets.QMainWindow):
    """Minimalist 2-pane AI-First visual companion (zero code editor, zero IDE clutter)."""

    def __init__(
        self,
        project_dir: Path | None = None,
        *,
        repo_root: Path | None = None,
        cpu: bool = False,
    ) -> None:
        super().__init__()
        self.repo_root = find_repo_root(repo_root or Path(__file__))
        self.cpu = cpu
        self._runs: list[RunRecord] = []
        self._loaded_visual_stamp: tuple[str, tuple] | None = None
        self._pending_zoom: tuple[Path, float, float] | None = None
        self._watched_dirs: set[str] = set()
        self._svg_scale = 1.0
        self._active_netlist: Path | None = None
        self._projects = discover_watch_projects(self.repo_root)
        if project_dir is not None:
            resolved = Path(project_dir).resolve()
        elif self._projects:
            resolved = self._projects[0]
        else:
            resolved = self.repo_root
        self._project_dir = resolved

        self.setWindowTitle(f"SIM_YS AI 验收伴侣 · {self._project_dir.name}")
        self.resize(1380, 860)
        self.setStyleSheet(COMPANION_STYLE)

        self._watcher = QtCore.QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_fs_changed)
        self._debounce = QtCore.QTimer(self, interval=250, singleShot=True)
        self._debounce.timeout.connect(self._refresh_from_disk)
        self._zoom_timer = QtCore.QTimer(self, interval=90)
        self._zoom_timer.timeout.connect(self._poll_pending_zoom)

        self._build_ui()
        self.set_project(self._project_dir)

    def _build_ui(self) -> None:
        root = QtWidgets.QWidget(objectName="companionRoot")
        self.setCentralWidget(root)
        outer = QtWidgets.QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Slim top bar (4 controls only)
        top_frame = QtWidgets.QFrame(objectName="topBar")
        top_row = QtWidgets.QHBoxLayout(top_frame)
        top_row.setContentsMargins(10, 7, 10, 7)
        top_row.setSpacing(8)

        self._proj_combo = QtWidgets.QComboBox()
        for p in self._projects:
            self._proj_combo.addItem(p.name, str(p))
        if self._project_dir not in self._projects:
            self._proj_combo.addItem(self._project_dir.name, str(self._project_dir))
        self._proj_combo.currentIndexChanged.connect(self._on_project_combo)

        browse_btn = QtWidgets.QPushButton("浏览…")
        browse_btn.clicked.connect(self._browse_project)

        self._live_pill = QtWidgets.QLabel("● 监听中 · 等待 AI 运行")
        self._live_pill.setObjectName("pillIdle")

        self._view_wave_btn = QtWidgets.QPushButton("波形 / Bode")
        self._view_wave_btn.setCheckable(True)
        self._view_wave_btn.setChecked(True)
        self._view_svg_btn = QtWidgets.QPushButton("拓扑图")
        self._view_svg_btn.setCheckable(True)
        stage_group = QtWidgets.QButtonGroup(self)
        stage_group.setExclusive(True)
        stage_group.addButton(self._view_wave_btn, 0)
        stage_group.addButton(self._view_svg_btn, 1)
        stage_group.idClicked.connect(self._switch_stage)

        self._rail_toggle_btn = QtWidgets.QPushButton("收起验收栏")
        self._rail_toggle_btn.setCheckable(True)
        self._rail_toggle_btn.toggled.connect(self._toggle_rail)

        mcp_btn = QtWidgets.QPushButton("MCP 配置")
        mcp_btn.clicked.connect(self._open_mcp_dialog)

        top_row.addWidget(QtWidgets.QLabel("工程"))
        top_row.addWidget(self._proj_combo)
        top_row.addWidget(browse_btn)
        top_row.addSpacing(8)
        top_row.addWidget(self._live_pill)
        top_row.addStretch(1)
        top_row.addWidget(self._view_wave_btn)
        top_row.addWidget(self._view_svg_btn)
        top_row.addWidget(self._rail_toggle_btn)
        top_row.addWidget(mcp_btn)
        outer.addWidget(top_frame)

        # 2-pane splitter: Collapsible review rail | Pure visual stage
        self._splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)

        self._rail = QtWidgets.QFrame(objectName="reviewRail")
        self._rail.setMinimumWidth(280)
        self._rail.setMaximumWidth(400)
        rail_layout = QtWidgets.QVBoxLayout(self._rail)
        rail_layout.setContentsMargins(10, 10, 10, 10)
        rail_layout.setSpacing(8)

        rail_layout.addWidget(QtWidgets.QLabel("AI 迭代轮次", objectName="railHeading"))
        self._run_combo = QtWidgets.QComboBox()
        self._run_combo.currentIndexChanged.connect(self._on_run_selected)
        rail_layout.addWidget(self._run_combo)

        self._delta_label = QtWidgets.QLabel("尚未发现 ledger.jsonl 迭代记录")
        self._delta_label.setWordWrap(True)
        rail_layout.addWidget(self._delta_label)

        rail_layout.addWidget(QtWidgets.QLabel("工况切换", objectName="railHeading"))
        self._scenario_combo = QtWidgets.QComboBox()
        self._scenario_combo.currentIndexChanged.connect(self._on_scenario_selected)
        rail_layout.addWidget(self._scenario_combo)

        self._trust_label = QtWidgets.QLabel("Solver: -")
        self._trust_label.setWordWrap(True)
        rail_layout.addWidget(self._trust_label)

        rail_layout.addWidget(QtWidgets.QLabel("验收红线", objectName="railHeading"))
        self._assertions_list = QtWidgets.QListWidget()
        self._assertions_list.setMaximumHeight(210)
        rail_layout.addWidget(self._assertions_list)

        rail_layout.addWidget(QtWidgets.QLabel("异常时间窗 & 事件链（单击定位波形）", objectName="railHeading"))
        self._events_list = QtWidgets.QListWidget()
        self._events_list.itemClicked.connect(self._on_event_clicked)
        self._events_list.itemActivated.connect(self._on_event_clicked)
        rail_layout.addWidget(self._events_list, 1)

        self._signoff_btn = QtWidgets.QPushButton("导出签核 HTML")
        self._signoff_btn.setObjectName("primarySignoff")
        self._signoff_btn.clicked.connect(self._export_signoff_html)
        rail_layout.addWidget(self._signoff_btn)

        # Right main visual stage: ONLY Waveform/Bode Scope or Read-Only SVG Topology
        self._stage = QtWidgets.QStackedWidget()

        self._scope = Scope(Store({}), use_gl=not self.cpu, restore_previous=False)
        self._scope.setWindowFlags(QtCore.Qt.WindowType.Widget)
        self._scope.menuBar().hide()
        self._stage.addWidget(self._scope)

        svg_page = QtWidgets.QWidget()
        svg_v = QtWidgets.QVBoxLayout(svg_page)
        svg_v.setContentsMargins(8, 8, 8, 8)
        svg_v.setSpacing(6)
        svg_bar = QtWidgets.QHBoxLayout()
        self._svg_caption = QtWidgets.QLabel("拓扑图预览")
        self._gen_svg_btn = QtWidgets.QPushButton("从 MNA 网表渲染拓扑图")
        self._gen_svg_btn.clicked.connect(self._render_mna_svg)
        zi = QtWidgets.QPushButton("放大")
        zo = QtWidgets.QPushButton("缩小")
        zr = QtWidgets.QPushButton("1:1")
        zi.clicked.connect(lambda: self._scale_svg(self._svg_scale * 1.25))
        zo.clicked.connect(lambda: self._scale_svg(self._svg_scale / 1.25))
        zr.clicked.connect(lambda: self._scale_svg(1.0))
        svg_bar.addWidget(self._svg_caption, 1)
        svg_bar.addWidget(self._gen_svg_btn)
        svg_bar.addWidget(zi)
        svg_bar.addWidget(zo)
        svg_bar.addWidget(zr)
        svg_v.addLayout(svg_bar)

        self._svg_widget = QtSvgWidgets.QSvgWidget()
        svg_scroll = QtWidgets.QScrollArea()
        svg_scroll.setWidgetResizable(False)
        svg_scroll.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        svg_scroll.setWidget(self._svg_widget)
        svg_v.addWidget(svg_scroll, 1)
        self._stage.addWidget(svg_page)

        self._splitter.addWidget(self._rail)
        self._splitter.addWidget(self._stage)
        self._splitter.setSizes([315, 1060])
        outer.addWidget(self._splitter, 1)

        self.statusBar().showMessage("正在监听 AI 仿真目录；通过 sim-ys-mcp 运行后将自动刷新")

    # ------------------------------------------------------------------
    # Project & Live Watch
    # ------------------------------------------------------------------

    def set_project(self, project_dir: Path) -> None:
        self._project_dir = project_dir.resolve()
        self._loaded_visual_stamp = None
        self.setWindowTitle(f"SIM_YS AI 验收伴侣 · {self._project_dir.name}")
        idx = self._proj_combo.findData(str(self._project_dir))
        if idx < 0:
            self._proj_combo.addItem(self._project_dir.name, str(self._project_dir))
            idx = self._proj_combo.count() - 1
        self._proj_combo.blockSignals(True)
        self._proj_combo.setCurrentIndex(idx)
        self._proj_combo.blockSignals(False)

        self._scope.show_directory(self._project_dir / "out" if (self._project_dir / "out").is_dir() else self._project_dir)
        self._refresh_from_disk()
        self._rearm_watchers()

    def _rearm_watchers(self) -> None:
        if self._watched_dirs:
            self._watcher.removePaths(sorted(self._watched_dirs))
            self._watched_dirs.clear()
        candidates = [
            self._project_dir,
            self._project_dir / "runs",
            self._project_dir / "out",
            self.repo_root / "runs",
        ]
        if self._runs:
            latest_run_dir = self._project_dir / "runs" / self._runs[0].run_id
            candidates.append(latest_run_dir)
        for cand in candidates:
            if cand.is_dir():
                text = str(cand)
                if self._watcher.addPath(text):
                    self._watched_dirs.add(text)

    def _on_fs_changed(self, _path: str) -> None:
        self._debounce.start()

    def _refresh_from_disk(self) -> None:
        prev_run_id = self._run_combo.currentData()
        prev_scenario = self._scenario_combo.currentData()
        self._runs = load_project_runs(self._project_dir, repo_root=self.repo_root)

        self._run_combo.blockSignals(True)
        try:
            self._run_combo.clear()
            for i, run in enumerate(self._runs):
                rank = len(self._runs) - i
                star = "★ " if run.is_best else ""
                self._run_combo.addItem(
                    f"#{rank} {star}{run.verdict} ({run.passed_count}/{run.total_count}) · {run.run_id[:14]}",
                    run.run_id,
                )
            if prev_run_id:
                keep = self._run_combo.findData(prev_run_id)
                if keep >= 0 and prev_run_id == self._runs[0].run_id:
                    self._run_combo.setCurrentIndex(keep)
                elif self._runs:
                    self._run_combo.setCurrentIndex(0)
        finally:
            self._run_combo.blockSignals(False)

        self._populate_selected_run(preferred_scenario=prev_scenario)
        self._rearm_watchers()

    def _selected_run_index(self) -> int:
        idx = self._run_combo.currentIndex()
        return idx if 0 <= idx < len(self._runs) else -1

    def _populate_selected_run(self, *, preferred_scenario: str | None = None) -> None:
        idx = self._selected_run_index()
        run = self._runs[idx] if idx >= 0 else None
        prev_run = self._runs[idx + 1] if idx >= 0 and idx + 1 < len(self._runs) else None

        if run is None:
            self._update_pill("● 监听中 · 等待 AI 运行", "pillIdle")
            self._delta_label.setText("尚未记录迭代；在 AI 客户端调用 sim_run_matrix 后自动显示。")
        else:
            pill_style = "pillPass" if run.verdict == "PASS" else "pillFail"
            self._update_pill(f"● 监听中 · {run.verdict} {run.passed_count}/{run.total_count}", pill_style)
            self._delta_label.setText(margin_delta_text(run, prev_run))

        self._scenario_combo.blockSignals(True)
        try:
            self._scenario_combo.clear()
            if run and run.scenarios:
                for sc in run.scenarios:
                    sid = str(sc.get("scenario_id", "-"))
                    self._scenario_combo.addItem(f"[{sc.get('verdict', '-')}] {sid}", sid)
                if preferred_scenario:
                    pos = self._scenario_combo.findData(preferred_scenario)
                    if pos >= 0:
                        self._scenario_combo.setCurrentIndex(pos)
            else:
                self._scenario_combo.addItem("最新产物", "")
        finally:
            self._scenario_combo.blockSignals(False)

        self._load_active_scenario_view()

    def _on_project_combo(self, index: int) -> None:
        raw = self._proj_combo.itemData(index)
        if raw and Path(raw).resolve() != self._project_dir:
            self.set_project(Path(raw))

    def _browse_project(self) -> None:
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "选择工程目录", str(self._project_dir))
        if chosen:
            self.set_project(Path(chosen))

    def _on_run_selected(self, _index: int) -> None:
        self._populate_selected_run()

    def _on_scenario_selected(self, _index: int) -> None:
        self._load_active_scenario_view()

    def _load_active_scenario_view(self) -> None:
        idx = self._selected_run_index()
        run = self._runs[idx] if idx >= 0 else None
        scenario_id = self._scenario_combo.currentData() or None
        arts = find_project_artifacts(
            self._project_dir,
            run,
            scenario_id,
            repo_root=self.repo_root,
        )

        self._render_diagnosis(arts["diagnosis_path"])
        self._active_netlist = arts["netlist_path"]
        self._gen_svg_btn.setEnabled(self._active_netlist is not None)
        if arts["svg_path"] is not None:
            self._load_svg(arts["svg_path"])
        else:
            self._svg_widget.load(b"")
            self._svg_caption.setText(
                f"可从 {self._active_netlist.name} 生成 SVG 拓扑图" if self._active_netlist else "当前工程暂无拓扑 SVG"
            )

        # Prefer Bode CSV for FRA-only scenario when available, else load .wfs waveform
        visual: Path | None = arts["wfs_path"]
        if arts["bode_csv_path"] is not None and scenario_id and "fra" in str(scenario_id).lower():
            visual = arts["bode_csv_path"]
        elif visual is None:
            visual = arts["bode_csv_path"]

        if visual is not None and visual.is_file():
            generation = Store.stamp(visual)
            stamp = (str(visual), generation)
            if generation is not None and stamp != self._loaded_visual_stamp:
                self._loaded_visual_stamp = stamp
                self._scope.open_document(visual)
                self.statusBar().showMessage(f"已同步最新结果: {visual.name}", 5000)

    def _render_diagnosis(self, diag_path: Path | None) -> None:
        self._assertions_list.clear()
        self._events_list.clear()
        if diag_path is None or not diag_path.is_file():
            self._trust_label.setText("Solver: 暂无 diagnosis.json")
            return
        try:
            diag = json.loads(diag_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            self._trust_label.setText(f"诊断解析失败: {exc}")
            return

        trust = diag.get("solver_trust", {})
        parts = [
            f"Solver={trust.get('status', '-')}",
            f"直通={trust.get('shoot_through_samples', 0)}",
            f"过载={trust.get('isr_overruns', 0)}",
        ]
        if "energy_residual_pct" in trust:
            parts.append(f"能量残差={trust['energy_residual_pct']:.3g}%")
        if "zeno_events" in trust:
            parts.append(f"Zeno={trust['zeno_events']}")
        eye = diag.get("physics_eye")
        if isinstance(eye, dict):
            mode = eye.get("conduction_mode")
            if mode and mode != "UNKNOWN":
                parts.append(f"模式={mode}")
            if eye.get("findings"):
                parts.append("[" + ", ".join(str(x) for x in eye["findings"]) + "]")
        self._trust_label.setText(" · ".join(parts))

        for item in diag.get("assertions", []):
            passed = bool(item.get("passed"))
            icon = "✓" if passed else "✗"
            li = QtWidgets.QListWidgetItem(
                f"{icon} {item.get('id')}: {item.get('measured')} / {item.get('target')} (margin={item.get('margin')})"
            )
            li.setForeground(QtGui.QColor("#5eead4" if passed else "#fca5a5"))
            self._assertions_list.addItem(li)

        wfs_obj = _existing_path(
            diag.get("artifacts", {}).get("wfs_path"),
            self._project_dir,
            self.repo_root,
        )
        wfs_str = str(wfs_obj) if wfs_obj else ""
        for win in diag.get("suggested_zoom_windows", []):
            t0 = float(win.get("t_start_s", 0.0))
            t1 = float(win.get("t_stop_s", 0.0))
            li = QtWidgets.QListWidgetItem(f"🔍 {t0 * 1000:.3f}–{t1 * 1000:.3f} ms · {win.get('reason', '')}")
            li.setData(QtCore.Qt.ItemDataRole.UserRole, (wfs_str, t0, t1))
            li.setForeground(QtGui.QColor("#73afff"))
            self._events_list.addItem(li)

        for ev in diag.get("first_failure_timeline", []):
            t_ev = float(ev.get("t_s", 0.0))
            t0 = max(0.0, t_ev - 50e-6)
            t1 = t_ev + 50e-6
            li = QtWidgets.QListWidgetItem(
                f"⚡ t={t_ev * 1000:.3f} ms [{ev.get('source', '')}] {ev.get('event', '')}: {ev.get('detail', '')}"
            )
            li.setData(QtCore.Qt.ItemDataRole.UserRole, (wfs_str, t0, t1))
            self._events_list.addItem(li)

    # ------------------------------------------------------------------
    # Interactive Review Actions
    # ------------------------------------------------------------------

    def _on_event_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        payload = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not payload:
            return
        wfs_path, t0, t1 = payload
        if wfs_path and t1 > t0:
            self.jump_to_window(wfs_path, t0, t1)

    def jump_to_window(self, wfs_path: str, t_start_s: float, t_stop_s: float) -> None:
        target = Path(wfs_path)
        if not target.is_file():
            self.statusBar().showMessage(f"未找到波形文件: {target}", 4000)
            return
        self._switch_stage(0)
        if self._scope.capture is not None and self._scope.watched_file == target:
            self._apply_zoom(t_start_s, t_stop_s)
            return
        self._pending_zoom = (target, t_start_s, t_stop_s)
        self._scope.open_document(target)
        self._zoom_timer.start()

    def _poll_pending_zoom(self) -> None:
        if self._pending_zoom is None:
            self._zoom_timer.stop()
            return
        target, t0, t1 = self._pending_zoom
        if self._scope.capture is not None and not self._scope.busy and self._scope.watched_file == target:
            self._pending_zoom = None
            self._zoom_timer.stop()
            self._apply_zoom(t0, t1)

    def _apply_zoom(self, t_start_s: float, t_stop_s: float) -> None:
        if self._scope.capture is None:
            return
        lo = max(self._scope.capture.lower, t_start_s) * 1000.0
        hi = min(self._scope.capture.upper, t_stop_s) * 1000.0
        if hi > lo:
            self._scope.set_range(lo, hi)
            self._scope.refresh_zoom()
            self.statusBar().showMessage(f"已缩放至 {lo:.3f}–{hi:.3f} ms", 4000)

    def _switch_stage(self, page_index: int) -> None:
        self._stage.setCurrentIndex(page_index)
        self._view_wave_btn.setChecked(page_index == 0)
        self._view_svg_btn.setChecked(page_index == 1)

    def _toggle_rail(self, collapsed: bool) -> None:
        self._rail.setVisible(not collapsed)
        self._rail_toggle_btn.setText("展开验收栏" if collapsed else "收起验收栏")

    def _load_svg(self, path: Path) -> None:
        self._svg_widget.load(str(path))
        self._scale_svg(1.0)
        self._svg_caption.setText(f"拓扑图: {path.name}")

    def _scale_svg(self, scale: float) -> None:
        self._svg_scale = max(0.25, min(4.0, scale))
        renderer = self._svg_widget.renderer()
        if renderer is not None and renderer.isValid():
            base = renderer.defaultSize()
            if not base.isEmpty():
                self._svg_widget.resize(int(base.width() * self._svg_scale), int(base.height() * self._svg_scale))

    def _render_mna_svg(self) -> None:
        if self._active_netlist is None:
            return
        out_dir = self._project_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_svg = out_dir / f"{self._active_netlist.stem}.svg"
        proc = subprocess.run(
            [
                sys.executable,
                str(self.repo_root / "tools" / "render_mna_svg.py"),
                str(self._active_netlist),
                "--out",
                str(out_svg),
            ],
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode == 0 and out_svg.is_file():
            self._load_svg(out_svg)
            self._switch_stage(1)
        else:
            err = proc.stderr.strip() or f"exit={proc.returncode}"
            self._svg_caption.setText(f"生成 SVG 失败: {err}")
            self.statusBar().showMessage(f"生成 SVG 失败: {err}", 5000)

    def _export_signoff_html(self) -> None:
        out_html = self._project_dir / "out" / f"{self._project_dir.name}_signoff.html"
        out_html.parent.mkdir(parents=True, exist_ok=True)
        run_target = self._project_dir / "runs"
        idx = self._selected_run_index()
        if self._runs and idx >= 0:
            candidate = self._project_dir / "runs" / self._runs[idx].run_id
            if candidate.is_dir():
                run_target = candidate
        if not run_target.exists():
            self.statusBar().showMessage("暂无可导出的 runs/ 目录，请先运行一次 sim_run_matrix", 5000)
            return
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from mcp.sim_ys_mcp.tools_impl import sim_pack_review; "
                "res = sim_pack_review(sys.argv[1], out_html=sys.argv[2]); "
                "print(res.get('report_html_path', ''))",
                str(run_target),
                str(out_html),
            ],
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and out_html.is_file():
            self.statusBar().showMessage(f"已导出签核报告: {out_html}", 6000)
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(out_html)))
        else:
            self.statusBar().showMessage(f"导出失败: {proc.stderr.strip()}", 5000)

    def _open_mcp_dialog(self) -> None:
        dlg = McpConfigDialog(self.repo_root, self)
        dlg.exec()

    def _update_pill(self, text: str, obj_name: str) -> None:
        self._live_pill.setText(text)
        self._live_pill.setObjectName(obj_name)
        self._live_pill.style().polish(self._live_pill)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._debounce.stop()
        self._zoom_timer.stop()
        if self._watched_dirs:
            self._watcher.removePaths(sorted(self._watched_dirs))
            self._watched_dirs.clear()
        self._scope.close()
        super().closeEvent(event)


def launch_companion(
    project_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
    cpu: bool = False,
) -> int:
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = ScopeApplication(sys.argv[:1])
    app.setApplicationName("SIM_YS AI Companion")
    pg.setConfigOptions(foreground="#b9cadb", antialias=True)
    win = CompanionWindow(project_dir=project_dir, repo_root=repo_root, cpu=cpu)
    win.show()
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch SIM_YS AI-First Visual Companion.")
    parser.add_argument("project_dir", nargs="?", type=Path, help="Project directory to watch.")
    parser.add_argument("--cpu", action="store_true", help="Disable OpenGL in embedded Scope.")
    args = parser.parse_args(argv)
    return launch_companion(project_dir=args.project_dir, cpu=args.cpu)


if __name__ == "__main__":
    raise SystemExit(main())
