"""Bounded Host jobs and a durable request journal shared by stdio processes."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing

from .records import PROJECT, ROOT, fingerprint, now, store


_ACTIVE = threading.local()


class Failure(Exception):
    def __init__(self, code, message, *, blocked=False):
        super().__init__(message)
        self.code = code
        self.blocked = blocked


def journal():
    store().mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(store() / "requests.sqlite", timeout=5)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            key TEXT PRIMARY KEY, workspace TEXT, operation TEXT, digest TEXT,
            started TEXT, pid INTEGER, result TEXT,
            worker_state TEXT, worker_pgid INTEGER)""")
        columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        if "worker_state" not in columns:
            db.execute("ALTER TABLE jobs ADD COLUMN worker_state TEXT")
        if "worker_pgid" not in columns:
            db.execute("ALTER TABLE jobs ADD COLUMN worker_pgid INTEGER")
        db.commit()
    except Exception:
        db.rollback()
        db.close()
        raise
    return db


def _process_exists(pid):
    if os.name != "posix" or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _group_exists(pgid):
    if os.name != "posix" or not isinstance(pgid, int) or pgid <= 0:
        return None
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _seal_interrupted(db, workspace):
    rows = db.execute(
        "SELECT key,pid,worker_state,worker_pgid FROM jobs WHERE workspace=? AND result IS NULL",
        (workspace,),
    ).fetchall()
    result = json.dumps(
        {
            "outcome": "BLOCKED",
            "code": "INTERRUPTED",
            "message": "Earlier Host process ended without a terminal result. Inspect local worker logs.",
            "data": {},
        }
    )
    for key, pid, worker_state, worker_pgid in rows:
        owner = _process_exists(pid)
        if owner is not False:
            continue
        if worker_state == "NONE":
            worker = False
        elif worker_state in ("RUNNING", "DONE"):
            worker = _group_exists(worker_pgid)
        else:
            worker = None
        if worker is False:
            db.execute("UPDATE jobs SET result=? WHERE key=? AND result IS NULL", (result, key))


def _worker(state, pgid=None):
    key = getattr(_ACTIVE, "key", None)
    if key is None:
        return
    with closing(journal()) as db, db:
        db.execute(
            "UPDATE jobs SET worker_state=?,worker_pgid=? WHERE key=? AND result IS NULL",
            (state, pgid, key),
        )


def once(workspace, operation, args, budget, action):
    key = fingerprint([os.getenv("SIM_YS_CALLER", "local"), workspace, operation, args["request_key"]])
    with closing(journal()) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            _seal_interrupted(db, workspace)
            row = db.execute(
                "SELECT digest,pid,result,worker_state,worker_pgid FROM jobs WHERE key=?", (key,)
            ).fetchone()
            if row:
                if row[0] != fingerprint(args):
                    raise Failure("IDEMPOTENCY_CONFLICT", "Use a new request_key for changed inputs.")
                if row[2]:
                    return json.loads(row[2])
                if _process_exists(row[1]) is False:
                    raise Failure(
                        "INTERRUPTED", "Unresolved earlier job. Inspect local worker logs.", blocked=True
                    )
                raise Failure("IN_PROGRESS", "Retry the identical request_key later.", blocked=True)
            if db.execute("SELECT 1 FROM jobs WHERE workspace=? AND result IS NULL", (workspace,)).fetchone():
                raise Failure(
                    "WORKSPACE_BUSY", "An active or interrupted job owns this workspace.", blocked=True
                )
            if (
                operation == "run"
                and db.execute(
                    "SELECT count(*) FROM jobs WHERE workspace=? AND operation='run'", (workspace,)
                ).fetchone()[0]
                >= budget
            ):
                raise Failure("BUDGET_EXHAUSTED", "Local execution budget reached.", blocked=True)
            db.execute(
                "INSERT INTO jobs "
                "(key,workspace,operation,digest,started,pid,result,worker_state,worker_pgid) "
                "VALUES (?,?,?,?,?,?,NULL,'NONE',NULL)",
                (key, workspace, operation, fingerprint(args), now(), os.getpid()),
            )
        try:
            _ACTIVE.key = key
            result = action()
        except Failure as exc:
            result = {
                "outcome": "BLOCKED" if exc.blocked else "ERROR",
                "code": exc.code,
                "message": str(exc),
                "data": {},
            }
        except Exception:
            result = {
                "outcome": "ERROR",
                "code": "JOB_FAILED",
                "message": "Check local Host artifacts.",
                "data": {},
            }
            with db:
                db.execute("UPDATE jobs SET result=? WHERE key=?", (json.dumps(result), key))
            raise
        finally:
            _ACTIVE.key = None
        with db:
            db.execute(
                "UPDATE jobs SET result=? WHERE key=? AND result IS NULL",
                (json.dumps(result, allow_nan=False), key),
            )
        return result


def run_cli(args, log, cancel, timeout):
    """Only the trusted, bundled runner is executable. The workspace supplies no command."""
    if cancel and cancel.is_set():
        return "CANCELLED"
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "PATH",
            "HOME",
            "SYSTEMROOT",
            "SystemRoot",
            "TEMP",
            "TMPDIR",
            "TMP",
            "LANG",
            "LC_ALL",
            "SIM_LIB_DIR",
            "CC",
            "SDKROOT",
            "DYLD_LIBRARY_PATH",
            "LD_LIBRARY_PATH",
        )
    }
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    with log.open("wb") as f:
        _worker("STARTING")
        try:
            proc = subprocess.Popen(
                [sys.executable, str(PROJECT), *map(str, args)],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=os.name == "posix",
            )
        except Exception:
            _worker("UNKNOWN")
            raise
        try:
            _worker("RUNNING", proc.pid if os.name == "posix" else None)
        except Exception:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            proc.wait(timeout=5)
            raise
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            cancelled = cancel and cancel.is_set()
            if cancelled or time.monotonic() >= deadline:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=f,
                        stderr=f,
                        timeout=5,
                        check=True,
                    )
                proc.wait(timeout=5)
                _worker("DONE", proc.pid if os.name == "posix" else None)
                return "CANCELLED" if cancelled else "TIMEOUT"
            try:
                proc.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                pass
        _worker("DONE", proc.pid if os.name == "posix" else None)
        return proc.returncode
