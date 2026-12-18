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


OWNERS_DIR = ".owners"


def _live_other_owners(session_dir: Path, *, exclude_pid: int | None = None) -> bool:
    owners_dir = session_dir / OWNERS_DIR
    if owners_dir.is_dir():
        for marker in list(owners_dir.glob("*.pid")):
            try:
                pid = int(marker.stem)
            except ValueError:
                continue
            if exclude_pid is not None and pid == exclude_pid:
                continue
            if _pid_alive(pid):
                return True
            try:
                marker.unlink()
            except OSError:
                pass
    pid_file = session_dir / PID_MARKER
    if pid_file.is_file():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            if (exclude_pid is None or pid != exclude_pid) and _pid_alive(pid):
                return True
        except (OSError, ValueError):
            pass
    return False


def cleanup_stale_sessions(*, root: Path = SESSION_ROOT) -> list[Path]:
    """Remove session directories whose owner PIDs are all dead."""
    removed: list[Path] = []
    if not root.is_dir():
        return removed
    for entry in list(root.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("sess_"):
            continue
        if not _live_other_owners(entry):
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
    owners = session_dir / OWNERS_DIR
    owners.mkdir(exist_ok=True)
    (owners / f"{os.getpid()}.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    return session_dir


def claim_session_owner(path: str | Path, *, root: Path = SESSION_ROOT) -> None:
    """Register the current process (e.g. a Scope window) as a live owner of a session dir."""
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
            owners = cur / OWNERS_DIR
            owners.mkdir(exist_ok=True)
            (owners / f"{os.getpid()}.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        except OSError:
            pass


def cleanup_ephemeral_paths(paths: list[Path] | set[Path], *, root: Path = SESSION_ROOT) -> list[Path]:
    """Delete ephemeral files and session directories only when no other live owner remains."""
    removed: list[Path] = []
    root_resolved = root.expanduser().resolve()
    session_dirs: set[Path] = set()
    my_pid = os.getpid()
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
        if not sdir.exists():
            continue
        my_marker = sdir / OWNERS_DIR / f"{my_pid}.pid"
        try:
            if my_marker.is_file():
                my_marker.unlink()
        except OSError:
            pass
        if not _live_other_owners(sdir, exclude_pid=my_pid):
            shutil.rmtree(sdir, ignore_errors=True)
            removed.append(sdir)
    return removed
