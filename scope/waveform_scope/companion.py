"""SIM_YS AI-First Visual Companion (Route A: De-IDE waveform, Bode, topology & sign-off viewer)."""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
import shlex
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import uuid4

from PySide6 import QtCore, QtGui, QtSvgWidgets, QtWidgets
import pyqtgraph as pg

from .research_center import ResearchCenterWidget
from .scope_data import Store
from .scope_desktop import STYLE as SCOPE_STYLE, Scope, ScopeApplication


class VirtualLabWorker(QtCore.QThread):
    """Runs counterfactual ablation or time-travel forks off the Qt UI thread."""

    finished_result = QtCore.Signal(str, object)
    failed_result = QtCore.Signal(str, str)

    def __init__(self, mode: str, kwargs: dict[str, Any], parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._mode = mode
        self._kwargs = dict(kwargs)

    def run(self) -> None:
        try:
            root = Path(__file__).resolve().parents[2]
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            if self._mode == "counterfactual":
                from tools.counterfactual_lab import run_counterfactual_ablation
                res = run_counterfactual_ablation(**self._kwargs)
            elif self._mode == "time_travel":
                from tools.time_travel import fork_from_time
                res = fork_from_time(**self._kwargs)
            else:
                raise ValueError(f"Unknown VirtualLabWorker mode: {self._mode}")
            self.finished_result.emit(self._mode, res)
        except Exception as exc:
            self.failed_result.emit(self._mode, str(exc))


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


EVIDENCE_SCHEMA = 1
EVIDENCE_FILENAME = "studio_evidence.json"
EVIDENCE_TRACKS = ("vout_v", "il_a", "pwm_h", "pwm_l")
LOAD_PARAM_KEYS = ("plant.r_load_init_ohm", "plant.r_load_step_ohm")
_FALLBACK_APP = None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def spec_candidates(project_dir: Path) -> list[Path]:
    primary = project_dir / "sim_spec.json"
    found = [primary] if primary.is_file() else []
    for path in sorted(project_dir.glob("sim_spec*.json")):
        if path.is_file() and path not in found:
            found.append(path)
    return found


def project_config_for_spec(project_dir: Path, repo_root: Path, spec: dict) -> Path | None:
    raw = (spec.get("runner") or {}).get("config_path")
    candidates: list[Path] = []
    if isinstance(raw, str) and raw:
        candidate = Path(raw)
        if candidate.is_absolute():
            candidates.append(candidate)
        else:
            candidates.append(project_dir / candidate.name)
            candidates.append(repo_root / candidate)
    candidates.append(project_dir / "01_sim_config.json")
    return next((path for path in candidates if path.is_file()), None)


def tunable_bounds(spec: dict, path_name: str) -> tuple[float, float, str] | None:
    for item in spec.get("tunable_surface", []):
        if item.get("path") == path_name:
            low, high = item.get("min"), item.get("max")
            if isinstance(low, (int, float)) and isinstance(high, (int, float)):
                return float(low), float(high), str(item.get("unit", ""))
    return None


def effective_spec_for_run(spec: dict, scenario_id: str, load_overrides: dict) -> dict:
    effective = deepcopy(spec)
    scenario = next((item for item in effective.get("scenarios", [])
                     if item.get("id") == scenario_id), None)
    if scenario is None:
        raise ValueError(f"未知工况: {scenario_id}")
    overrides = scenario.setdefault("overrides", {})
    for path_name, value in load_overrides.items():
        node = overrides
        parts = path_name.split(".")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
    return effective


def resolve_artifact(raw: str | None, project_dir: Path, repo_root: Path) -> Path | None:
    if not raw:
        return None
    path = Path(raw)
    if path.is_file():
        return path.resolve()
    for base in (project_dir, repo_root):
        candidate = base / raw
        if candidate.is_file():
            return candidate.resolve()
    return None


def execution_failure_reason(diag_path: Path | None, wfs_path: Path | None) -> str:
    if diag_path is None or not diag_path.is_file():
        return ""
    try:
        diag = json.loads(diag_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"诊断无法读取: {exc}"
    if diag.get("verdict") != "FAIL_SOLVER":
        return ""
    notes = str(diag.get("solver_trust", {}).get("notes", ""))
    if "Runner build failed" in notes or "Runner or analysis failed" in notes:
        return notes
    if wfs_path is None or not wfs_path.is_file():
        return notes or "缺少波形文件"
    return ""


def run_studio_scenario(spec_path: Path, scenario_id: str, out_dir: Path, ledger: Path,
                        run_id: str) -> dict:
    """Run one scenario via the existing matrix CLI and return its summary."""
    root = Path(__file__).resolve().parents[2]
    command = [
        sys.executable, str(root / "tools" / "run_matrix.py"),
        "--spec", str(spec_path), "--scenarios", str(scenario_id), "--workers", "1",
        "--out-dir", str(out_dir), "--ledger", str(ledger), "--run-id", str(run_id), "--json",
    ]
    proc = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=900)
    summary_path = Path(out_dir) / "matrix_summary.json"
    if proc.returncode not in (0, 1) or not summary_path.is_file():
        detail = proc.stderr.strip() or proc.stdout.strip() or f"run_matrix exit {proc.returncode}"
        raise RuntimeError(detail)
    return json.loads(summary_path.read_text(encoding="utf-8"))


class StudioRunWorker(QtCore.QThread):
    """Run one scenario off the Qt main thread using the existing matrix runner."""

    result_ready = QtCore.Signal(str, object)
    failed = QtCore.Signal(str, str)

    def __init__(self, request_id: str, runner, spec_path: Path, scenario_id: str,
                 out_dir: Path, ledger: Path, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self._runner = runner
        self._spec_path = spec_path
        self._scenario_id = scenario_id
        self._out_dir = out_dir
        self._ledger = ledger

    def run(self) -> None:
        try:
            summary = self._runner(self._spec_path, self._scenario_id, self._out_dir,
                                   self._ledger, self.request_id)
        except Exception as exc:  # noqa: BLE001 - surfaced to the operator
            self.failed.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        else:
            self.result_ready.emit(self.request_id, summary)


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
        run_callable=None,
    ) -> None:
        global _FALLBACK_APP
        if QtWidgets.QApplication.instance() is None:
            _FALLBACK_APP = ScopeApplication(sys.argv[:1])
        super().__init__()
        self.repo_root = find_repo_root(repo_root or Path(__file__))
        self.cpu = cpu
        self._runs: list[RunRecord] = []
        self._loaded_visual_stamp: tuple[str, tuple] | None = None
        self._pending_zoom: tuple[Path, float, float] | None = None
        self._pending_signal_zoom: tuple[Path, float, float, str | None] | None = None
        self._pending_tracks_path: Path | None = None
        self._pending_evidence_action: dict[str, Any] | None = None
        self._watched_dirs: set[str] = set()
        self._svg_scale = 1.0
        self._active_netlist: Path | None = None
        self._projects = discover_watch_projects(self.repo_root)
        self._run_callable = run_callable or run_studio_scenario
        self._follow_latest = True
        self._pinned_evidence: dict[str, Any] | None = None
        self._evidence_resolved = False
        self._frozen_run_id: str | None = None
        self._spec_paths: list[Path] = []
        self._current_spec_path: Path | None = None
        self._current_spec: dict[str, Any] | None = None
        self._active_request_id: str | None = None
        self._stale_request_ids: set[str] = set()
        self._run_thread: StudioRunWorker | None = None
        self._last_execution_failure = ""
        self._current_diagnosis_path: Path | None = None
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
        self._view_lab_btn = QtWidgets.QPushButton("10X 虚拟实验室 / 研究中心")
        self._view_lab_btn.setCheckable(True)
        stage_group.addButton(self._view_wave_btn, 0)
        stage_group.addButton(self._view_svg_btn, 1)
        stage_group.addButton(self._view_lab_btn, 2)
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
        top_row.addWidget(self._view_lab_btn)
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

        rail_layout.addWidget(QtWidgets.QLabel("规格与本地运行", objectName="railHeading"))
        self._spec_combo = QtWidgets.QComboBox()
        self._spec_combo.currentIndexChanged.connect(self._on_spec_selected)
        rail_layout.addWidget(self._spec_combo)
        self._spec_version_label = QtWidgets.QLabel("规格: -")
        self._spec_version_label.setWordWrap(True)
        rail_layout.addWidget(self._spec_version_label)
        self._run_scenario_combo = QtWidgets.QComboBox()
        rail_layout.addWidget(self._run_scenario_combo)
        load_row = QtWidgets.QHBoxLayout()
        load_row.addWidget(QtWidgets.QLabel("初始/阶跃 Ω"))
        self._load_init_spin = QtWidgets.QDoubleSpinBox()
        self._load_init_spin.setDecimals(3)
        self._load_init_spin.setSingleStep(0.05)
        self._load_init_spin.setKeyboardTracking(False)
        self._load_step_spin = QtWidgets.QDoubleSpinBox()
        self._load_step_spin.setDecimals(3)
        self._load_step_spin.setSingleStep(0.05)
        self._load_step_spin.setKeyboardTracking(False)
        load_row.addWidget(self._load_init_spin)
        load_row.addWidget(self._load_step_spin)
        rail_layout.addLayout(load_row)
        self._run_btn = QtWidgets.QPushButton("运行所选工况")
        self._run_btn.clicked.connect(self._start_selected_run)
        rail_layout.addWidget(self._run_btn)
        self._run_status_label = QtWidgets.QLabel("本地运行: 就绪")
        self._run_status_label.setWordWrap(True)
        rail_layout.addWidget(self._run_status_label)

        self._verdict_label = QtWidgets.QLabel("规格判定: -")
        self._verdict_label.setWordWrap(True)
        rail_layout.addWidget(self._verdict_label)
        self._trust_label = QtWidgets.QLabel("Solver: -")
        self._trust_label.setWordWrap(True)
        rail_layout.addWidget(self._trust_label)
        self._convergence_label = QtWidgets.QLabel("收敛复验: UNKNOWN")
        self._convergence_label.setWordWrap(True)
        rail_layout.addWidget(self._convergence_label)

        rail_layout.addWidget(QtWidgets.QLabel("验收红线", objectName="railHeading"))
        self._assertions_list = QtWidgets.QListWidget()
        self._assertions_list.setMaximumHeight(210)
        self._assertions_list.itemClicked.connect(self._on_assertion_clicked)
        rail_layout.addWidget(self._assertions_list)

        rail_layout.addWidget(QtWidgets.QLabel("异常时间窗 & 事件链（单击定位波形）", objectName="railHeading"))
        self._events_list = QtWidgets.QListWidget()
        self._events_list.itemClicked.connect(self._on_event_clicked)
        self._events_list.itemActivated.connect(self._on_event_clicked)
        rail_layout.addWidget(self._events_list, 1)

        evidence_row = QtWidgets.QHBoxLayout()
        self._save_evidence_btn = QtWidgets.QPushButton("保存当前证据")
        self._save_evidence_btn.clicked.connect(self.save_current_evidence)
        self._follow_btn = QtWidgets.QCheckBox("跟随最新结果")
        self._follow_btn.setChecked(True)
        self._follow_btn.toggled.connect(self._on_follow_toggled)
        self._relocate_evidence_btn = QtWidgets.QPushButton("重新定位证据…")
        self._relocate_evidence_btn.clicked.connect(self._prompt_relocate_evidence)
        self._relocate_evidence_btn.setEnabled(False)
        evidence_row.addWidget(self._save_evidence_btn)
        evidence_row.addWidget(self._follow_btn)
        rail_layout.addLayout(evidence_row)
        rail_layout.addWidget(self._relocate_evidence_btn)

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

        lab_page = QtWidgets.QWidget(objectName="virtualLabPage")
        lab_v = QtWidgets.QVBoxLayout(lab_page)
        lab_v.setContentsMargins(10, 10, 10, 10)
        lab_v.setSpacing(8)
        lab_hdr = QtWidgets.QHBoxLayout()
        lab_hdr.addWidget(QtWidgets.QLabel("反事实因果实验 (Counterfactual Scope) · 单击行叠加波形对比", objectName="railHeading"))
        lab_hdr.addStretch(1)
        self._cf_run_btn = QtWidgets.QPushButton("运行反事实消融")
        self._cf_run_btn.clicked.connect(lambda: self._on_counterfactual_requested("vout_v", 0.005, 0.0065))
        lab_hdr.addWidget(self._cf_run_btn)
        lab_v.addLayout(lab_hdr)

        self._cf_table = QtWidgets.QTableWidget(0, 4)
        self._cf_table.setHorizontalHeaderLabels(["因素", "指标变化", "Δ%", "协同交互"])
        self._cf_table.horizontalHeader().setStretchLastSection(True)
        self._cf_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self._cf_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self._cf_table.cellClicked.connect(self._on_cf_row_clicked)
        self._cf_table.setMaximumHeight(220)
        lab_v.addWidget(self._cf_table)

        self._lab_status_label = QtWidgets.QLabel("10X 虚拟实验室: 就绪（在波形右键菜单选择“反事实因果实验”或“时间旅行分叉”）")
        self._lab_status_label.setWordWrap(True)
        lab_v.addWidget(self._lab_status_label)

        self._research_center = ResearchCenterWidget()
        self._research_center.overlayRequested.connect(self._on_rc_overlay_requested)
        lab_v.addWidget(self._research_center, 1)
        self._stage.addWidget(lab_page)

        self._cf_rows_data: list[dict[str, Any]] = []
        self._cf_target_signal = "vout_v"
        self._lab_worker: VirtualLabWorker | None = None
        self._scope.counterfactualRequested.connect(self._on_counterfactual_requested)
        self._scope.timeTravelForkRequested.connect(self._on_time_travel_fork_requested)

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
        self._pending_zoom = None
        self._pending_signal_zoom = None
        self._pending_tracks_path = None
        self._pending_evidence_action = None
        self._last_execution_failure = ""
        self._current_diagnosis_path = None
        self.setWindowTitle(f"SIM_YS 工程工作区 · {self._project_dir.name}")
        idx = self._proj_combo.findData(str(self._project_dir))
        if idx < 0:
            self._proj_combo.addItem(self._project_dir.name, str(self._project_dir))
            idx = self._proj_combo.count() - 1
        self._proj_combo.blockSignals(True)
        self._proj_combo.setCurrentIndex(idx)
        self._proj_combo.blockSignals(False)

        self._pinned_evidence = self._read_evidence_file()
        self._evidence_resolved = self._pinned_evidence is None
        self._follow_latest = self._pinned_evidence is None
        self._frozen_run_id = (self._pinned_evidence or {}).get("run_id")
        self._sync_follow_button()
        self._scope.clear_document()
        self._scope.show_directory(self._project_dir / "out" if (self._project_dir / "out").is_dir() else self._project_dir)
        self._load_specs()
        self._refresh_from_disk()
        if self._pinned_evidence is not None:
            self.restore_saved_evidence()
        self._rearm_watchers()

    def _sync_follow_button(self) -> None:
        self._follow_btn.blockSignals(True)
        self._follow_btn.setChecked(self._follow_latest)
        self._follow_btn.blockSignals(False)

    def _read_evidence_file(self) -> dict[str, Any] | None:
        path = self._project_dir / "runs" / EVIDENCE_FILENAME
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("schema") != EVIDENCE_SCHEMA:
            return None
        if not isinstance(data.get("wfs_sha256"), str) or not isinstance(data.get("run_id"), str):
            return None
        return data

    def _load_specs(self) -> None:
        self._spec_paths = spec_candidates(self._project_dir)
        self._spec_combo.blockSignals(True)
        try:
            self._spec_combo.clear()
            for path in self._spec_paths:
                self._spec_combo.addItem(path.name, str(path))
        finally:
            self._spec_combo.blockSignals(False)
        enabled = bool(self._spec_paths)
        self._run_btn.setEnabled(enabled)
        if enabled:
            self._spec_combo.setCurrentIndex(0)
            self._on_spec_selected(0)
        else:
            self._current_spec_path = None
            self._current_spec = None
            self._spec_version_label.setText("规格: 未找到 sim_spec*.json")
            self._run_scenario_combo.clear()

    def _on_spec_selected(self, _index: int) -> None:
        raw = self._spec_combo.currentData()
        self._current_spec_path = Path(raw) if raw else None
        self._current_spec = None
        self._run_scenario_combo.clear()
        if self._current_spec_path is None or not self._current_spec_path.is_file():
            self._spec_version_label.setText("规格: -")
            return
        try:
            spec = json.loads(self._current_spec_path.read_text(encoding="utf-8"))
            digest = file_sha256(self._current_spec_path)
            self._current_spec = spec
            notes = str(spec.get("notes", "")).strip()
            summary = f"规格: {self._current_spec_path.name} · SHA {digest[:8]}"
            if notes:
                summary += f"\n{notes[:160]}"
            self._spec_version_label.setText(summary)
            self._spec_version_label.setToolTip(notes or self._current_spec_path.name)
            scenario_ids = [str(item.get("id")) for item in spec.get("scenarios", []) if item.get("id")]
            for scenario_id in scenario_ids:
                self._run_scenario_combo.addItem(scenario_id, scenario_id)
            default_index = self._run_scenario_combo.findData("nominal_load_step")
            self._run_scenario_combo.setCurrentIndex(default_index if default_index >= 0 else 0)
            self._configure_load_inputs(spec)
        except (OSError, ValueError) as exc:
            self._spec_version_label.setText(f"规格读取失败: {exc}")

    def _configure_load_inputs(self, spec: dict) -> None:
        config_path = project_config_for_spec(self._project_dir, self.repo_root, spec)
        config: dict[str, Any] = {}
        if config_path is not None:
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                config = {}
        plant = config.get("plant", {}) if isinstance(config, dict) else {}
        for path_name, spin, default_key in (
            ("plant.r_load_init_ohm", self._load_init_spin, "r_load_init_ohm"),
            ("plant.r_load_step_ohm", self._load_step_spin, "r_load_step_ohm"),
        ):
            bounds = tunable_bounds(spec, path_name)
            if bounds is None:
                spin.setEnabled(False)
                spin.setRange(0.0, 0.0)
                continue
            low, high, unit = bounds
            spin.setEnabled(True)
            spin.setRange(low, high)
            spin.setSingleStep(max((high - low) / 20.0, 0.001))
            spin.setSuffix(f" {unit}" if unit else "")
            value = plant.get(default_key, low) if isinstance(plant, dict) else low
            if isinstance(value, (int, float)) and low <= float(value) <= high:
                spin.setValue(float(value))
            else:
                spin.setValue(low)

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
            if not self._follow_latest:
                wanted = ((self._pinned_evidence or {}).get("run_id")
                          or self._frozen_run_id or prev_run_id)
                keep = self._run_combo.findData(wanted) if wanted else -1
                self._run_combo.setCurrentIndex(keep if keep >= 0 else -1)
            else:
                latest_index = next((i for i, run in enumerate(self._runs)
                                     if run.run_id not in self._stale_request_ids), 0)
                keep = self._run_combo.findData(prev_run_id) if prev_run_id else -1
                if keep >= 0 and keep == latest_index:
                    self._run_combo.setCurrentIndex(keep)
                elif self._runs:
                    self._run_combo.setCurrentIndex(latest_index)
        finally:
            self._run_combo.blockSignals(False)

        if not self._follow_latest:
            self._rearm_watchers()
            return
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
            self._verdict_label.setText("规格判定: -")
            self._trust_label.setText("求解可信度: -")
            self._convergence_label.setText("收敛复验: UNKNOWN")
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
        scenario_result = None
        if run is not None and scenario_id:
            scenario_result = next(
                (item for item in run.scenarios if str(item.get("scenario_id")) == str(scenario_id)), None)
        arts = find_project_artifacts(
            self._project_dir,
            run,
            scenario_id,
            repo_root=self.repo_root,
        )
        self._current_diagnosis_path = arts["diagnosis_path"]

        self._render_diagnosis(arts["diagnosis_path"], scenario_result)
        failure_reason = execution_failure_reason(arts["diagnosis_path"], arts["wfs_path"])
        if failure_reason:
            self._last_execution_failure = failure_reason
            self._run_status_label.setText(f"执行失败: {failure_reason}")
            self._loaded_visual_stamp = None
            self._scope.clear_document(f"执行失败: {failure_reason}")
            return
        self._last_execution_failure = ""
        verdict = self._last_verdict or (scenario_result or {}).get("verdict") or "-"
        self._run_status_label.setText(f"当前结果: {verdict}")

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
                saved_layout = ""
                try:
                    saved_layout = self._scope.settings.value(
                        self._scope._layout_key(str(visual.resolve())), "", type=str)
                except (OSError, TypeError, ValueError):
                    saved_layout = ""
                self._pending_tracks_path = None if saved_layout else visual.resolve()
                self._pending_signal_zoom = None
                self._scope.open_document(visual)
                self._arm_scope_poll()
                self.statusBar().showMessage(f"已同步最新结果: {visual.name}", 5000)

    def _render_diagnosis(self, diag_path: Path | None, scenario_result: dict | None = None) -> None:
        self._assertions_list.clear()
        self._events_list.clear()
        self._last_verdict = None
        if diag_path is None or not diag_path.is_file():
            self._trust_label.setText("求解可信度: 暂无 diagnosis.json")
            self._verdict_label.setText("规格判定: -")
            self._convergence_label.setText("收敛复验: UNKNOWN")
            return
        try:
            diag = json.loads(diag_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            self._trust_label.setText(f"诊断解析失败: {exc}")
            return

        verdict = diag.get("verdict")
        self._last_verdict = verdict
        self._verdict_label.setText(f"规格判定: {verdict}")
        convergence = None
        if isinstance(scenario_result, dict):
            convergence = scenario_result.get("convergence_status")
        if convergence in (None, "", "UNTESTED", "DISABLED"):
            self._convergence_label.setText("收敛复验: 未检查 (UNTESTED)")
        elif convergence == "VERIFIED":
            self._convergence_label.setText("收敛复验: 已复验 (VERIFIED)")
        elif convergence == "FAILED":
            self._convergence_label.setText("收敛复验: 失败 (FAILED)")
        else:
            self._convergence_label.setText(f"收敛复验: {convergence}")

        trust = diag.get("solver_trust", {})
        parts = [
            f"求解可信度: {trust.get('status', '-')}",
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

        wfs_obj = _existing_path(
            diag.get("artifacts", {}).get("wfs_path"),
            self._project_dir,
            self.repo_root,
        )
        wfs_str = str(wfs_obj) if wfs_obj else ""
        for item in diag.get("assertions", []):
            passed = bool(item.get("passed"))
            icon = "✓" if passed else "✗"
            label = (
                f"{icon} {item.get('id')}: {item.get('measured')} / {item.get('target')} "
                f"(margin={item.get('margin')})"
            )
            window = item.get("window_s")
            if isinstance(window, list) and len(window) == 2:
                label += f" · {float(window[0]) * 1000:g}–{float(window[1]) * 1000:g} ms"
            li = QtWidgets.QListWidgetItem(label)
            li.setForeground(QtGui.QColor("#5eead4" if passed else "#fca5a5"))
            if wfs_str and isinstance(window, list) and len(window) == 2:
                payload = (
                    wfs_str, float(window[0]), float(window[1]), item.get("channel"),
                    item.get("first_violation_t_s", item.get("extreme_t_s")),
                )
                li.setData(QtCore.Qt.ItemDataRole.UserRole, payload)
            self._assertions_list.addItem(li)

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

    def _on_assertion_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        payload = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not payload or len(payload) < 5:
            return
        wfs_path, t0, t1, channel, event_t = payload[:5]
        target = wfs_path
        if (not target or not Path(target).is_file()) and self._pinned_evidence:
            pinned = resolve_artifact(self._pinned_evidence.get("wfs_path"), self._project_dir, self.repo_root)
            if pinned is not None and pinned.is_file() and file_sha256(pinned) == self._pinned_evidence.get("wfs_sha256"):
                target = str(pinned)
        if target and float(t1) > float(t0):
            self.jump_to_window(target, float(t0), float(t1), signal_id=channel, event_t=event_t)

    def jump_to_window(self, wfs_path: str, t_start_s: float, t_stop_s: float,
                       signal_id: str | None = None, event_t: float | None = None) -> None:
        target = Path(wfs_path)
        if not target.is_file():
            self.statusBar().showMessage(f"未找到波形文件: {target}", 4000)
            return
        target = target.resolve()
        self._switch_stage(0)
        if self._scope.capture is not None and not self._scope.busy and self._scope.watched_file == target:
            if signal_id:
                self._scope.focus_signal_window(signal_id, t_start_s, t_stop_s)
            else:
                self._apply_zoom(t_start_s, t_stop_s)
            return
        if signal_id:
            self._pending_signal_zoom = (target, t_start_s, t_stop_s, signal_id)
            self._pending_zoom = None
        else:
            self._pending_zoom = (target, t_start_s, t_stop_s)
            self._pending_signal_zoom = None
        self._scope.open_document(target)
        self._arm_scope_poll()

    def _arm_scope_poll(self) -> None:
        if any(value is not None for value in (
                self._pending_zoom, self._pending_signal_zoom, self._pending_tracks_path,
                self._pending_evidence_action)):
            if not self._zoom_timer.isActive():
                self._zoom_timer.start()

    def _poll_pending_zoom(self) -> None:
        scope = self._scope
        ready = scope.capture is not None and not scope.busy
        if self._pending_evidence_action is not None:
            evidence = self._pending_evidence_action
            target = Path(evidence["wfs_path"]).resolve()
            if ready and scope.watched_file == target:
                self._pending_evidence_action = None
                self._apply_evidence_to_scope(evidence)
        if self._pending_tracks_path is not None:
            target = self._pending_tracks_path
            if ready and scope.watched_file == target:
                self._pending_tracks_path = None
                scope.configure_evidence_tracks(EVIDENCE_TRACKS)
        if self._pending_signal_zoom is not None:
            target, t0, t1, signal_id = self._pending_signal_zoom
            if ready and scope.watched_file == target:
                self._pending_signal_zoom = None
                if signal_id:
                    scope.focus_signal_window(signal_id, t0, t1)
                else:
                    self._apply_zoom(t0, t1)
        if self._pending_zoom is not None:
            target, t0, t1 = self._pending_zoom
            if ready and scope.watched_file == target:
                self._pending_zoom = None
                self._apply_zoom(t0, t1)
        if not any(value is not None for value in (
                self._pending_zoom, self._pending_signal_zoom, self._pending_tracks_path,
                self._pending_evidence_action)):
            self._zoom_timer.stop()

    def _apply_evidence_to_scope(self, evidence: dict[str, Any]) -> None:
        scope = self._scope
        layout = evidence.get("layout")
        applied = scope.apply_workspace_data(layout) if isinstance(layout, dict) else False
        if not applied:
            scope.configure_evidence_tracks(EVIDENCE_TRACKS)
        view_range = evidence.get("view_range_s")
        if (isinstance(view_range, (list, tuple)) and len(view_range) == 2
                and all(isinstance(value, (int, float)) for value in view_range)):
            lo = max(scope.capture.lower, float(view_range[0]))
            hi = min(scope.capture.upper, float(view_range[1]))
            if lo < hi:
                scope.set_range(lo * 1000.0, hi * 1000.0)
                scope.refresh_zoom()
        cursors = evidence.get("cursors_s")
        if (isinstance(cursors, (list, tuple)) and len(cursors) == 2
                and all(isinstance(value, (int, float)) for value in cursors)):
            with QtCore.QSignalBlocker(scope.ab):
                scope.ab.setChecked(True)
            scope.times = [float(value) * 1000.0 for value in cursors]
            scope.sync_cursors()
            scope.refresh_measurements()
        scope.refresh_cursor_readout()

    def _apply_zoom(self, t_start_s: float, t_stop_s: float) -> None:
        if self._scope.capture is None:
            return
        lo = max(self._scope.capture.lower, t_start_s) * 1000.0
        hi = min(self._scope.capture.upper, t_stop_s) * 1000.0
        if hi > lo:
            self._scope.set_range(lo, hi)
            self._scope.refresh_zoom()
            self.statusBar().showMessage(f"已缩放至 {lo:.3f}–{hi:.3f} ms", 4000)

    def _start_selected_run(self) -> None:
        if self._run_thread is not None and self._run_thread.isRunning():
            self._run_status_label.setText("本地运行: 正在运行，忽略重复提交")
            return
        if self._current_spec_path is None or self._current_spec is None:
            self._run_status_label.setText("本地运行: 未选择有效规格")
            return
        scenario_id = self._run_scenario_combo.currentData()
        if not scenario_id:
            self._run_status_label.setText("本地运行: 未选择工况")
            return
        from tools.validate_sim_spec import validate_sim_spec_dict

        spec = self._current_spec
        errors, _ = validate_sim_spec_dict(spec)
        if errors:
            self._run_status_label.setText(f"本地运行: 规格校验失败: {errors[0]}")
            return
        load_overrides: dict[str, float] = {}
        for path_name, spin in zip(LOAD_PARAM_KEYS, (self._load_init_spin, self._load_step_spin)):
            bounds = tunable_bounds(spec, path_name)
            if bounds is None or not spin.isEnabled():
                continue
            low, high, _unit = bounds
            value = float(spin.value())
            if not (low <= value <= high):
                self._run_status_label.setText(
                    f"本地运行: {path_name}={value:g} 超出 [{low:g}, {high:g}]")
                return
            load_overrides[path_name] = value
        try:
            effective = effective_spec_for_run(spec, str(scenario_id), load_overrides)
            errors, _ = validate_sim_spec_dict(effective)
            if errors:
                raise ValueError(errors[0])
        except ValueError as exc:
            self._run_status_label.setText(f"本地运行: 配置无效: {exc}")
            return
        request_id = uuid4().hex
        out_dir = self._project_dir / "runs" / request_id
        try:
            out_dir.mkdir(parents=True)
            spec_path = out_dir / "studio_request_spec.json"
            spec_path.write_text(json.dumps(effective, ensure_ascii=False, indent=2), encoding="utf-8")
            ledger = self._project_dir / "runs" / "ledger.jsonl"
            ledger.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._run_status_label.setText(f"本地运行: 无法创建运行目录: {exc}")
            return
        if self._active_request_id and self._active_request_id != request_id:
            self._stale_request_ids.add(self._active_request_id)
        self._active_request_id = request_id
        self._run_btn.setEnabled(False)
        self._run_status_label.setText(f"本地运行: 正在运行 {scenario_id} …")
        self.statusBar().showMessage(f"后台运行 {scenario_id} ({request_id[:8]})")
        if str(self.repo_root) not in sys.path:
            sys.path.insert(0, str(self.repo_root))
        worker = StudioRunWorker(request_id, self._run_callable, spec_path, str(scenario_id),
                                 out_dir, ledger, self)
        worker.result_ready.connect(self._on_run_finished)
        worker.failed.connect(self._on_run_failed)
        worker.finished.connect(self._on_run_thread_finished)
        self._run_thread = worker
        worker.start()

    @QtCore.Slot()
    def _on_run_thread_finished(self) -> None:
        self._run_btn.setEnabled(bool(self._spec_paths))
        if self._run_thread is not None and not self._run_thread.isRunning():
            self._run_thread = None

    @QtCore.Slot(str, object)
    def _on_run_finished(self, request_id: str, summary: object) -> None:
        if request_id != self._active_request_id or request_id in self._stale_request_ids:
            self.statusBar().showMessage(f"已忽略过期运行结果 {request_id[:8]}", 4000)
            return
        if not isinstance(summary, dict):
            self._on_run_failed(request_id, "运行器未返回摘要")
            return
        scenarios = summary.get("scenarios") or []
        scenario = scenarios[0] if scenarios else {}
        scenario_id = str(scenario.get("scenario_id") or self._run_scenario_combo.currentData() or "")
        diag_raw = scenario.get("diagnosis_path")
        diag_path = resolve_artifact(str(diag_raw), self._project_dir, self.repo_root) if diag_raw else None
        verdict = scenario.get("verdict", summary.get("verdict", "-"))
        wfs_path = None
        if diag_path is not None and diag_path.is_file():
            try:
                diag = json.loads(diag_path.read_text(encoding="utf-8"))
                wfs_path = resolve_artifact(diag.get("artifacts", {}).get("wfs_path"),
                                            self._project_dir, self.repo_root)
            except (OSError, ValueError):
                diag = {}
        failure = execution_failure_reason(diag_path, wfs_path)
        if not self._follow_latest:
            self._run_status_label.setText(
                f"本地运行: 新结果 {verdict} 已记录；当前固定证据未切换")
            self._refresh_from_disk()
            return
        self._refresh_from_disk()
        index = self._run_combo.findData(request_id)
        if index >= 0:
            self._run_combo.setCurrentIndex(index)
        if scenario_id:
            pos = self._scenario_combo.findData(scenario_id)
            if pos >= 0:
                self._scenario_combo.setCurrentIndex(pos)
        if failure:
            self._last_execution_failure = failure
            self._loaded_visual_stamp = None
            self._run_status_label.setText(f"执行失败: {failure}")
            self._scope.clear_document(f"执行失败: {failure}")
        elif verdict == "FAIL_SPEC":
            self._run_status_label.setText("本地运行: 规格失败 (FAIL_SPEC) · 已保留本次波形与断言")
        elif verdict == "PASS":
            self._run_status_label.setText("本地运行: PASS · 已加载本次证据")
        else:
            self._run_status_label.setText(f"本地运行: {verdict}")
        self.statusBar().showMessage(f"运行完成: {request_id[:8]} · {verdict}", 6000)

    @QtCore.Slot(str, str)
    def _on_run_failed(self, request_id: str, message: str) -> None:
        if request_id != self._active_request_id or request_id in self._stale_request_ids:
            self.statusBar().showMessage(f"已忽略过期失败事件 {request_id[:8]}", 4000)
            return
        self._last_execution_failure = message
        self._loaded_visual_stamp = None
        self._run_status_label.setText(f"执行失败: {message}")
        self._scope.clear_document(f"执行失败: {message}")
        self.statusBar().showMessage(f"运行失败: {message}", 6000)

    def _current_artifacts(self) -> dict[str, Path | None]:
        idx = self._selected_run_index()
        run = self._runs[idx] if idx >= 0 else None
        scenario_id = self._scenario_combo.currentData() or None
        arts = find_project_artifacts(self._project_dir, run, scenario_id, repo_root=self.repo_root)
        if arts["wfs_path"] is None and self._scope.watched_file is not None:
            arts["wfs_path"] = Path(self._scope.watched_file)
        if arts["diagnosis_path"] is None:
            arts["diagnosis_path"] = self._current_diagnosis_path
        return arts

    def _write_evidence_file(self, evidence: dict[str, Any]) -> None:
        path = self._project_dir / "runs" / EVIDENCE_FILENAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    def save_current_evidence(self) -> dict[str, Any] | None:
        arts = self._current_artifacts()
        wfs = arts.get("wfs_path")
        if wfs is None or not Path(wfs).is_file():
            self.statusBar().showMessage("没有可保存的波形证据", 4000)
            return None
        wfs = Path(wfs).resolve()
        diag = arts.get("diagnosis_path")
        diag_path = Path(diag).resolve() if diag is not None and Path(diag).is_file() else None
        spec_path = self._current_spec_path
        if spec_path is None or not spec_path.is_file():
            spec_path = self._project_dir / "sim_spec.json"
        run_id = str(self._run_combo.currentData() or "")
        scenario_id = str(self._scenario_combo.currentData() or "")
        layout = self._scope.workspace_to_json()
        view_range = None
        cursors = None
        if self._scope.capture is not None:
            lo, hi = self._scope.time_range()
            view_range = [float(lo) / 1000.0, float(hi) / 1000.0]
            if self._scope.times is not None:
                cursors = [float(value) / 1000.0 for value in sorted(self._scope.times)]
        evidence = {
            "schema": EVIDENCE_SCHEMA,
            "saved_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "project_dir": str(self._project_dir),
            "run_id": run_id,
            "scenario_id": scenario_id,
            "spec_path": str(spec_path.resolve()) if spec_path.is_file() else None,
            "spec_sha256": file_sha256(spec_path) if spec_path.is_file() else None,
            "wfs_path": str(wfs),
            "wfs_sha256": file_sha256(wfs),
            "wfs_size": wfs.stat().st_size,
            "diagnosis_path": str(diag_path) if diag_path else None,
            "diagnosis_sha256": file_sha256(diag_path) if diag_path else None,
            "layout": layout,
            "view_range_s": view_range,
            "cursors_s": cursors,
            "follow": False,
        }
        self._write_evidence_file(evidence)
        self._pinned_evidence = evidence
        self._evidence_resolved = True
        self._follow_latest = False
        self._frozen_run_id = run_id or None
        self._sync_follow_button()
        self._relocate_evidence_btn.setEnabled(False)
        self._run_status_label.setText(f"已保存固定证据: {run_id[:12] or wfs.name} · {scenario_id}")
        self.statusBar().showMessage("已保存当前证据（重启后恢复到本次选择）", 5000)
        return evidence

    def restore_saved_evidence(self, relocate_path: Path | None = None) -> tuple[str, str]:
        evidence = self._pinned_evidence
        if not isinstance(evidence, dict):
            return "none", ""
        expected_sha = evidence.get("wfs_sha256")
        raw_wfs = evidence.get("wfs_path")
        target: Path | None = None
        if relocate_path is not None:
            target = Path(relocate_path).resolve()
        elif raw_wfs:
            candidate = Path(raw_wfs)
            if candidate.is_file():
                target = candidate.resolve()
            else:
                resolved = resolve_artifact(str(raw_wfs), self._project_dir, self.repo_root)
                target = resolved
        reason = ""
        if target is None or not target.is_file():
            reason = "波形文件缺失"
        elif file_sha256(target) != expected_sha:
            reason = "波形内容身份不符"
        if reason:
            self._evidence_resolved = False
            self._relocate_evidence_btn.setEnabled(True)
            self._scope.clear_document(f"固定证据需重新定位: {reason}")
            self._run_status_label.setText(f"固定证据: {reason}，请重新定位")
            self.statusBar().showMessage(f"固定证据无法恢复：{reason}", 6000)
            return "relocate", reason
        if relocate_path is not None:
            updated = dict(evidence)
            updated["wfs_path"] = str(target)
            updated["wfs_size"] = target.stat().st_size
            self._pinned_evidence = updated
            evidence = updated
            self._write_evidence_file(updated)
        self._evidence_resolved = True
        self._relocate_evidence_btn.setEnabled(False)
        self._follow_latest = False
        self._frozen_run_id = evidence.get("run_id") or None
        self._sync_follow_button()

        scenario_id = evidence.get("scenario_id")
        run_id = evidence.get("run_id")
        idx = self._run_combo.findData(run_id) if run_id else -1
        if idx >= 0:
            self._run_combo.blockSignals(True)
            self._run_combo.setCurrentIndex(idx)
            self._run_combo.blockSignals(False)
            run = self._runs[idx]
            self._scenario_combo.blockSignals(True)
            self._scenario_combo.clear()
            for sc in run.scenarios:
                sid = str(sc.get("scenario_id", "-"))
                self._scenario_combo.addItem(f"[{sc.get('verdict', '-')}] {sid}", sid)
            pos = self._scenario_combo.findData(scenario_id)
            self._scenario_combo.setCurrentIndex(pos if pos >= 0 else 0)
            self._scenario_combo.blockSignals(False)
        scenario_result = None
        if idx >= 0:
            scenario_result = next((sc for sc in self._runs[idx].scenarios
                                    if str(sc.get("scenario_id")) == str(scenario_id)), None)
        diag_path = None
        raw_diag = evidence.get("diagnosis_path")
        if raw_diag:
            candidate = resolve_artifact(raw_diag, self._project_dir, self.repo_root)
            if candidate is not None:
                diag_path = candidate
        self._current_diagnosis_path = diag_path
        self._render_diagnosis(diag_path, scenario_result)
        self._pending_evidence_action = evidence
        self._pending_tracks_path = None
        self._pending_signal_zoom = None
        self._scope.open_document(target)
        self._arm_scope_poll()
        self._run_status_label.setText(
            f"固定证据: {str(run_id)[:12]} · {scenario_id or '-'}")
        self.statusBar().showMessage(f"已恢复固定证据: {target.name}", 5000)
        return "restored", ""

    def _prompt_relocate_evidence(self) -> None:
        chosen, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "重新定位证据波形", str(self._project_dir), "Waveforms (*.wfs *.csv *.npz *.vcd)")
        if not chosen:
            return
        status, message = self.relocate_evidence(Path(chosen))
        if status == "restored":
            self.statusBar().showMessage("证据身份核验通过并已恢复", 5000)
        else:
            self.statusBar().showMessage(f"重新定位失败: {message}", 6000)

    def relocate_evidence(self, path: Path) -> tuple[str, str]:
        return self.restore_saved_evidence(relocate_path=path)

    def _on_follow_toggled(self, checked: bool) -> None:
        self._follow_latest = bool(checked)
        if self._follow_latest:
            self._frozen_run_id = None
            self._evidence_resolved = True
            self._refresh_from_disk()
        else:
            self._frozen_run_id = self._run_combo.currentData()
            self._refresh_from_disk()

    def _switch_stage(self, page_index: int) -> None:
        self._stage.setCurrentIndex(page_index)
        self._view_wave_btn.setChecked(page_index == 0)
        self._view_svg_btn.setChecked(page_index == 1)
        if hasattr(self, "_view_lab_btn"):
            self._view_lab_btn.setChecked(page_index == 2)

    def _active_netlist_path(self) -> Path | None:
        if self._project_dir is not None:
            nl = self._project_dir / "netlist.json"
            if nl.is_file():
                return nl
        root = Path(__file__).resolve().parents[2]
        fallback = root / "user_config" / "template_mna" / "netlist.json"
        return fallback if fallback.is_file() else None

    def _on_counterfactual_requested(self, signal_id: str, t_start_s: float, t_stop_s: float) -> None:
        nl = self._active_netlist_path()
        if nl is None:
            self._lab_status_label.setText("未找到可用的 MNA netlist.json")
            return
        if self._lab_worker is not None and self._lab_worker.isRunning():
            self._lab_status_label.setText("已有 10X 实验正在后台执行")
            return
        if t_stop_s <= t_start_s:
            t_stop_s = t_start_s + 0.001
        self._cf_target_signal = signal_id or "vout_v"
        self._switch_stage(2)
        out_dir = (self._project_dir / "runs" / "counterfactual_ui") if self._project_dir is not None else None
        self._lab_status_label.setText(f"正在运行反事实消融: {self._cf_target_signal} [{t_start_s:.4g}s, {t_stop_s:.4g}s] …")
        self._lab_worker = VirtualLabWorker(
            "counterfactual",
            {
                "netlist_path": nl,
                "t_start_s": float(t_start_s),
                "t_stop_s": float(t_stop_s),
                "target_signal": self._cf_target_signal,
                "target_metric": "p2p",
                "out_dir": out_dir,
            },
            parent=self,
        )
        self._lab_worker.finished_result.connect(self._on_lab_worker_done)
        self._lab_worker.failed_result.connect(self._on_lab_worker_fail)
        self._lab_worker.start()

    def _on_time_travel_fork_requested(self, t_fork_s: float) -> None:
        nl = self._active_netlist_path()
        if nl is None:
            self._lab_status_label.setText("未找到可用的 MNA netlist.json")
            return
        if self._lab_worker is not None and self._lab_worker.isRunning():
            self._lab_status_label.setText("已有 10X 实验正在后台执行")
            return
        self._switch_stage(2)
        self._lab_status_label.setText(f"正在从 t={t_fork_s:.6g}s 执行时间旅行分叉…")
        self._lab_worker = VirtualLabWorker(
            "time_travel",
            {
                "netlist_path": nl,
                "t_fork_s": float(max(0.0, t_fork_s)),
                "t_stop_s": float(max(0.0, t_fork_s) + 0.001),
                "branches": [
                    {"id": "baseline", "intervention": {}},
                    {"id": "kp_x2", "intervention": {"kp_scale": 2.0}},
                    {"id": "ki_half", "intervention": {"ki_scale": 0.5}},
                ],
            },
            parent=self,
        )
        self._lab_worker.finished_result.connect(self._on_lab_worker_done)
        self._lab_worker.failed_result.connect(self._on_lab_worker_fail)
        self._lab_worker.start()

    def _on_lab_worker_done(self, mode: str, payload: object) -> None:
        if not isinstance(payload, dict):
            self._lab_status_label.setText(f"{mode} 完成")
            return
        if mode == "counterfactual":
            rankings = list(payload.get("rankings") or [])
            interactions = list(payload.get("interactions") or [])
            inter_map: dict[str, str] = {}
            for inter in interactions:
                for fid in inter.get("pair") or []:
                    inter_map[fid] = f"{inter.get('interaction_pct', 0.0):+.2f}%"
            self._cf_rows_data = rankings
            self._cf_table.setRowCount(len(rankings))
            for r, row in enumerate(rankings):
                self._cf_table.setItem(r, 0, QtWidgets.QTableWidgetItem(str(row.get("label", row.get("id", "")))))
                self._cf_table.setItem(r, 1, QtWidgets.QTableWidgetItem(str(row.get("delta", "-"))))
                dp = row.get("delta_pct")
                self._cf_table.setItem(r, 2, QtWidgets.QTableWidgetItem(f"{dp:+.2f}%" if isinstance(dp, (int, float)) else "-"))
                self._cf_table.setItem(r, 3, QtWidgets.QTableWidgetItem(inter_map.get(str(row.get("id", "")), "-")))
            self._lab_status_label.setText(
                f"反事实消融完成: baseline={payload.get('baseline_value')} · "
                f"作用范围={payload.get('causal_scope')} (单击行叠加波形)"
            )
        else:
            self._lab_status_label.setText(
                f"时间旅行分叉完成: t_fork={payload.get('actual_t_fork_s')}s · "
                f"分支={len(payload.get('branches') or [])} · 耗时={payload.get('batch_wall_ms')}ms"
            )

    def _on_lab_worker_fail(self, mode: str, err_msg: str) -> None:
        self._lab_status_label.setText(f"{mode} 失败: {err_msg}")

    def _on_cf_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._cf_rows_data):
            wfs = self._cf_rows_data[row].get("wfs_out")
            if wfs and Path(wfs).is_file():
                self._switch_stage(0)
                self._scope.overlay_wfs_signal(wfs, self._cf_target_signal)

    def _on_rc_overlay_requested(self, wfs_path: str, signal_id: str) -> None:
        self._switch_stage(0)
        self._scope.overlay_wfs_signal(wfs_path, signal_id)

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
        if self._run_thread is not None and self._run_thread.isRunning():
            self._run_thread.wait(15000)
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
