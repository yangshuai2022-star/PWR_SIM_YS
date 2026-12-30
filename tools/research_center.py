#!/usr/bin/env python3
"""Research Center Persistent Overnight Task Queue.

Stores queued/running/paused/done research jobs atomically in
`runs/research_center_queue.json` (schema: `sim_ys.research_queue.v1`), executes
queued tasks through `tools.autonomous_research` / `tools.experiment_lab`, and
serves live status & morning reports to both CLI/MCP and the desktop GUI.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.autonomous_research import run_buck_tuning_study, run_overnight_study
from tools.experiment_lab import DEFAULT_RUNS_DIR, VALID_LOOP_TYPES

SCHEMA = "sim_ys.research_queue.v1"
DEFAULT_QUEUE_PATH = ROOT / "runs" / "research_center_queue.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _load_queue(queue_path: Path) -> dict[str, Any]:
    if not queue_path.is_file():
        return {"schema": SCHEMA, "updated_at": _now_iso(), "tasks": []}
    return json.loads(queue_path.read_text(encoding="utf-8"))


def _save_queue(queue_path: Path, doc: dict[str, Any]) -> None:
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    doc["schema"] = SCHEMA
    doc["updated_at"] = _now_iso()
    tmp = queue_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(queue_path)


def enqueue(
    title: str,
    loop_type: str,
    netlist: str | Path,
    goal: str = "",
    *,
    budget: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    queue_path: Path | str = DEFAULT_QUEUE_PATH,
) -> dict[str, Any]:
    if loop_type not in VALID_LOOP_TYPES:
        raise ValueError(f"Invalid loop_type '{loop_type}'; expected one of {VALID_LOOP_TYPES}")
    qp = Path(queue_path).resolve()
    doc = _load_queue(qp)
    task_id = f"rc_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    task = {
        "task_id": task_id,
        "title": title,
        "loop_type": loop_type,
        "netlist": str(Path(netlist).resolve()),
        "goal": goal,
        "budget": dict(budget or {"max_wall_s": 600.0, "max_evals": 200}),
        "params": dict(params or {}),
        "state": "QUEUED",
        "evals_completed": 0,
        "created_at": _now_iso(),
        "started_at": None,
        "finished_at": None,
        "report_dir": None,
        "summary_metrics": {},
        "error": None,
    }
    doc["tasks"].append(task)
    _save_queue(qp, doc)
    return task


def list_tasks(*, queue_path: Path | str = DEFAULT_QUEUE_PATH) -> list[dict[str, Any]]:
    return list(_load_queue(Path(queue_path).resolve()).get("tasks", []))


def pause(task_id: str, *, queue_path: Path | str = DEFAULT_QUEUE_PATH) -> dict[str, Any]:
    qp = Path(queue_path).resolve()
    doc = _load_queue(qp)
    for t in doc["tasks"]:
        if t["task_id"] == task_id:
            if t["state"] in ("QUEUED", "RUNNING"):
                t["state"] = "PAUSED"
            _save_queue(qp, doc)
            return t
    raise KeyError(f"Task not found: {task_id}")


def resume(task_id: str, *, queue_path: Path | str = DEFAULT_QUEUE_PATH) -> dict[str, Any]:
    qp = Path(queue_path).resolve()
    doc = _load_queue(qp)
    for t in doc["tasks"]:
        if t["task_id"] == task_id:
            if t["state"] == "PAUSED":
                t["state"] = "QUEUED"
            _save_queue(qp, doc)
            return t
    raise KeyError(f"Task not found: {task_id}")


def status(*, queue_path: Path | str = DEFAULT_QUEUE_PATH) -> dict[str, Any]:
    tasks = list_tasks(queue_path=queue_path)
    counts: dict[str, int] = {}
    for t in tasks:
        st = str(t.get("state", "UNKNOWN"))
        counts[st] = counts.get(st, 0) + 1
    return {"schema": SCHEMA, "total": len(tasks), "counts": counts, "tasks": tasks}


def run_next(*, queue_path: Path | str = DEFAULT_QUEUE_PATH, runs_dir: Path | str = DEFAULT_RUNS_DIR) -> dict[str, Any] | None:
    qp = Path(queue_path).resolve()
    doc = _load_queue(qp)
    target = next((t for t in doc["tasks"] if t["state"] == "QUEUED"), None)
    if target is None:
        return None
    target["state"] = "RUNNING"
    target["started_at"] = _now_iso()
    _save_queue(qp, doc)

    out_dir = Path(runs_dir).resolve() / "research_center" / target["task_id"]
    try:
        params = target.get("params") or {}
        if params.get("preset") == "buck_tuning":
            rep = run_buck_tuning_study(
                out_dir=out_dir,
                netlist_path=target["netlist"],
                adversarial_evals=int(params.get("adversarial_evals", 6)),
                runs_dir=runs_dir,
            )
            winner = rep.get("winner") or {}
            target["summary_metrics"] = {
                "winner": winner.get("id"),
                "il_peak_a": winner.get("il_peak_a"),
                "vout_droop_v": winner.get("vout_droop_v"),
                "vout_p2p_v": winner.get("vout_p2p_v"),
                "evidence_grade": winner.get("evidence_grade"),
            }
            target["evals_completed"] = len(rep.get("strategy_rows", [])) * (3 + int(params.get("adversarial_evals", 6)))
        else:
            cfg = {
                "title": target["title"],
                "loop_type": target["loop_type"],
                "netlist": target["netlist"],
                "goal": target["goal"],
                "budget": target["budget"],
                **params,
            }
            rep = run_overnight_study(cfg, out_dir=out_dir, runs_dir=runs_dir)
            target["summary_metrics"] = {"exp_id": rep.get("exp_id")}
            target["evals_completed"] = len(rep.get("counterfactual_top", [])) + 1
        target["report_dir"] = str(out_dir)
        target["state"] = "DONE"
        target["error"] = None
    except Exception as exc:
        target["state"] = "FAILED"
        target["error"] = str(exc)
    finally:
        target["finished_at"] = _now_iso()
        _save_queue(qp, doc)
    return target


def run_all(*, queue_path: Path | str = DEFAULT_QUEUE_PATH, runs_dir: Path | str = DEFAULT_RUNS_DIR) -> list[dict[str, Any]]:
    executed: list[dict[str, Any]] = []
    while True:
        res = run_next(queue_path=queue_path, runs_dir=runs_dir)
        if res is None:
            break
        executed.append(res)
    return executed


def get_report(task_id: str, *, queue_path: Path | str = DEFAULT_QUEUE_PATH) -> dict[str, Any]:
    tasks = list_tasks(queue_path=queue_path)
    task = next((t for t in tasks if t["task_id"] == task_id), None)
    if task is None:
        raise KeyError(f"Task not found: {task_id}")
    rdir = task.get("report_dir")
    if not rdir:
        return {"task": task, "report": None}
    rpath = Path(rdir) / "research_report.json"
    if not rpath.is_file():
        return {"task": task, "report": None}
    return {
        "task": task,
        "report": json.loads(rpath.read_text(encoding="utf-8")),
        "morning_report_md": str(Path(rdir) / "morning_report.md"),
        "morning_report_html": str(Path(rdir) / "morning_report.html"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS Research Center persistent task queue")
    parser.add_argument("--queue", default=str(DEFAULT_QUEUE_PATH))
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_enq = sub.add_parser("enqueue")
    p_enq.add_argument("--title", required=True)
    p_enq.add_argument("--loop", required=True, choices=VALID_LOOP_TYPES)
    p_enq.add_argument("--netlist", required=True)
    p_enq.add_argument("--goal", default="")
    p_enq.add_argument("--params-json", default="{}")
    sub.add_parser("list")
    sub.add_parser("status")
    sub.add_parser("run-next")
    sub.add_parser("run-all")
    p_pa = sub.add_parser("pause")
    p_pa.add_argument("task_id")
    p_re = sub.add_parser("resume")
    p_re.add_argument("task_id")
    p_rp = sub.add_parser("report")
    p_rp.add_argument("task_id")
    args = parser.parse_args(argv)
    if args.cmd == "enqueue":
        print(json.dumps(enqueue(args.title, args.loop, args.netlist, args.goal, params=json.loads(args.params_json), queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "list":
        print(json.dumps(list_tasks(queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "status":
        print(json.dumps(status(queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "run-next":
        print(json.dumps(run_next(queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "run-all":
        print(json.dumps(run_all(queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "pause":
        print(json.dumps(pause(args.task_id, queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "resume":
        print(json.dumps(resume(args.task_id, queue_path=args.queue), indent=2, ensure_ascii=False))
    elif args.cmd == "report":
        print(json.dumps(get_report(args.task_id, queue_path=args.queue), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
