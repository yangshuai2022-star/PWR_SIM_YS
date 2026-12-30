"""Single-instance local IPC and auto-open/reload helpers for Waveform Scope."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Iterable

from PySide6 import QtCore, QtNetwork

DEFAULT_IPC_NAME = "simys-scope"


def resolve_ipc_name(server_name: str | None = None) -> str:
    return server_name or os.environ.get("SIMYS_SCOPE_IPC") or DEFAULT_IPC_NAME


class ScopeIpcServer(QtCore.QObject):
    """Receives file open/reload requests from external simulations via QLocalServer."""

    open_requested = QtCore.Signal(str)
    open_with_options = QtCore.Signal(str, object, object)
    focus_requested = QtCore.Signal(str, object)
    ephemeral_registered = QtCore.Signal(str)
    config_requested = QtCore.Signal(str)

    def __init__(self, server_name: str | None = None, parent: QtCore.QObject | None = None):
        super().__init__(parent)
        self.server_name = resolve_ipc_name(server_name)
        self.server = QtNetwork.QLocalServer(self)
        self.server.newConnection.connect(self._on_new_connection)
        self.listening = False

    def start(self) -> bool:
        probe = QtNetwork.QLocalSocket()
        probe.connectToServer(self.server_name)
        if probe.waitForConnected(120):
            probe.abort()
            return False
        QtNetwork.QLocalServer.removeServer(self.server_name)
        self.listening = self.server.listen(self.server_name)
        return self.listening

    def close(self) -> None:
        if self.server.isListening():
            self.server.close()
        if self.listening:
            QtNetwork.QLocalServer.removeServer(self.server_name)
            self.listening = False

    @QtCore.Slot()
    def _on_new_connection(self) -> None:
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            if sock is None:
                continue
            sock.disconnected.connect(sock.deleteLater)
            if not sock.waitForReadyRead(250) and not sock.bytesAvailable():
                sock.abort()
                sock.deleteLater()
                continue
            raw = bytes(sock.readAll()).decode("utf-8", errors="replace")
            requests = []
            for line in raw.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("action") == "open" and isinstance(msg.get("path"), str):
                    diag = msg.get("diagnosis") if isinstance(msg.get("diagnosis"), str) else None
                    zoom = msg.get("zoom")
                    if not (isinstance(zoom, list) and len(zoom) == 2 and all(isinstance(v, (int, float)) for v in zoom)):
                        zoom = None
                    ephemeral = bool(msg.get("ephemeral", False))
                    cfg_path = msg.get("config") if isinstance(msg.get("config"), str) else None
                    focus_meta = msg.get("focus") if isinstance(msg.get("focus"), dict) else None
                    requests.append((msg["path"], diag, tuple(zoom) if zoom else None, ephemeral, cfg_path, focus_meta))
            sock.write(b"OK\n" if requests else b"ERR\n")
            sock.flush()
            if sock.bytesToWrite() > 0 and sock.state() == QtNetwork.QLocalSocket.LocalSocketState.ConnectedState:
                sock.waitForBytesWritten(200)
            # Closing the server end can discard an unread reply on a Windows named pipe.
            timer = QtCore.QTimer(sock)
            timer.setSingleShot(True)
            timer.timeout.connect(sock.deleteLater)
            timer.start(2000)
            if requests:
                QtCore.QTimer.singleShot(0, lambda queued=tuple(requests): self._emit_open_requests(queued))

    def _emit_open_requests(self, requests: tuple[tuple[str, str | None, tuple[float, float] | None, bool, str | None, dict | None], ...]) -> None:
        for path, diag, zoom, ephemeral, cfg_path, focus_meta in requests:
            if ephemeral:
                self.ephemeral_registered.emit(path)
            self.open_requested.emit(path)
            if cfg_path is not None:
                self.config_requested.emit(cfg_path)
            if diag is not None or zoom is not None:
                self.open_with_options.emit(path, diag, zoom)
            if focus_meta is not None:
                self.focus_requested.emit(path, focus_meta)

def notify_running_scope(
    paths: Iterable[str | Path],
    *,
    server_name: str | None = None,
    timeout_ms: int = 400,
    diagnosis: str | Path | None = None,
    zoom: tuple[float, float] | None = None,
    ephemeral: bool = False,
    config: str | Path | None = None,
    focus_meta: dict | None = None,
) -> bool:
    """Send open/reload request(s) to an active Scope instance. Returns True if acknowledged."""
    name = resolve_ipc_name(server_name)
    resolved = [str(Path(p).expanduser().resolve()) for p in paths if str(p).strip()]
    if not resolved:
        return False

    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False

    diag_str = str(Path(diagnosis).expanduser().resolve()) if diagnosis else None
    cfg_str = str(Path(config).expanduser().resolve()) if config else None
    zoom_list = [float(zoom[0]), float(zoom[1])] if zoom is not None else None
    messages = []
    for p in resolved:
        msg: dict[str, object] = {"action": "open", "path": p}
        if diag_str:
            msg["diagnosis"] = diag_str
        if cfg_str:
            msg["config"] = cfg_str
        if zoom_list is not None:
            msg["zoom"] = zoom_list
        if focus_meta:
            msg["focus"] = focus_meta
        if ephemeral:
            msg["ephemeral"] = True
        messages.append(json.dumps(msg) + "\n")
    payload = "".join(messages).encode("utf-8")
    sock.write(payload)
    sock.flush()
    if sock.bytesToWrite() > 0 and not sock.waitForBytesWritten(timeout_ms):
        sock.abort()
        return False
    deadline = QtCore.QDeadlineTimer(timeout_ms)
    while not sock.canReadLine() and not deadline.hasExpired():
        if not sock.waitForReadyRead(deadline.remainingTime()):
            break
    acknowledged = sock.canReadLine() and bytes(sock.readLine()) == b"OK\n"
    sock.disconnectFromServer()
    return acknowledged


def open_or_reload_scope(
    wfs_path: str | Path,
    *,
    repo_root: str | Path | None = None,
    python_exe: str | None = None,
    server_name: str | None = None,
    diagnosis: str | Path | None = None,
    zoom: tuple[float, float] | None = None,
    ephemeral: bool = False,
    config: str | Path | None = None,
    focus_meta: dict | None = None,
) -> str:
    """Reload an open Scope if running, otherwise launch Scope detached in the background."""
    target = Path(wfs_path).expanduser().resolve()
    if notify_running_scope(
        [target],
        server_name=server_name,
        diagnosis=diagnosis,
        zoom=zoom,
        ephemeral=ephemeral,
        config=config,
        focus_meta=focus_meta,
    ):
        return "reloaded"

    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or os.environ.get("SIMYS_NO_AUTO_SCOPE") == "1":
        return "skipped"

    root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[2]
    py = python_exe or sys.executable
    env = os.environ.copy()
    py_paths = [str(root), str(root / "scope")]
    if existing := env.get("PYTHONPATH"):
        py_paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_paths)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if server_name:
        env["SIMYS_SCOPE_IPC"] = server_name

    launcher_module = (
        "scope.adapters.scope_launcher"
        if (root / "scope" / "adapters" / "scope_launcher.py").is_file()
        else "waveform_scope"
    )
    cmd = [py, "-m", launcher_module, str(target)]
    if diagnosis:
        cmd.extend(["--diagnosis", str(Path(diagnosis).expanduser().resolve())])
    if zoom is not None:
        cmd.extend(["--zoom", f"{zoom[0]},{zoom[1]}"])
    if config is not None:
        cmd.extend(["--config", str(Path(config).expanduser().resolve())])
    if focus_meta:
        cmd.extend(["--focus-json", json.dumps(focus_meta, ensure_ascii=False)])
    if ephemeral:
        cmd.append("--ephemeral")
    subprocess.Popen(
        cmd,
        cwd=str(root),
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return "launched"
