"""Ephemeral simulation session cache and cleanup (Simulink-style RAM-first lifecycle).

Waveforms opened in ephemeral mode stay temporary:
- C wfs_writer keeps samples in RAM up to 4 GiB (SIM_YS_MEM_BUDGET_MB), spilling
  only when the RAM budget is exceeded.
- Temporary session files live under <tmp>/sim_ys_sessions/sess_<pid>_<id>/.
- If the user explicitly clicks Save As in Scope, the archive is copied to their
  chosen permanent path.
- When Scope closes (or on stale crash recovery), temporary caches are deleted
  and in-memory waveform buffers are cleared immediately.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import uuid

DEFAULT_MEM_BUDGET_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
SESSION_ROOT = Path(tempfile.gettempdir()) / "sim_ys_sessions"
PID_MARKER = "owner.pid"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def is_ephemeral_path(path: str | Path, *, root: Path = SESSION_ROOT) -> bool:
    try:
        resolved = Path(path).expanduser().resolve()
        root_resolved = root.expanduser().resolve()
        return resolved == root_resolved or root_resolved in resolved.parents
    except OSError:
        return False


def cleanup_stale_sessions(*, root: Path = SESSION_ROOT) -> list[Path]:
    """Remove session directories whose owner PID is no longer alive."""
    removed: list[Path] = []
    if not root.is_dir():
        return removed
    for entry in list(root.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("sess_"):
            continue
        pid_file = entry / PID_MARKER
        alive = False
        if pid_file.is_file():
            try:
                pid = int(pid_file.read_text(encoding="utf-8").strip())
                alive = _pid_alive(pid)
            except (OSError, ValueError):
                alive = False
        if not alive:
            try:
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(entry)
            except OSError:
                pass
    return removed


def create_ephemeral_session(prefix: str = "sim", *, root: Path = SESSION_ROOT) -> Path:
    """Create a fresh temporary session directory owned by the current PID."""
    cleanup_stale_sessions(root=root)
    root.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in prefix).strip("_") or "sim"
    session_dir = root / f"sess_{safe}_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / PID_MARKER).write_text(f"{os.getpid()}\n", encoding="utf-8")
    return session_dir


def claim_session_owner(path: str | Path, *, root: Path = SESSION_ROOT) -> None:
    """Transfer ownership of a session directory to the current process (e.g. Scope)."""
    if not is_ephemeral_path(path, root=root):
        return
    p = Path(path).expanduser().resolve()
    root_resolved = root.expanduser().resolve()
    cur = p if p.is_dir() else p.parent
    while cur != root_resolved and cur.parent != root_resolved:
        cur = cur.parent
    if cur.parent == root_resolved and cur.is_dir():
        try:
            (cur / PID_MARKER).write_text(f"{os.getpid()}\n", encoding="utf-8")
        except OSError:
            pass


def cleanup_ephemeral_paths(paths: list[Path] | set[Path], *, root: Path = SESSION_ROOT) -> list[Path]:
    """Delete ephemeral files and any empty/owned session directories under SESSION_ROOT."""
    removed: list[Path] = []
    root_resolved = root.expanduser().resolve()
    session_dirs: set[Path] = set()
    for raw in paths:
        try:
            p = Path(raw).expanduser().resolve()
        except OSError:
            continue
        if is_ephemeral_path(p, root=root):
            cur = p if p.is_dir() else p.parent
            while cur != root_resolved and cur.parent != root_resolved:
                cur = cur.parent
            if cur.parent == root_resolved:
                session_dirs.add(cur)
                continue
        if p.is_file():
            try:
                p.unlink()
                removed.append(p)
            except OSError:
                pass
    for sdir in session_dirs:
        if sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)
            removed.append(sdir)
    return removed
