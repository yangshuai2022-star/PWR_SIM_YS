#!/usr/bin/env python3
"""S2: Resident Simulation-as-a-Service (SimDaemonWorker & SimDaemonPool).

Keeps persistent `mna_netlist_runner --daemon-stdio` worker processes alive to
eliminate subprocess spawn, JSON netlist parsing, and prefix re-simulation across
multi-branch studies, counterfactual ablations, adversarial search, and NSGA-II.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_BATCH = "sim_ys.daemon_batch.v1"


def find_mna_runner(binary: str | Path | None = None) -> Path:
    candidates: list[Path] = []
    if binary is not None:
        candidates.append(Path(binary))
    env_bin = os.environ.get("SIM_YS_MNA_RUNNER")
    if env_bin:
        candidates.append(Path(env_bin))
    exe = "mna_netlist_runner.exe" if os.name == "nt" else "mna_netlist_runner"
    candidates.extend([
        ROOT / "build_cmake" / "bin" / exe,
        ROOT / "build_cmake" / "bin" / "Release" / exe,
        ROOT / "build" / exe,
    ])
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise FileNotFoundError(
        "mna_netlist_runner binary not found; build it with `cmake --build build_cmake --target mna_netlist_runner`"
    )


def _canonical_hash(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


class SimDaemonWorker:
    """Single resident `mna_netlist_runner --daemon-stdio` worker process."""

    def __init__(self, binary: Path | None = None, *, worker_id: int = 0) -> None:
        self.binary = find_mna_runner(binary)
        self.worker_id = worker_id
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._loaded_models: dict[str, dict[str, Any]] = {}
        self._loaded_snaps: dict[str, dict[str, Any]] = {}
        self._start()

    def _start(self) -> None:
        self._proc = subprocess.Popen(
            [str(self.binary), "--daemon-stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(ROOT),
        )

    def _ensure_alive(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._loaded_snaps.clear()
            saved_models = dict(self._loaded_models)
            self._loaded_models.clear()
            self._start()
            for mid, spec in saved_models.items():
                self._raw_send({
                    "cmd": "load_model",
                    "model_id": mid,
                    "netlist": spec["netlist"],
                    **({"ctrl_plugin": spec["ctrl_plugin"]} if spec.get("ctrl_plugin") else {}),
                    **({"pwl_accel": spec["pwl_accel"]} if spec.get("pwl_accel") is not None else {}),
                })
                self._loaded_models[mid] = spec
        assert self._proc is not None
        return self._proc

    def _raw_send(self, payload: dict[str, Any], timeout_s: float = 300.0) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("SimDaemonWorker process is not running")
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        proc.stdin.write(line)
        proc.stdin.flush()
        resp_line = proc.stdout.readline()
        if not resp_line:
            rc = proc.poll()
            stderr = ""
            if proc.stderr is not None:
                try:
                    stderr = proc.stderr.read()
                except Exception:
                    stderr = ""
            raise RuntimeError(f"SimDaemonWorker[{self.worker_id}] EOF (exit={rc}): {stderr.strip()}")
        return json.loads(resp_line)

    def send(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            try:
                proc = self._ensure_alive()
                resp = self._raw_send(payload)
            except (BrokenPipeError, OSError, RuntimeError):
                if payload.get("cmd") == "shutdown":
                    return {"ok": True, "bye": True}
                # One clean restart retry for transient crashes
                self.close_unlocked()
                self._ensure_alive()
                resp = self._raw_send(payload)
            cmd = payload.get("cmd")
            if cmd == "load_model" and resp.get("ok"):
                self._loaded_models[payload["model_id"]] = {
                    "netlist": payload["netlist"],
                    "ctrl_plugin": payload.get("ctrl_plugin"),
                    "pwl_accel": payload.get("pwl_accel"),
                }
            elif cmd in ("capture_prefix", "load_tt_snap") and resp.get("ok"):
                if cmd == "capture_prefix":
                    mid = payload.get("model_id")
                    stale_snaps = [k for k, v in self._loaded_snaps.items() if v.get("model_id") == mid]
                    for k in stale_snaps:
                        self._loaded_snaps.pop(k, None)
                self._loaded_snaps[payload["snap_id"]] = {
                    "model_id": payload["model_id"],
                    "t_fork_s": resp.get("t_fork_s"),
                }
            elif cmd == "evict_snap":
                self._loaded_snaps.pop(payload.get("snap_id", ""), None)
            return resp

    def close_unlocked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write('{"cmd":"shutdown"}\n')
                proc.stdin.flush()
                proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass

    def close(self) -> None:
        with self._lock:
            self.close_unlocked()


class SimDaemonPool:
    """Thread-safe pool of resident C99 `mna_netlist_runner` daemons."""

    def __init__(self, workers: int | None = None, *, binary: str | Path | None = None) -> None:
        self.binary = find_mna_runner(binary)
        n = workers if workers is not None else min(4, max(1, os.cpu_count() or 2))
        self.worker_count = max(1, int(n))
        self.workers = [SimDaemonWorker(self.binary, worker_id=i) for i in range(self.worker_count)]
        self._models: dict[str, str] = {}
        self._path_to_model: dict[str, str] = {}
        self._snap_cache: dict[tuple[str, float, str], dict[str, Any]] = {}
        self._rr = 0
        self._lock = threading.Lock()
        self._temp_dir = tempfile.TemporaryDirectory(prefix="sim_ys_daemon_")
        self._executor = ThreadPoolExecutor(max_workers=self.worker_count)

    def __enter__(self) -> SimDaemonPool:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        self._executor.shutdown(wait=True)
        for w in self.workers:
            w.close()
        self._temp_dir.cleanup()

    def ping(self) -> dict[str, Any]:
        resps = [w.send({"cmd": "ping"}) for w in self.workers]
        return {
            "ok": all(r.get("ok") for r in resps),
            "workers": len(resps),
            "binary": str(self.binary),
            "responses": resps,
        }

    def _resolve_model(
        self,
        netlist_or_model_id: str | Path,
        *,
        ctrl_plugin: str | None = None,
        pwl_accel: bool | None = None,
    ) -> str:
        s = str(netlist_or_model_id)
        if s in self._models:
            return s
        p = Path(s)
        if not p.is_file():
            candidate = ROOT / s
            if candidate.is_file():
                p = candidate
            else:
                raise FileNotFoundError(f"Unknown model_id or netlist file: {netlist_or_model_id}")
        return self.load_model(p, ctrl_plugin=ctrl_plugin, pwl_accel=pwl_accel)["model_id"]

    def load_model(
        self,
        netlist_path: str | Path,
        model_id: str | None = None,
        *,
        ctrl_plugin: str | None = None,
        pwl_accel: bool | None = None,
    ) -> dict[str, Any]:
        resolved = Path(netlist_path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Netlist not found: {resolved}")
        key = f"{resolved}|{ctrl_plugin or ''}|{pwl_accel}"
        if model_id is None:
            if key in self._path_to_model:
                return {"ok": True, "model_id": self._path_to_model[key], "cached": True, "netlist": str(resolved)}
            model_id = f"m_{_canonical_hash(key)}"
        payload: dict[str, Any] = {
            "cmd": "load_model",
            "model_id": model_id,
            "netlist": str(resolved),
        }
        if ctrl_plugin:
            payload["ctrl_plugin"] = str(Path(ctrl_plugin).resolve())
        if pwl_accel is not None:
            payload["pwl_accel"] = bool(pwl_accel)
        futs = [self._executor.submit(w.send, payload) for w in self.workers]
        resps = [f.result() for f in futs]
        if not all(r.get("ok") for r in resps):
            raise RuntimeError(f"load_model failed on one or more workers: {resps}")
        self._models[model_id] = str(resolved)
        self._path_to_model[key] = model_id
        # Evict cached snaps for overwritten model_id
        stale = [k for k in self._snap_cache if k[0] == model_id]
        for k in stale:
            self._snap_cache.pop(k, None)
        return {
            "ok": True,
            "model_id": model_id,
            "netlist": str(resolved),
            "t_stop_s": resps[0].get("t_stop_s"),
            "workers": self.worker_count,
        }

    def capture_prefix(
        self,
        model_id_or_path: str | Path,
        t_fork_s: float,
        *,
        snap_id: str | None = None,
        intervention: dict[str, Any] | None = None,
        wfs_out: str | Path | None = None,
        save_tt: str | Path | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        mid = self._resolve_model(model_id_or_path)
        iv_hash = _canonical_hash(intervention or {})
        cache_key = (mid, round(float(t_fork_s), 15), iv_hash)
        if use_cache and wfs_out is None and save_tt is None and cache_key in self._snap_cache:
            cached = dict(self._snap_cache[cache_key])
            cached["cached"] = True
            return cached

        sid = snap_id or f"s_{_canonical_hash([mid, float(t_fork_s), iv_hash, time.monotonic_ns()])}"
        temp_tt: Path | None = None
        if save_tt is not None:
            tt_path = Path(save_tt).resolve()
            tt_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            temp_tt = Path(self._temp_dir.name) / f"{sid}.sytt1"
            tt_path = temp_tt

        try:
            payload: dict[str, Any] = {
                "cmd": "capture_prefix",
                "model_id": mid,
                "snap_id": sid,
                "t_stop_s": float(t_fork_s),
                "save_tt": str(tt_path),
            }
            if intervention:
                payload["intervention"] = intervention
            if wfs_out is not None:
                payload["wfs_out"] = str(Path(wfs_out).resolve())
            t0 = time.perf_counter()
            r0 = self.workers[0].send(payload)
            if not r0.get("ok"):
                raise RuntimeError(f"capture_prefix failed: {r0}")

            stale_keys = [k for k in self._snap_cache if k[0] == mid]
            for k in stale_keys:
                old_meta = self._snap_cache.pop(k, None)
                old_sid = old_meta.get("snap_id") if isinstance(old_meta, dict) else None
                if old_sid and old_sid != sid:
                    ev_payload = {"cmd": "evict_snap", "snap_id": old_sid}
                    for w in self.workers[1:]:
                        try:
                            w.send(ev_payload)
                        except Exception:
                            pass

            # Broadcast SYTT1 bundle to workers 1..W-1 in parallel
            if self.worker_count > 1:
                ld_payload = {
                    "cmd": "load_tt_snap",
                    "model_id": mid,
                    "snap_id": sid,
                    "bundle_path": str(tt_path),
                }
                futs = [self._executor.submit(w.send, ld_payload) for w in self.workers[1:]]
                lres = [f.result() for f in futs]
                if not all(r.get("ok") for r in lres):
                    raise RuntimeError(f"load_tt_snap broadcast failed: {lres}")
            wall_ms = (time.perf_counter() - t0) * 1000.0
            meta = {
                "ok": True,
                "model_id": mid,
                "snap_id": sid,
                "t_fork_s": r0.get("t_fork_s", float(t_fork_s)),
                "prefix_ms": r0.get("prefix_ms", wall_ms),
                "broadcast_ms": wall_ms,
                "save_tt": str(tt_path) if save_tt is not None else None,
                "cached": False,
            }
            if use_cache:
                self._snap_cache[cache_key] = meta
            return meta
        finally:
            if temp_tt is not None and temp_tt.exists():
                try:
                    temp_tt.unlink()
                except OSError:
                    pass

    def load_tt_snap(self, model_id_or_path: str | Path, bundle_path: str | Path, *, snap_id: str | None = None) -> dict[str, Any]:
        mid = self._resolve_model(model_id_or_path)
        bp = Path(bundle_path).resolve()
        if not bp.is_file():
            raise FileNotFoundError(f"SYTT1 bundle not found: {bp}")
        sid = snap_id or f"tt_{_canonical_hash([mid, str(bp), bp.stat().st_mtime_ns])}"
        payload = {
            "cmd": "load_tt_snap",
            "model_id": mid,
            "snap_id": sid,
            "bundle_path": str(bp),
        }
        futs = [self._executor.submit(w.send, payload) for w in self.workers]
        resps = [f.result() for f in futs]
        if not all(r.get("ok") for r in resps):
            raise RuntimeError(f"load_tt_snap failed: {resps}")
        return {"ok": True, "model_id": mid, "snap_id": sid, "t_fork_s": resps[0].get("t_fork_s"), "bundle_path": str(bp)}

    def evict_snap(self, snap_id: str) -> None:
        payload = {"cmd": "evict_snap", "snap_id": snap_id}
        for w in self.workers:
            try:
                w.send(payload)
            except Exception:
                pass
        stale = [k for k, v in self._snap_cache.items() if v.get("snap_id") == snap_id]
        for k in stale:
            self._snap_cache.pop(k, None)

    def fork_batch(
        self,
        snap_id: str,
        branches: list[dict[str, Any]],
        *,
        t_stop_s: float | None = None,
        steady_start_s: float | None = None,
        steady_stop_s: float | None = None,
    ) -> dict[str, Any]:
        if not branches:
            return {
                "schema": SCHEMA_BATCH,
                "ok": True,
                "workers": self.worker_count,
                "wall_ms": 0.0,
                "failed": 0,
                "branches": [],
            }
        indexed = list(enumerate(branches))
        active_w = min(self.worker_count, len(indexed))
        shards: list[list[tuple[int, dict[str, Any]]]] = [[] for _ in range(active_w)]
        for pos, item in enumerate(indexed):
            shards[pos % active_w].append(item)

        def _run_shard(w_idx: int, shard: list[tuple[int, dict[str, Any]]]) -> tuple[dict[str, Any], list[tuple[int, dict[str, Any]]]]:
            payload: dict[str, Any] = {
                "cmd": "fork_batch",
                "snap_id": snap_id,
                "branches": [b for _, b in shard],
            }
            if t_stop_s is not None:
                payload["t_stop_s"] = float(t_stop_s)
            if steady_start_s is not None:
                payload["steady_start_s"] = float(steady_start_s)
            if steady_stop_s is not None:
                payload["steady_stop_s"] = float(steady_stop_s)
            resp = self.workers[w_idx].send(payload)
            if not resp.get("ok"):
                raise RuntimeError(f"fork_batch worker {w_idx} failed: {resp}")
            out_pairs = [(shard[j][0], resp["branches"][j]) for j in range(len(shard))]
            return resp, out_pairs

        t0 = time.perf_counter()
        futs = [self._executor.submit(_run_shard, idx, shard) for idx, shard in enumerate(shards)]
        ordered: list[dict[str, Any] | None] = [None] * len(branches)
        t_fork_ret = None
        t_stop_ret = t_stop_s
        for f in futs:
            resp, pairs = f.result()
            if t_fork_ret is None:
                t_fork_ret = resp.get("t_fork_s")
            if t_stop_ret is None:
                t_stop_ret = resp.get("t_stop_s")
            for orig_i, b_res in pairs:
                ordered[orig_i] = b_res
        wall_ms = (time.perf_counter() - t0) * 1000.0
        results = [r for r in ordered if r is not None]
        failed = sum(1 for r in results if not r.get("ok"))
        return {
            "schema": SCHEMA_BATCH,
            "ok": failed == 0,
            "t_fork_s": t_fork_ret,
            "t_stop_s": t_stop_ret,
            "wall_ms": round(wall_ms, 3),
            "workers": active_w,
            "count": len(results),
            "failed": failed,
            "branches": results,
        }

    def run_cold(
        self,
        netlist_or_model_id: str | Path,
        *,
        t_stop_s: float | None = None,
        intervention: dict[str, Any] | None = None,
        overrides: dict[str, Any] | None = None,
        wfs_out: str | Path | None = None,
        save_tt: str | Path | None = None,
        steady_start_s: float | None = None,
        steady_stop_s: float | None = None,
        worker_idx: int | None = None,
    ) -> dict[str, Any]:
        mid = self._resolve_model(netlist_or_model_id)
        merged_iv: dict[str, Any] = {}
        if overrides:
            merged_iv.update(overrides)
        if intervention:
            merged_iv.update(intervention)
        payload: dict[str, Any] = {"cmd": "run_cold", "model_id": mid}
        if t_stop_s is not None:
            payload["t_stop_s"] = float(t_stop_s)
        if steady_start_s is not None:
            payload["steady_start_s"] = float(steady_start_s)
        if steady_stop_s is not None:
            payload["steady_stop_s"] = float(steady_stop_s)
        if merged_iv:
            payload["intervention"] = merged_iv
        if wfs_out is not None:
            payload["wfs_out"] = str(Path(wfs_out).resolve())
        if save_tt is not None:
            tt_p = Path(save_tt).resolve()
            tt_p.parent.mkdir(parents=True, exist_ok=True)
            payload["save_tt"] = str(tt_p)
        if worker_idx is None:
            with self._lock:
                worker_idx = self._rr % self.worker_count
                self._rr += 1
        return self.workers[worker_idx].send(payload)

    def run_cold_batch(
        self,
        netlist_or_model_id: str | Path,
        jobs: list[dict[str, Any]],
        *,
        t_stop_s: float | None = None,
        steady_start_s: float | None = None,
        steady_stop_s: float | None = None,
    ) -> list[dict[str, Any]]:
        if not jobs:
            return []
        mid = self._resolve_model(netlist_or_model_id)
        futs = []
        for idx, job in enumerate(jobs):
            futs.append(
                self._executor.submit(
                    self.run_cold,
                    mid,
                    t_stop_s=job.get("t_stop_s", t_stop_s),
                    intervention=job.get("intervention"),
                    overrides=job.get("overrides"),
                    wfs_out=job.get("wfs_out"),
                    steady_start_s=job.get("steady_start_s", steady_start_s),
                    steady_stop_s=job.get("steady_stop_s", steady_stop_s),
                    worker_idx=idx % self.worker_count,
                )
            )
        results: list[dict[str, Any]] = []
        for job, fut in zip(jobs, futs):
            res = fut.result()
            if "id" in job:
                res["id"] = job["id"]
            results.append(res)
        return results


def probe_map(run_result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in run_result.get("probes", []) if isinstance(p, dict) and "id" in p}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS resident simulation daemon pool")
    parser.add_argument("--workers", type=int, default=min(4, max(1, os.cpu_count() or 2)))
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ping")
    p_run = sub.add_parser("run")
    p_run.add_argument("netlist")
    p_run.add_argument("--t-stop", type=float, default=None)
    p_run.add_argument("--intervention", type=str, default=None)
    p_run.add_argument("--wfs-out", type=str, default=None)
    args = parser.parse_args(argv)
    with SimDaemonPool(workers=args.workers) as pool:
        if args.cmd == "ping":
            print(json.dumps(pool.ping(), indent=2))
            return 0
        iv = json.loads(args.intervention) if args.intervention else None
        res = pool.run_cold(args.netlist, t_stop_s=args.t_stop, intervention=iv, wfs_out=args.wfs_out)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
