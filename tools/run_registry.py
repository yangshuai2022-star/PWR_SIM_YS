#!/usr/bin/env python3
"""First-class Run Handle Registry (`run:<id>`, `run:latest`, `run:prev`).

Eliminates manual path juggling and stale-waveform hallucinations for AI Agents
and CLI users by mapping short handles to immutable run artifact records.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
from uuid import uuid4

MAX_ENTRIES = 200


def registry_path() -> Path:
    override = os.environ.get("SIM_YS_RUN_REGISTRY", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".cache" / "sim-ys" / "runs_index.json"


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", text or "run").strip("_").lower()
    return (clean[:24] or "run")


def _load_index() -> list[dict[str, Any]]:
    path = registry_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("runs"), list):
            return [r for r in data["runs"] if isinstance(r, dict) and r.get("run_id")]
    except (OSError, ValueError):
        return []
    return []


def _save_index(runs: list[dict[str, Any]]) -> Path:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"schema": "sim_ys.run_registry.v1", "runs": runs[-MAX_ENTRIES:]}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".runs_index_", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def _normalize_opt_path(val: str | Path | None) -> str | None:
    if val is None or str(val).strip() == "":
        return None
    return str(Path(val).expanduser().resolve())


def register_run(
    *,
    label: str,
    target: str | Path,
    wfs_path: str | Path | None = None,
    diagnosis_path: str | Path | None = None,
    crime_scene_path: str | Path | None = None,
    run_dir: str | Path | None = None,
    log_path: str | Path | None = None,
    verdict: str | None = None,
    solver_trust: str | None = None,
    duration_s: float | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Register a completed or failed run and return its record with ``run_id`` handle."""
    now = datetime.now(timezone.utc)
    if not run_id:
        rid = f"run:{_slugify(label)}_{now.strftime('%Y%m%d')}_{uuid4().hex[:4]}"
    else:
        rid = run_id if run_id.startswith("run:") else f"run:{run_id}"

    record: dict[str, Any] = {
        "run_id": rid,
        "label": label,
        "created_at": now.isoformat(),
        "target": _normalize_opt_path(target),
        "wfs_path": _normalize_opt_path(wfs_path),
        "diagnosis_path": _normalize_opt_path(diagnosis_path),
        "crime_scene_path": _normalize_opt_path(crime_scene_path),
        "run_dir": _normalize_opt_path(run_dir),
        "log_path": _normalize_opt_path(log_path),
        "verdict": verdict,
        "solver_trust": solver_trust,
        "duration_s": float(duration_s) if duration_s is not None else None,
    }
    runs = [r for r in _load_index() if r.get("run_id") != rid]
    runs.append(record)
    _save_index(runs)
    return record


def resolve_run_handle(handle: str | None) -> dict[str, Any] | None:
    """Resolve ``run:latest``, ``run:prev``, exact ``run:<id>``, or unique prefix."""
    if not handle or not isinstance(handle, str):
        return None
    raw = handle.strip()
    if not raw:
        return None
    # Fast reject obvious filesystem paths unless prefixed with run: or @
    if not (raw.startswith("run:") or raw.startswith("@") or raw in ("latest", "prev")):
        if "/" in raw or "\\" in raw or raw.endswith((".wfs", ".json")):
            return None
    runs = _load_index()
    if not runs:
        return None

    low = raw.lower()
    if low in ("run:latest", "@latest", "latest"):
        return runs[-1]
    if low in ("run:prev", "@prev", "prev"):
        return runs[-2] if len(runs) >= 2 else None

    key = raw if raw.startswith("run:") else f"run:{raw}"
    for r in reversed(runs):
        if r.get("run_id") == key:
            return r
    # Allow unique suffix/prefix match on bare id
    matches = [r for r in runs if str(r.get("run_id", "")).startswith(key)]
    if len(matches) == 1:
        return matches[0]
    return None


def list_runs(limit: int = 20) -> list[dict[str, Any]]:
    runs = _load_index()
    limit = max(1, int(limit))
    return list(reversed(runs[-limit:]))


def prune_missing() -> int:
    runs = _load_index()
    kept = []
    removed = 0
    for r in runs:
        has_any = any(
            r.get(k) and Path(r[k]).exists()
            for k in ("wfs_path", "diagnosis_path", "crime_scene_path", "run_dir", "log_path")
        )
        if has_any:
            kept.append(r)
        else:
            removed += 1
    if removed:
        _save_index(kept)
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sim-ys runs", description="Manage SIM_YS run handles.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List recent run handles")
    p_list.add_argument("--limit", type=int, default=20)
    p_list.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="Show artifact paths for a run handle")
    p_show.add_argument("handle")

    sub.add_parser("latest", help="Print latest run handle JSON")
    sub.add_parser("prune", help="Remove entries whose files no longer exist")

    args = parser.parse_args(argv)
    if args.cmd == "list":
        rows = list_runs(args.limit)
        if args.json:
            print(json.dumps({"schema": "sim_ys.run_list.v1", "runs": rows}, ensure_ascii=False))
        else:
            if not rows:
                print("(no registered runs)")
            for r in rows:
                v = r.get("verdict") or "—"
                print(f"{r['run_id']}  {v:12s}  {r.get('created_at', '')[:19]}  {r.get('label', '')}")
        return 0
    if args.cmd == "latest":
        rec = resolve_run_handle("run:latest")
        if rec is None:
            print(json.dumps({"schema": "sim_ys.agent_error.v1", "status": "ERROR", "code": "NO_RUNS", "cause": "No registered runs found."}), file=sys.stderr)
            return 1
        print(json.dumps(rec, ensure_ascii=False))
        return 0
    if args.cmd == "show":
        rec = resolve_run_handle(args.handle)
        if rec is None:
            recent = [r["run_id"] for r in list_runs(5)]
            print(
                json.dumps(
                    {
                        "schema": "sim_ys.agent_error.v1",
                        "status": "ERROR",
                        "code": "RUN_NOT_FOUND",
                        "cause": f"Unknown run handle {args.handle!r}",
                        "expected": recent,
                        "fix_cmd": "sim-ys runs list",
                    },
                    ensure_ascii=False,
                ),
                file=sys.stderr,
            )
            return 1
        print(json.dumps(rec, ensure_ascii=False))
        return 0
    if args.cmd == "prune":
        removed = prune_missing()
        print(json.dumps({"pruned": removed, "remaining": len(_load_index())}))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
