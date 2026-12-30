#!/usr/bin/env python3
"""S3: Time-Travel Simulation Timeline & Multi-Branch Forking Engine.

Captures atomic full-system SYTT1 snapshots (MNA SYCKPT3 + DspSubsystem + PIE +
EventQueue + Firmware PiPodSnap + PRNG) along a simulation run, indexes them in
`timeline_index.json`, and forks N counterfactual branches from any historical
timestamp without restarting from t=0.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.sim_daemon import SimDaemonPool, find_mna_runner, probe_map

SCHEMA_TIMELINE = "sim_ys.timeline.v1"
SCHEMA_FORK = "sim_ys.time_travel_fork.v1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def capture_timeline(
    netlist_path: str | Path,
    out_dir: str | Path,
    *,
    t_stop_s: float | None = None,
    snapshot_interval_s: float | None = None,
    wfs_out: str | Path | None = None,
    binary: str | Path | None = None,
) -> dict[str, Any]:
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    dest = Path(out_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    runner = find_mna_runner(binary)
    argv = [str(runner), "--netlist", str(nl), "--save-timeline-dir", str(dest)]
    if t_stop_s is not None:
        argv.extend(["--t-stop", str(float(t_stop_s))])
    if snapshot_interval_s is not None:
        argv.extend(["--snapshot-interval", str(float(snapshot_interval_s))])
    wfs_path = Path(wfs_out).resolve() if wfs_out is not None else (dest / "timeline.wfs")
    argv.extend(["--wfs-out", str(wfs_path)])
    proc = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"capture_timeline failed (rc={proc.returncode}): {proc.stderr.strip()} {proc.stdout.strip()}")
    raw = json.loads(proc.stdout.strip().splitlines()[-1])
    index = {
        "schema": SCHEMA_TIMELINE,
        "created_at": _now_iso(),
        "netlist": str(nl),
        "netlist_sha256": _file_sha256(nl),
        "t_stop_s": raw.get("t_stop_s"),
        "snapshot_interval_s": raw.get("snapshot_interval_s"),
        "wfs_out": str(wfs_path) if wfs_path.is_file() else None,
        "elapsed_ms": raw.get("elapsed_ms"),
        "snapshots": raw.get("snapshots", []),
    }
    idx_path = dest / "timeline_index.json"
    idx_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    return index


def load_timeline_index(timeline_dir: str | Path) -> dict[str, Any]:
    idx_path = Path(timeline_dir).resolve() / "timeline_index.json"
    if not idx_path.is_file():
        raise FileNotFoundError(f"timeline_index.json not found in {timeline_dir}")
    return json.loads(idx_path.read_text(encoding="utf-8"))


def find_snapshot_before(timeline_dir: str | Path, t_target_s: float) -> dict[str, Any] | None:
    idx = load_timeline_index(timeline_dir)
    snaps = [s for s in idx.get("snapshots", []) if float(s["time_s"]) <= float(t_target_s) + 1e-15]
    if not snaps:
        return None
    snaps.sort(key=lambda s: float(s["time_s"]))
    return snaps[-1]


def _delta_table(branches: list[dict[str, Any]], baseline_id: str = "baseline") -> list[dict[str, Any]]:
    base = next((b for b in branches if b.get("id") == baseline_id), branches[0] if branches else None)
    if base is None:
        return []
    b_pm = probe_map(base)
    rows: list[dict[str, Any]] = []
    for br in branches:
        pm = probe_map(br)
        deltas: dict[str, dict[str, float | None]] = {}
        for pid, stats in pm.items():
            bs = b_pm.get(pid)
            if not bs:
                continue
            d_entry: dict[str, float | None] = {}
            for key in ("mean", "min", "max", "p2p", "rms"):
                v = stats.get(key)
                bv = bs.get(key)
                if isinstance(v, (int, float)) and isinstance(bv, (int, float)):
                    d_entry[key] = round(float(v - bv), 9)
                else:
                    d_entry[key] = None
            deltas[pid] = d_entry
        rows.append({
            "id": br.get("id"),
            "ok": bool(br.get("ok")),
            "shoot_through": br.get("shoot_through", 0),
            "isr_overruns": br.get("isr_overruns", 0),
            "recovery_time_s": br.get("recovery_time_s"),
            "wfs_out": br.get("wfs_out"),
            "deltas_vs_baseline": deltas,
        })
    return rows


def fork_from_time(
    netlist_path: str | Path,
    t_fork_s: float,
    t_stop_s: float,
    branches: list[dict[str, Any]],
    *,
    timeline_dir: str | Path | None = None,
    out_dir: str | Path | None = None,
    pool: SimDaemonPool | None = None,
    write_wfs: bool = False,
    steady_start_s: float | None = None,
    steady_stop_s: float | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    dest = Path(out_dir).resolve() if out_dir is not None else None
    if dest is not None:
        dest.mkdir(parents=True, exist_ok=True)

    prepared: list[dict[str, Any]] = []
    for idx, br in enumerate(branches):
        bcopy = dict(br)
        bcopy.setdefault("id", f"branch_{idx}")
        if write_wfs and dest is not None and not bcopy.get("wfs_out"):
            bcopy["wfs_out"] = str(dest / f"{bcopy['id']}.wfs")
        prepared.append(bcopy)

    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=workers)
    try:
        mid = active_pool.load_model(nl)["model_id"]
        used_bundle: str | None = None
        if timeline_dir is not None:
            snap_entry = find_snapshot_before(timeline_dir, t_fork_s)
            if snap_entry is not None and Path(snap_entry["bundle_path"]).is_file():
                meta = active_pool.load_tt_snap(mid, snap_entry["bundle_path"])
                used_bundle = snap_entry["bundle_path"]
                actual_fork = float(meta["t_fork_s"])
            else:
                meta = active_pool.capture_prefix(mid, t_fork_s)
                actual_fork = float(meta["t_fork_s"])
        else:
            meta = active_pool.capture_prefix(mid, t_fork_s)
            actual_fork = float(meta["t_fork_s"])

        batch = active_pool.fork_batch(
            meta["snap_id"],
            prepared,
            t_stop_s=t_stop_s,
            steady_start_s=steady_start_s if steady_start_s is not None else actual_fork,
            steady_stop_s=steady_stop_s if steady_stop_s is not None else t_stop_s,
        )
    finally:
        if own_pool:
            active_pool.close()

    report = {
        "schema": SCHEMA_FORK,
        "created_at": _now_iso(),
        "netlist": str(nl),
        "netlist_sha256": _file_sha256(nl),
        "requested_t_fork_s": float(t_fork_s),
        "actual_t_fork_s": actual_fork,
        "t_stop_s": float(t_stop_s),
        "used_bundle": used_bundle,
        "prefix_ms": meta.get("prefix_ms"),
        "batch_wall_ms": batch["wall_ms"],
        "workers": batch["workers"],
        "ok": batch["ok"],
        "failed": batch["failed"],
        "branches": batch["branches"],
        "delta_table": _delta_table(batch["branches"]),
    }

    if dest is not None:
        ledger = dest / "branches.jsonl"
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "timestamp": report["created_at"],
                "netlist": str(nl),
                "actual_t_fork_s": actual_fork,
                "t_stop_s": float(t_stop_s),
                "used_bundle": used_bundle,
                "branch_ids": [b["id"] for b in prepared],
                "ok": batch["ok"],
                "batch_wall_ms": batch["wall_ms"],
            }) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS time-travel timeline and fork engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cap = sub.add_parser("capture")
    p_cap.add_argument("netlist")
    p_cap.add_argument("--out-dir", required=True)
    p_cap.add_argument("--t-stop", type=float, default=None)
    p_cap.add_argument("--interval", type=float, default=None)
    p_cap.add_argument("--wfs-out", default=None)

    p_ls = sub.add_parser("list")
    p_ls.add_argument("timeline_dir")

    p_fk = sub.add_parser("fork")
    p_fk.add_argument("netlist")
    p_fk.add_argument("--t-fork", type=float, required=True)
    p_fk.add_argument("--t-stop", type=float, required=True)
    p_fk.add_argument("--branches-json", required=True)
    p_fk.add_argument("--timeline-dir", default=None)
    p_fk.add_argument("--out-dir", default=None)
    p_fk.add_argument("--write-wfs", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "capture":
        print(json.dumps(capture_timeline(args.netlist, args.out_dir, t_stop_s=args.t_stop, snapshot_interval_s=args.interval, wfs_out=args.wfs_out), indent=2))
        return 0
    if args.cmd == "list":
        print(json.dumps(load_timeline_index(args.timeline_dir), indent=2))
        return 0
    branches = json.loads(Path(args.branches_json).read_text(encoding="utf-8")) if Path(args.branches_json).is_file() else json.loads(args.branches_json)
    rep = fork_from_time(args.netlist, args.t_fork, args.t_stop, branches, timeline_dir=args.timeline_dir, out_dir=args.out_dir, write_wfs=args.write_wfs)
    print(json.dumps(rep, indent=2))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
