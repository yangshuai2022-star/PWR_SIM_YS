#!/usr/bin/env python3
"""AI-Native 4-level progressive context layer for SIM_YS CLI and Agents.

Prevents large `.wfs` waveforms (tens of MB / millions of samples) from
flooding LLM context windows by separating observation into budgeted tiers:

- L0 ``brief``   (<= 3.5 KB): verdict, solver trust, ranked ROIs (fault /
                              transient / steady / startup), fault & steady
                              digests, and exact next drill-down commands.
- L1 ``inspect`` (<= 4.0 KB): stats, gate summary (no raw edge arrays),
                              capped causal events (<= 16), cycle-by-cycle
                              trends, and compact Unicode sparkline + envelope
                              sketch for a single ROI or explicit window.
- L2 ``slice``   (<= 6.0 KB): peak-preserving downsampled columnar samples
                              (<= 256 points) via SignalPyramid / extrema.
- ``diff``       (<= 3.0 KB): delta-only comparison between baseline & candidate
                              runs/archives (verdict, trust, top metric shifts,
                              new/resolved ROIs).
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any
from zipfile import ZipFile

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.analyze_wfs import (
    _channel_stats,
    _gate_pair_common_axis,
    _gate_report,
    _load_wfs,
    _window_samples,
)

SPARK_BLOCKS = "▁▂▃▄▅▆▇█"
PRIMARY_TOKENS = (
    "vout",
    "il",
    "i_l",
    "vin",
    "vds",
    "ids",
    "iout",
    "pwm_h",
    "pwm_l",
    "duty",
    "vsw",
    "vc",
    "vbus",
)
MAX_INSPECT_EVENTS = 16


def compact_json(doc: dict[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def round_compact(obj: Any, sig: int = 6) -> Any:
    """Recursively round floats to ``sig`` significant figures; map NaN/inf to None."""
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return obj
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        if not math.isfinite(v):
            return None
        if v == 0.0:
            return 0.0
        return float(f"{v:.{sig}g}")
    if isinstance(obj, dict):
        return {str(k): round_compact(v, sig) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [round_compact(x, sig) for x in obj]
    return obj


def enforce_budget(
    doc: dict[str, Any],
    max_bytes: int,
    *,
    trim_order: tuple[str, ...] = (),
    expand_hint: str = "",
) -> dict[str, Any]:
    """Enforce a hard UTF-8 compact JSON byte budget on ``doc``."""
    max_bytes = max(512, int(max_bytes))
    out = round_compact(dict(doc))
    omitted: list[str] = []

    def _measure(payload: dict[str, Any]) -> int:
        return len(compact_json(payload).encode("utf-8"))

    out["_budget"] = {
        "bytes": 0,
        "max_bytes": max_bytes,
        "est_tokens": 0,
        "truncated": False,
        "omitted": omitted,
    }
    if expand_hint:
        out["_budget"]["expand_hint"] = expand_hint

    size = _measure(out)
    if size > max_bytes:
        # Phase 1: shrink list fields cleanly before dropping whole optional keys.
        for key in trim_order:
            if size <= max_bytes:
                break
            val = out.get(key)
            if isinstance(val, list) and len(val) > 3:
                out[key] = val[:3]
                omitted.append(f"{key}[3..{len(val) - 1}]")
                size = _measure(out)
            elif isinstance(val, dict) and len(val) > 4:
                trimmed_keys = list(val.keys())[4:]
                out[key] = {k: val[k] for k in list(val.keys())[:4]}
                omitted.append(f"{key}:+{len(trimmed_keys)}")
                size = _measure(out)

        # Phase 2: drop optional keys in priority order.
        for key in trim_order:
            if size <= max_bytes:
                break
            if key in out:
                del out[key]
                omitted.append(key)
                size = _measure(out)

        # Phase 3: shrink sparklines / sketches / series arrays if still over budget.
        if size > max_bytes and isinstance(out.get("sketches"), dict):
            for k in list(out["sketches"].keys()):
                if size <= max_bytes:
                    break
                del out["sketches"][k]
                omitted.append(f"sketches.{k}")
                size = _measure(out)
        if size > max_bytes and isinstance(out.get("series"), dict):
            series = out["series"]
            t_arr = out.get("t_rel_us")
            cur_len = len(t_arr) if isinstance(t_arr, list) else 0
            while size > max_bytes and cur_len > 8:
                new_len = max(8, cur_len // 2)
                idx = np.unique(np.linspace(0, cur_len - 1, new_len).round().astype(int))
                if isinstance(t_arr, list):
                    out["t_rel_us"] = [t_arr[i] for i in idx]
                for sk, sv in list(series.items()):
                    if isinstance(sv, list) and len(sv) == cur_len:
                        series[sk] = [sv[i] for i in idx]
                cur_len = len(idx)
                out["returned_points"] = cur_len
                if "series_downsampled" not in omitted:
                    omitted.append("series_downsampled")
                size = _measure(out)

    # Final exact measurement including updated _budget object itself.
    out["_budget"]["truncated"] = bool(omitted)
    out["_budget"]["omitted"] = omitted
    for _ in range(3):
        size = _measure(out)
        out["_budget"]["bytes"] = size
        out["_budget"]["est_tokens"] = int(round(size / 4.0))
    return out


def _read_trace(wfs_path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    name = "dsp_event_trace.json"
    member = next(
        (a["member"] for a in manifest.get("attachments", []) if a.get("name") == name),
        name,
    )
    with ZipFile(wfs_path, "r") as zf:
        if member not in zf.namelist():
            return {}
        try:
            return json.loads(zf.read(member))
        except (ValueError, UnicodeDecodeError):
            return {}


def _resolve_crime_scene(target_path: str | Path, wfs_path: Path | None) -> dict[str, Any] | None:
    from tools.run_registry import resolve_run_handle

    rec = resolve_run_handle(str(target_path))
    candidates: list[Path] = []
    if rec and rec.get("crime_scene_path"):
        candidates.append(Path(rec["crime_scene_path"]))
    if wfs_path is not None:
        candidates.append(Path(f"{wfs_path}.crime_scene.json"))
    p = Path(target_path)
    if p.suffix.lower() == ".json" and p.is_file():
        candidates.insert(0, p)
    for cand in candidates:
        if cand.is_file():
            try:
                doc = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(doc, dict) and doc.get("schema") == "sim_ys.crime_scene.v1":
                    return doc
            except (OSError, ValueError):
                pass
    return None


def _resolve_wfs_path(target_path: str | Path) -> Path:
    from tools.run_registry import list_runs, resolve_run_handle

    raw = str(target_path).strip()
    if raw.startswith(("run:", "@")) or raw in ("latest", "prev"):
        rec = resolve_run_handle(raw)
        if rec is None:
            recent = [r["run_id"] for r in list_runs(5)]
            raise ValueError(f"Unknown run handle {raw!r}. Recent handles: {', '.join(recent) or 'none'}")
        wp = rec.get("wfs_path")
        if not wp or not Path(wp).is_file():
            raise FileNotFoundError(f"Run {rec['run_id']} has no .wfs archive (verdict={rec.get('verdict')})")
        return Path(wp).resolve()
    return Path(target_path).expanduser().resolve()


def _resolve_target(target_path: str | Path) -> tuple[Path | None, dict[str, Any] | None]:
    """Resolve `run:<id>`, `.wfs`, `diagnosis.json`, or run directory -> ``(wfs_path, diagnosis_dict)``."""
    from tools.run_registry import list_runs, resolve_run_handle

    raw = str(target_path).strip()
    rec = resolve_run_handle(raw)
    if rec is not None:
        wp = Path(rec["wfs_path"]) if rec.get("wfs_path") and Path(rec["wfs_path"]).is_file() else None
        diag = None
        if rec.get("diagnosis_path") and Path(rec["diagnosis_path"]).is_file():
            try:
                diag = json.loads(Path(rec["diagnosis_path"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                diag = None
        if diag is None and rec.get("verdict"):
            diag = {
                "verdict": rec.get("verdict"),
                "solver_trust": {"status": rec.get("solver_trust") or "UNKNOWN"},
            }
        return wp, diag
    if raw.startswith(("run:", "@")) or raw in ("latest", "prev"):
        recent = [r["run_id"] for r in list_runs(5)]
        raise ValueError(f"Unknown run handle {raw!r}. Recent handles: {', '.join(recent) or 'none'}")

    p = Path(target_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"Target not found: {p}")

    if p.is_dir():
        diag_file = p / "diagnosis.json"
        if not diag_file.is_file():
            # Check matrix summary or nested scenario directory.
            matrix_file = p / "matrix_summary.json"
            if matrix_file.is_file():
                mat = json.loads(matrix_file.read_text(encoding="utf-8"))
                for sc in mat.get("scenarios", []):
                    dp = sc.get("diagnosis_path")
                    if dp and Path(dp).is_file():
                        diag_file = Path(dp)
                        break
        diagnosis = json.loads(diag_file.read_text(encoding="utf-8")) if diag_file.is_file() else None
        wfs_path: Path | None = None
        if diagnosis:
            wp = diagnosis.get("artifacts", {}).get("wfs_path")
            if wp:
                cand = Path(wp)
                if not cand.is_absolute():
                    cand = (diag_file.parent / cand).resolve()
                if cand.is_file():
                    wfs_path = cand
        if wfs_path is None:
            wfs_hits = sorted(p.glob("*.wfs")) or sorted(p.glob("*/*.wfs"))
            if wfs_hits:
                wfs_path = wfs_hits[0]
        return wfs_path, diagnosis

    if p.suffix.lower() == ".json":
        doc = json.loads(p.read_text(encoding="utf-8"))
        wp = doc.get("artifacts", {}).get("wfs_path") if isinstance(doc, dict) else None
        wfs_path = None
        if wp:
            cand = Path(wp)
            if not cand.is_absolute():
                cand = (p.parent / cand).resolve()
            if cand.is_file():
                wfs_path = cand
        return wfs_path, doc if isinstance(doc, dict) else None

    if p.suffix.lower() == ".wfs":
        sibling_diag = p.parent / "diagnosis.json"
        diagnosis = None
        if sibling_diag.is_file():
            try:
                diagnosis = json.loads(sibling_diag.read_text(encoding="utf-8"))
            except ValueError:
                diagnosis = None
        return p, diagnosis

    raise ValueError(f"Unsupported target format: {p.name} (expected .wfs, .json, or run directory)")


def _signal_priority(entry: dict[str, Any]) -> tuple[int, str]:
    sid = entry["id"].lower()
    short = sid.rsplit(".", 1)[-1]
    for rank, token in enumerate(PRIMARY_TOKENS):
        if short == token or short.startswith(token + "_") or short.startswith(token):
            return (rank, sid)
    return (len(PRIMARY_TOKENS) + 1, sid)


def select_primary_signals(entries: list[dict[str, Any]], max_count: int = 6) -> list[str]:
    """Choose the most informative electrical/gate channels first."""
    ranked = sorted(entries, key=_signal_priority)
    selected = [e["id"] for e in ranked[:max_count]]
    return selected


def _is_step_entry(entry: dict[str, Any], arr: np.ndarray) -> bool:
    if "kind" in entry:
        return entry["kind"] == "step"
    if "is_step" in entry:
        return bool(entry["is_step"])
    return arr.dtype.kind in "bui"


def _archive_span(axes: dict[str, np.ndarray]) -> tuple[float, float]:
    t0 = min(float(t[0]) for t in axes.values() if t.size)
    t1 = max(float(t[-1]) for t in axes.values() if t.size)
    return t0, t1


def _find_gate_pairs(entries: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    pairs = []
    for high in sorted(entries):
        if high.endswith("_h"):
            low = high[:-2] + "_l"
            if low in entries:
                pairs.append((high, low))
    return pairs


def _detect_switching_freq_hz(
    entries: dict[str, dict[str, Any]],
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    t_start: float,
    t_stop: float,
) -> float | None:
    gate_key = next((k for k in entries if k.endswith("_h") or "pwm" in k.lower()), None)
    if gate_key is None:
        return None
    t = axes[entries[gate_key]["axis"]]
    y = signals[gate_key]
    i0, i1 = int(t.searchsorted(t_start)), int(t.searchsorted(t_stop, side="right"))
    if i1 - i0 < 4:
        return None
    ts, ys = t[i0:i1], y[i0:i1]
    hi, lo = float(np.max(ys)), float(np.min(ys))
    if hi <= lo:
        return None
    thr = 0.5 * (hi + lo)
    b = ys > thr
    rises = ts[np.flatnonzero((~b[:-1]) & b[1:]) + 1]
    if rises.size < 2 or rises[-1] <= rises[0]:
        return None
    return float((rises.size - 1) / (rises[-1] - rises[0]))


def _clip_win(lo: float, hi: float, t0: float, t1: float) -> tuple[float, float]:
    lo_c = max(t0, float(lo))
    hi_c = min(t1, float(hi))
    if hi_c <= lo_c:
        return t0, min(t1, t0 + max(1e-6, (t1 - t0) * 0.05))
    return lo_c, hi_c


def detect_rois(
    wfs_path: Path,
    *,
    diagnosis: dict[str, Any] | None = None,
    manifest: dict[str, Any] | None = None,
    axes: dict[str, np.ndarray] | None = None,
    signals: dict[str, np.ndarray] | None = None,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Detect and rank Regions of Interest (ROIs) in a waveform archive."""
    if manifest is None or axes is None or signals is None:
        manifest, axes, signals = _load_wfs(wfs_path)
    if trace is None:
        trace = _read_trace(wfs_path, manifest)

    entries = {e["id"]: e for e in manifest["signals"]}
    t0, t1 = _archive_span(axes)
    span = max(0.0, t1 - t0)
    rois: list[dict[str, Any]] = []

    # 1. Critical: Gate shoot-through overlap
    for high, low in _find_gate_pairs(entries):
        th, tl = axes[entries[high]["axis"]], axes[entries[low]["axis"]]
        sh, sl = signals[high], signals[low]
        gw0, gw1 = max(float(th[0]), float(tl[0])), min(float(th[-1]), float(tl[-1]))
        if gw1 <= gw0:
            continue
        times, hc, lc = _gate_pair_common_axis(th, sh, tl, sl, gw0, gw1)
        overlap_idx = np.flatnonzero((hc > 0.5) & (lc > 0.5))
        if overlap_idx.size:
            t_first = float(times[int(overlap_idx[0])])
            lo, hi = _clip_win(t_first - 25e-6, t_first + 25e-6, t0, t1)
            rois.append(
                {
                    "id": "fault_shoot_through",
                    "kind": "fault",
                    "severity": "critical",
                    "t_start_s": lo,
                    "t_stop_s": hi,
                    "t_anchor_s": t_first,
                    "reason": f"{high}/{low} overlap ({int(overlap_idx.size)} samples, first @ {t_first:.6g} s)",
                }
            )
            break

    # 2. Critical: Solver step collapse / rejection burst
    step_key = next((k for k in ("diag/step_h_s", "step_h_s") if k in signals and signals[k].size), None)
    rej_key = next((k for k in ("diag/rejected", "rejected_before") if k in signals and signals[k].size), None)
    if step_key is not None:
        st_arr = signals[step_key]
        st_t = axes[entries[step_key]["axis"]]
        min_idx = int(np.argmin(st_arr))
        min_h = float(st_arr[min_idx])
        if min_h < 1e-11:
            t_bad = float(st_t[min_idx])
            lo, hi = _clip_win(t_bad - 25e-6, t_bad + 25e-6, t0, t1)
            rois.append(
                {
                    "id": "fault_solver",
                    "kind": "fault",
                    "severity": "critical",
                    "t_start_s": lo,
                    "t_stop_s": hi,
                    "t_anchor_s": t_bad,
                    "reason": f"solver step collapse min_h={min_h:.3e} s @ {t_bad:.6g} s",
                }
            )
    if rej_key is not None and not any(r["id"] == "fault_solver" for r in rois):
        rj_arr = signals[rej_key]
        rj_t = axes[entries[rej_key]["axis"]]
        nz = np.flatnonzero(rj_arr > 0)
        if nz.size:
            worst = int(nz[int(np.argmax(rj_arr[nz]))])
            t_bad = float(rj_t[worst])
            lo, hi = _clip_win(t_bad - 25e-6, t_bad + 25e-6, t0, t1)
            rois.append(
                {
                    "id": "fault_solver",
                    "kind": "fault",
                    "severity": "critical",
                    "t_start_s": lo,
                    "t_stop_s": hi,
                    "t_anchor_s": t_bad,
                    "reason": f"solver rejections={int(np.sum(rj_arr))} (peak @ {t_bad:.6g} s)",
                }
            )

    # 3. High: First fault / trip / overrun event from DSP trace
    fault_tokens = ("fault", "trip", "overrun", "ocp", "ovp", "uvp", "otp", "ost", "cbc", "error")
    for ev in sorted(trace.get("events", []), key=lambda e: e.get("t_s", 0.0)):
        label = " ".join(str(ev.get(k, "")) for k in ("kind", "type", "source", "msg", "detail")).lower()
        if any(tok in label for tok in fault_tokens) and ev.get("t_s") is not None:
            t_ev = float(ev["t_s"])
            lo, hi = _clip_win(t_ev - 25e-6, t_ev + 25e-6, t0, t1)
            rois.append(
                {
                    "id": "fault_event",
                    "kind": "fault",
                    "severity": "high",
                    "t_start_s": lo,
                    "t_stop_s": hi,
                    "t_anchor_s": t_ev,
                    "reason": f"DSP event @ {t_ev:.6g} s: {str(ev.get('kind') or ev.get('type') or 'fault')}",
                }
            )
            break

    # 4. High: First failed assertion window from diagnosis.json
    if diagnosis:
        for a in diagnosis.get("assertions", []):
            if a.get("status") in ("FAIL", "FAIL_SPEC", "FAIL_SAFETY", "FAIL_SOLVER"):
                win = a.get("window_s") or diagnosis.get("suggested_zoom_windows", [None])[0]
                if isinstance(win, dict) and "t_start_s" in win and "t_stop_s" in win:
                    lo, hi = _clip_win(win["t_start_s"], win["t_stop_s"], t0, t1)
                elif isinstance(win, (list, tuple)) and len(win) == 2:
                    lo, hi = _clip_win(win[0], win[1], t0, t1)
                else:
                    lo, hi = _clip_win(t0 + span * 0.5, t1, t0, t1)
                rois.append(
                    {
                        "id": "fault_assertion",
                        "kind": "fault",
                        "severity": "high",
                        "t_start_s": lo,
                        "t_stop_s": hi,
                        "reason": f"failed assertion {a.get('id', a.get('metric', 'unknown'))}",
                    }
                )
                break

    # Determine steady window (from diagnosis if present, else last 15%).
    steady_lo, steady_hi = _clip_win(t1 - 0.15 * span, t1, t0, t1)
    if diagnosis and isinstance(diagnosis.get("steady_window_s"), (list, tuple)) and len(diagnosis["steady_window_s"]) == 2:
        steady_lo, steady_hi = _clip_win(diagnosis["steady_window_s"][0], diagnosis["steady_window_s"][1], t0, t1)

    # 5. Medium: Largest transient deviation from steady mean (excluding initial 5% startup).
    primary_analog = next(
        (k for k in ("vout_v", "vout", "il_a", "il") if k in signals),
        next((k for k in select_primary_signals(list(entries.values()), 8) if not _is_step_entry(entries[k], signals[k])), None),
    )
    if primary_analog is not None and span > 0:
        pt = axes[entries[primary_analog]["axis"]]
        py = signals[primary_analog].astype(np.float64, copy=False)
        smask = (pt >= steady_lo) & (pt <= steady_hi)
        if np.any(smask):
            steady_mean = float(np.mean(py[smask]))
            search_lo = t0 + 0.05 * span
            sr_mask = pt >= search_lo
            if np.any(sr_mask):
                sr_idx = np.flatnonzero(sr_mask)
                dev = np.abs(py[sr_idx] - steady_mean)
                best_pos = int(sr_idx[int(np.argmax(dev))])
                max_dev = float(dev.max())
                steady_p2p = float(np.ptp(py[smask]))
                if max_dev > max(steady_p2p * 1.5, 1e-3):
                    t_pk = float(pt[best_pos])
                    lo, hi = _clip_win(t_pk - 0.04 * span, t_pk + 0.06 * span, t0, t1)
                    rois.append(
                        {
                            "id": "transient_peak",
                            "kind": "transient",
                            "severity": "medium",
                            "t_start_s": lo,
                            "t_stop_s": hi,
                            "t_anchor_s": t_pk,
                            "reason": f"{primary_analog} peak deviation {max_dev:.4g} from steady mean {steady_mean:.4g} @ {t_pk:.6g} s",
                        }
                    )

    # 6. Info: Steady-state window
    rois.append(
        {
            "id": "steady_state",
            "kind": "steady",
            "severity": "info",
            "t_start_s": steady_lo,
            "t_stop_s": steady_hi,
            "reason": "steady-state evaluation window",
        }
    )

    # 7. Info: Last ~3 switching cycles inside steady state
    f_sw = _detect_switching_freq_hz(entries, axes, signals, steady_lo, steady_hi)
    win_w = min(steady_hi - steady_lo, (3.0 / f_sw) if (f_sw and f_sw > 0) else 50e-6)
    cyc_lo, cyc_hi = _clip_win(steady_hi - win_w, steady_hi, t0, t1)
    rois.append(
        {
            "id": "steady_cycles",
            "kind": "steady",
            "severity": "info",
            "t_start_s": cyc_lo,
            "t_stop_s": cyc_hi,
            "reason": f"last ~3 switching cycles (f_sw={f_sw:.4g} Hz)" if f_sw else "final 50 us micro window",
        }
    )

    # 8. Info: Startup window
    start_hi = min(t1, t0 + min(0.15 * span, 1e-3)) if span > 0 else t1
    rois.append(
        {
            "id": "startup",
            "kind": "startup",
            "severity": "info",
            "t_start_s": t0,
            "t_stop_s": start_hi,
            "reason": "initial startup interval",
        }
    )

    return rois


def _compact_gate_summary(
    entries: dict[str, dict[str, Any]],
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    lo: float,
    hi: float,
) -> dict[str, Any] | None:
    pairs = _find_gate_pairs(entries)
    if not pairs:
        return None
    high, low = pairs[0]
    th, tl = axes[entries[high]["axis"]], axes[entries[low]["axis"]]
    gw0, gw1 = max(lo, float(th[0]), float(tl[0])), min(hi, float(th[-1]), float(tl[-1]))
    if gw1 <= gw0:
        return None
    times, hc, lc = _gate_pair_common_axis(th, signals[high], tl, signals[low], gw0, gw1)
    if times.size < 2:
        return None
    rep = _gate_report(times, hc, lc, high, low)
    return {
        "pair": f"{high},{low}",
        "switching_freq_hz": rep.get("switching_freq_hz"),
        "duty_h_mean": rep.get("duty_h_mean"),
        "min_deadtime_red_ns": rep.get("min_deadtime_red_ns"),
        "min_deadtime_fed_ns": rep.get("min_deadtime_fed_ns"),
        "shoot_through_samples": rep.get("shoot_through_samples", 0),
    }


def _window_stats_map(
    entries: dict[str, dict[str, Any]],
    axes: dict[str, np.ndarray],
    signals: dict[str, np.ndarray],
    selected: list[str],
    lo: float,
    hi: float,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for sid in selected:
        entry = entries[sid]
        t, y = axes[entry["axis"]], signals[sid]
        step = _is_step_entry(entry, y)
        clipped = _window_samples(t, y, lo, hi, step)
        if clipped is None:
            out[sid] = None
            continue
        tw, yw = clipped
        rep = _channel_stats(tw, yw, np.ones(tw.size, dtype=bool), step)
        if rep is None:
            out[sid] = None
            continue
        dt, dy = np.diff(tw), np.diff(yw)
        pos = dt > 0
        out[sid] = {
            "min": rep["window_min"],
            "max": rep["window_max"],
            "mean": rep["window_mean"],
            "rms": rep["window_rms"],
            "p2p": rep["window_p2p"],
            "max_abs_slew": float(np.max(np.abs(dy[pos] / dt[pos]))) if np.any(pos) else None,
        }
    return out


def _shape_sketch(tw: np.ndarray, yw: np.ndarray, bins: int = 16) -> dict[str, Any] | None:
    if tw.size < 2 or yw.size < 2:
        return None
    fin = yw[np.isfinite(yw)]
    if not fin.size:
        return None
    edges = np.linspace(float(tw[0]), float(tw[-1]), bins + 1)
    means = []
    for k in range(bins):
        if k == bins - 1:
            m = (tw >= edges[k]) & (tw <= edges[k + 1])
        else:
            m = (tw >= edges[k]) & (tw < edges[k + 1])
        if np.any(m):
            means.append(float(np.mean(yw[m])))
        else:
            means.append(float(np.interp(0.5 * (edges[k] + edges[k + 1]), tw, yw)))
    vmin, vmax = float(min(means)), float(max(means))
    if vmax > vmin:
        chars = [
            SPARK_BLOCKS[min(7, max(0, int(round((v - vmin) / (vmax - vmin) * 7.0))))]
            for v in means
        ]
    else:
        chars = [SPARK_BLOCKS[3]] * bins

    # 8-point [t_rel_us, min, max] envelope summary
    env = []
    t_base = float(tw[0])
    e8 = np.linspace(float(tw[0]), float(tw[-1]), 9)
    for k in range(8):
        m = (tw >= e8[k]) & (tw <= e8[k + 1] if k == 7 else tw < e8[k + 1])
        if np.any(m):
            lo_v, hi_v = float(np.min(yw[m])), float(np.max(yw[m]))
        else:
            mid = float(np.interp(0.5 * (e8[k] + e8[k + 1]), tw, yw))
            lo_v, hi_v = mid, mid
        env.append([round_compact((e8[k] - t_base) * 1e6, 5), round_compact(lo_v, 5), round_compact(hi_v, 5)])
    return {"sparkline": "".join(chars), "env_t_min_max_us": env}


def build_brief(target_path: str | Path, *, max_bytes: int = 3500) -> dict[str, Any]:
    """L0: Compact overview with ranked ROIs, fault/steady digests, and next drill-down commands."""
    wfs_path, diagnosis = _resolve_target(target_path)
    crime_scene = _resolve_crime_scene(target_path, wfs_path)
    doc: dict[str, Any] = {
        "schema": "sim_ys.agent_brief.v1",
        "target": str(target_path),
    }
    if crime_scene is not None:
        doc["crime_scene"] = crime_scene
    if diagnosis:
        if diagnosis.get("verdict"):
            doc["verdict"] = diagnosis.get("verdict")
        st = diagnosis.get("solver_trust")
        if isinstance(st, dict):
            raw_notes = st.get("notes")
            if isinstance(raw_notes, str):
                norm_notes = [raw_notes[:160]] if raw_notes.strip() else []
            elif isinstance(raw_notes, (list, tuple)):
                norm_notes = [str(n)[:160] for n in raw_notes[:2]]
            else:
                norm_notes = []
            doc["solver_trust"] = {"status": st.get("status"), "notes": norm_notes}
        if diagnosis.get("physics_eye"):
            doc["physics_eye"] = diagnosis["physics_eye"]

    if wfs_path is None:
        if crime_scene is not None:
            doc.setdefault("verdict", "FAIL_SOLVER")
            doc.setdefault("solver_trust", {"status": "UNTRUSTED"})
            doc["note"] = "Simulation aborted before completing .wfs; inspect crime_scene for hot node/chatter."
        else:
            doc["note"] = "No .wfs archive found; summary built from diagnosis JSON only."
        if diagnosis:
            if diagnosis.get("metrics"):
                doc["metrics"] = diagnosis["metrics"]
            failed_asserts = [
                a for a in diagnosis.get("assertions", []) if a.get("status") != "PASS"
            ][:6]
            if failed_asserts:
                doc["assertions"] = failed_asserts
        return enforce_budget(doc, max_bytes, trim_order=("physics_eye", "metrics"))

    manifest, axes, signals = _load_wfs(wfs_path)
    trace = _read_trace(wfs_path, manifest)
    entries = {e["id"]: e for e in manifest["signals"]}
    t0, t1 = _archive_span(axes)
    primary = select_primary_signals(list(entries.values()), max_count=6)
    total_samples = sum(int(arr.size) for arr in signals.values())

    rois = detect_rois(
        wfs_path, diagnosis=diagnosis, manifest=manifest, axes=axes, signals=signals, trace=trace
    )
    doc["target"] = str(wfs_path)
    doc["capture_meta"] = {
        "t_start_s": t0,
        "t_stop_s": t1,
        "duration_s": t1 - t0,
        "channel_count": len(entries),
        "total_samples": total_samples,
        "primary_signals": primary,
        "other_signal_count": max(0, len(entries) - len(primary)),
        "trace_events": len(trace.get("events", [])),
    }

    if "verdict" not in doc:
        has_crit = any(r["severity"] == "critical" for r in rois)
        doc["verdict"] = "FAIL_SAFETY" if any(r["id"] == "fault_shoot_through" for r in rois) else (
            "FAIL_SOLVER" if any(r["id"] == "fault_solver" for r in rois) else (
                "CHECK" if has_crit else "OK_CAPTURE"
            )
        )
    if "solver_trust" not in doc:
        doc["solver_trust"] = {
            "status": "DEGRADED" if any(r["id"] == "fault_solver" for r in rois) else "NOMINAL"
        }

    doc["rois"] = rois

    # Fault digest (highest severity fault/transient ROI)
    top_fault = next((r for r in rois if r["kind"] in ("fault", "transient")), None)
    if top_fault is not None:
        doc["fault_digest"] = {
            "roi": top_fault["id"],
            "reason": top_fault["reason"],
            "signals": _window_stats_map(
                entries, axes, signals, primary[:4], top_fault["t_start_s"], top_fault["t_stop_s"]
            ),
            "gate": _compact_gate_summary(
                entries, axes, signals, top_fault["t_start_s"], top_fault["t_stop_s"]
            ),
        }

    # Steady digest
    steady = next((r for r in rois if r["id"] == "steady_state"), None)
    if steady is not None:
        doc["steady_digest"] = {
            "roi": "steady_state",
            "signals": _window_stats_map(
                entries, axes, signals, primary[:4], steady["t_start_s"], steady["t_stop_s"]
            ),
            "gate": _compact_gate_summary(
                entries, axes, signals, steady["t_start_s"], steady["t_stop_s"]
            ),
        }

    raw_ref = str(target_path).strip()
    ref_target = (
        raw_ref
        if (raw_ref.startswith(("run:", "@")) or raw_ref in ("latest", "prev"))
        else str(wfs_path)
    )
    next_cmds = []
    if top_fault is not None:
        next_cmds.append(f"sim-ys inspect {ref_target} --roi {top_fault['id']}")
        next_cmds.append(f"sim-ys slice {ref_target} --roi {top_fault['id']} --points 64")
        next_cmds.append(f"sim-ys scope {ref_target} --roi {top_fault['id']} --cursors")
        next_cmds.append(f"sim-ys inspect {ref_target} --roi steady_cycles")
    else:
        next_cmds.append(f"sim-ys inspect {ref_target} --roi steady_cycles")
        next_cmds.append(f"sim-ys scope {ref_target} --roi steady_state --cursors")
    doc["next_queries"] = next_cmds

    return enforce_budget(
        doc,
        max_bytes,
        trim_order=("physics_eye", "next_queries", "steady_digest", "fault_digest"),
        expand_hint="Use 'sim-ys inspect --roi <id>' or 'sim-ys slice --roi <id> --points 64' to drill down.",
    )


def _resolve_window(
    rois: list[dict[str, Any]],
    t0: float,
    t1: float,
    *,
    roi: str | None = None,
    t_start_s: float | None = None,
    t_stop_s: float | None = None,
) -> tuple[float, float, str | None]:
    if roi:
        match = next((r for r in rois if r["id"] == roi), None)
        if match is None:
            valid = ", ".join(r["id"] for r in rois)
            raise ValueError(f"Unknown ROI {roi!r}. Available ROIs: {valid}")
        return float(match["t_start_s"]), float(match["t_stop_s"]), roi
    if t_start_s is not None and t_stop_s is not None:
        if not (math.isfinite(t_start_s) and math.isfinite(t_stop_s)) or t_start_s >= t_stop_s:
            raise ValueError("Require finite t_start_s < t_stop_s")
        return float(t_start_s), float(t_stop_s), None
    default_roi = next((r for r in rois if r["kind"] == "fault"), None) or next(
        (r for r in rois if r["id"] == "steady_state"), None
    )
    if default_roi is not None:
        return float(default_roi["t_start_s"]), float(default_roi["t_stop_s"]), default_roi["id"]
    return t0, t1, None


def build_inspect(
    wfs_path: str | Path,
    *,
    roi: str | None = None,
    t_start_s: float | None = None,
    t_stop_s: float | None = None,
    signals_req: list[str] | None = None,
    include_trends: bool = True,
    include_sketch: bool = True,
    render_card: str | Path | None = None,
    max_bytes: int = 4096,
) -> dict[str, Any]:
    """L1: Deep summary of one ROI or window with trends, sparkline sketches, and capped events."""
    path = _resolve_wfs_path(wfs_path)
    manifest, axes, signals = _load_wfs(path)
    trace = _read_trace(path, manifest)
    entries = {e["id"]: e for e in manifest["signals"]}
    t0, t1 = _archive_span(axes)
    rois = detect_rois(path, manifest=manifest, axes=axes, signals=signals, trace=trace)
    lo, hi, roi_id = _resolve_window(rois, t0, t1, roi=roi, t_start_s=t_start_s, t_stop_s=t_stop_s)

    if signals_req:
        missing = [s for s in signals_req if s not in entries]
        if missing:
            raise ValueError(f"Unknown signals: {', '.join(missing)}. Available: {', '.join(sorted(entries)[:16])}")
        selected = list(signals_req)
    else:
        selected = select_primary_signals(list(entries.values()), max_count=6)

    stats = _window_stats_map(entries, axes, signals, selected, lo, hi)
    gate = _compact_gate_summary(entries, axes, signals, lo, hi)

    all_events = [
        ev
        for ev in trace.get("events", [])
        if ev.get("t_s") is not None and float(ev["t_s"]) <= hi and float(ev.get("t_stop_s", ev["t_s"])) >= lo
    ]
    all_events.sort(key=lambda e: float(e["t_s"]))
    capped_events = all_events[:MAX_INSPECT_EVENTS]

    doc: dict[str, Any] = {
        "schema": "sim_ys.agent_inspect.v1",
        "wfs_path": str(path),
        "roi": roi_id,
        "t_start_s": lo,
        "t_stop_s": hi,
        "signals": stats,
        "gate_pair": gate,
        "events": capped_events,
        "total_events": len(all_events),
        "events_truncated": len(all_events) > MAX_INSPECT_EVENTS,
    }

    if include_sketch:
        sketches = {}
        for sid in selected[:4]:
            entry = entries[sid]
            t, y = axes[entry["axis"]], signals[sid]
            if _is_step_entry(entry, y):
                continue
            clipped = _window_samples(t, y, lo, hi, False)
            if clipped is not None:
                sk = _shape_sketch(clipped[0], clipped[1], bins=16)
                if sk is not None:
                    sketches[sid] = sk
        if sketches:
            doc["sketches"] = sketches

    if include_trends:
        trig_key = next((k for k in entries if k.endswith("_h") or "pwm" in k.lower()), None)
        sig_key = next((k for k in selected if not _is_step_entry(entries[k], signals[k])), None)
        if trig_key is not None and sig_key is not None:
            try:
                from scope.waveform_scope.power_analysis import compute_cycle_trends

                tr = compute_cycle_trends(
                    axes[entries[sig_key]["axis"]],
                    signals[sig_key],
                    axes[entries[trig_key]["axis"]],
                    signals[trig_key],
                    lo,
                    hi,
                    is_step_trig=_is_step_entry(entries[trig_key], signals[trig_key]),
                    is_step_sig=False,
                )
                n_cyc = tr["summary"]["n_cycles"]
                sel_idx = np.unique(np.linspace(0, n_cyc - 1, min(8, n_cyc)).round().astype(int))
                doc["cycle_trends"] = {
                    "signal": sig_key,
                    "trigger": trig_key,
                    "n_cycles": n_cyc,
                    "odd_even_peak_delta": tr["summary"]["odd_even_peak_delta"],
                    "subharmonic_ratio": tr["summary"]["subharmonic_ratio"],
                    "t_ms": [float(tr["cycle_t"][i] * 1e3) for i in sel_idx],
                    "peak": [float(tr["metrics"]["peak"][i]) for i in sel_idx],
                    "valley": [float(tr["metrics"]["valley"][i]) for i in sel_idx],
                    "mean": [float(tr["metrics"]["mean"][i]) for i in sel_idx],
                    "duty": [float(tr["metrics"]["duty"][i]) for i in sel_idx],
                }
            except Exception:
                pass

    if render_card is not None:
        from tools.diagnostic_card import render_diagnostic_card

        card_meta = render_diagnostic_card(
            path,
            render_card,
            roi=roi_id,
            t_start_s=lo,
            t_stop_s=hi,
            signals_req=selected,
        )
        doc["card"] = {
            "path": card_meta["card_path"],
            "width": card_meta["width"],
            "height": card_meta["height"],
            "bytes": card_meta["bytes"],
            "panel3_mode": card_meta["panel3_mode"],
        }

    raw_ref = str(wfs_path).strip()
    ref_target = (
        raw_ref
        if (raw_ref.startswith(("run:", "@")) or raw_ref in ("latest", "prev"))
        else str(path)
    )
    return enforce_budget(
        doc,
        max_bytes,
        trim_order=("events", "cycle_trends", "sketches", "gate_pair"),
        expand_hint=f"Use 'sim-ys slice {ref_target} --window {lo:.6g},{hi:.6g} --points 64' for waveforms.",
    )


def _peak_preserving_indices(y: np.ndarray, i0: int, i1: int, points: int) -> np.ndarray:
    n = i1 - i0
    if n <= points:
        return np.arange(i0, i1, dtype=np.int64)
    if n >= 65_536:
        from scope.waveform_scope.pyramid import SignalPyramid

        pyr = SignalPyramid(y)
        idx = pyr.envelope_indices(y, i0, i1, points)
    else:
        from scope.waveform_scope.scope_data import extrema_indices

        idx = extrema_indices(None, y[i0:i1], points) + i0
    if len(idx) > points:
        # Always preserve global min/max indices inside the window while capping length.
        sub = y[idx]
        fin = np.isfinite(sub)
        forced = [0, len(idx) - 1]
        if np.any(fin):
            sf = np.where(fin, sub, np.inf)
            sx = np.where(fin, sub, -np.inf)
            forced.extend([int(np.argmin(sf)), int(np.argmax(sx))])
        lin = np.linspace(0, len(idx) - 1, max(2, points - 2)).round().astype(int).tolist()
        pick = sorted(set(forced + lin))[:points]
        idx = idx[pick]
    return idx


def build_slice(
    wfs_path: str | Path,
    *,
    roi: str | None = None,
    t_start_s: float | None = None,
    t_stop_s: float | None = None,
    cycle_at_s: float | None = None,
    signals_req: list[str] | None = None,
    points: int = 64,
    max_bytes: int = 6144,
) -> dict[str, Any]:
    """L2: Peak-preserving downsampled columnar slice of selected signals."""
    path = _resolve_wfs_path(wfs_path)
    manifest, axes, signals = _load_wfs(path)
    entries = {e["id"]: e for e in manifest["signals"]}
    t0, t1 = _archive_span(axes)
    points = max(8, min(256, int(points)))

    if cycle_at_s is not None:
        f_sw = _detect_switching_freq_hz(entries, axes, signals, t0, t1)
        half = (1.0 / f_sw) if (f_sw and f_sw > 0) else 10e-6
        lo, hi = _clip_win(float(cycle_at_s) - half, float(cycle_at_s) + half, t0, t1)
        roi_id = "cycle_at"
    else:
        rois = detect_rois(path, manifest=manifest, axes=axes, signals=signals)
        lo, hi, roi_id = _resolve_window(rois, t0, t1, roi=roi, t_start_s=t_start_s, t_stop_s=t_stop_s)

    if signals_req:
        missing = [s for s in signals_req if s not in entries]
        if missing:
            raise ValueError(f"Unknown signals: {', '.join(missing)}")
        selected = list(signals_req)
    else:
        selected = select_primary_signals(list(entries.values()), max_count=4)

    # Pick common union index grid weighted by extrema across selected signals.
    primary_axis_name = entries[selected[0]]["axis"]
    t_ref = axes[primary_axis_name]
    i0 = int(t_ref.searchsorted(lo, side="left"))
    i1 = int(t_ref.searchsorted(hi, side="right"))
    if i1 - i0 < 2:
        i0 = max(0, i0 - 1)
        i1 = min(len(t_ref), i1 + 1)
    raw_in_window = max(0, i1 - i0)

    # Collect extrema from all selected signals sharing t_ref, else downsample t_ref directly.
    per_sig_budget = max(8, points // max(1, len(selected)))
    idx_parts = [np.asarray([i0, max(i0, i1 - 1)], dtype=np.int64)]
    for sid in selected:
        if entries[sid]["axis"] == primary_axis_name:
            idx_parts.append(_peak_preserving_indices(signals[sid], i0, i1, max(per_sig_budget, 16)))
    merged = np.unique(np.concatenate(idx_parts))
    if len(merged) > points:
        # Preserve global min/max of each same-axis signal before thinning to `points`.
        must = {0, len(merged) - 1}
        for sid in selected:
            if entries[sid]["axis"] == primary_axis_name:
                vals = signals[sid][merged]
                fin = np.isfinite(vals)
                if np.any(fin):
                    must.add(int(np.argmin(np.where(fin, vals, np.inf))))
                    must.add(int(np.argmax(np.where(fin, vals, -np.inf))))
        rem_budget = max(0, points - len(must))
        if rem_budget > 0:
            fill = np.linspace(0, len(merged) - 1, rem_budget + 2).round().astype(int).tolist()
            pick = sorted(must.union(fill))[:points]
        else:
            pick = sorted(must)[:points]
        merged = merged[pick]

    t_grid = t_ref[merged]
    series: dict[str, list[float]] = {}
    for sid in selected:
        entry = entries[sid]
        if entry["axis"] == primary_axis_name:
            series[sid] = signals[sid][merged].astype(np.float64, copy=False).tolist()
        else:
            step = _is_step_entry(entry, signals[sid])
            ax = axes[entry["axis"]]
            arr = signals[sid]
            if step:
                pos = np.clip(ax.searchsorted(t_grid, side="right") - 1, 0, len(arr) - 1)
                series[sid] = arr[pos].astype(np.float64, copy=False).tolist()
            else:
                series[sid] = np.interp(t_grid, ax, arr).tolist()

    doc: dict[str, Any] = {
        "schema": "sim_ys.agent_slice.v1",
        "wfs_path": str(path),
        "roi": roi_id,
        "t_start_s": float(t_grid[0]) if t_grid.size else lo,
        "t_stop_s": float(t_grid[-1]) if t_grid.size else hi,
        "raw_samples_in_window": raw_in_window,
        "returned_points": int(len(t_grid)),
        "t_rel_us": ((t_grid - float(t_grid[0])) * 1e6).tolist() if t_grid.size else [],
        "series": series,
    }
    return enforce_budget(doc, max_bytes, trim_order=())


def build_diff(
    baseline_path: str | Path,
    candidate_path: str | Path,
    *,
    max_bytes: int = 3072,
) -> dict[str, Any]:
    """Delta-only comparison between two WFS archives or run directories."""
    b_wfs, b_diag = _resolve_target(baseline_path)
    c_wfs, c_diag = _resolve_target(candidate_path)
    doc: dict[str, Any] = {
        "schema": "sim_ys.agent_diff.v1",
        "baseline": str(b_wfs or baseline_path),
        "candidate": str(c_wfs or candidate_path),
    }

    b_verdict = b_diag.get("verdict") if b_diag else None
    c_verdict = c_diag.get("verdict") if c_diag else None
    b_trust = (b_diag.get("solver_trust") or {}).get("status") if b_diag else None
    c_trust = (c_diag.get("solver_trust") or {}).get("status") if c_diag else None

    if b_wfs is None or c_wfs is None:
        doc["verdict_change"] = {"from": b_verdict, "to": c_verdict}
        doc["solver_trust_change"] = {"from": b_trust, "to": c_trust}
        return enforce_budget(doc, max_bytes)

    bm, ba, bs = _load_wfs(b_wfs)
    cm, ca, cs = _load_wfs(c_wfs)
    b_rois = detect_rois(b_wfs, diagnosis=b_diag, manifest=bm, axes=ba, signals=bs)
    c_rois = detect_rois(c_wfs, diagnosis=c_diag, manifest=cm, axes=ca, signals=cs)
    b_ids = {r["id"] for r in b_rois if r["kind"] == "fault"}
    c_ids = {r["id"] for r in c_rois if r["kind"] == "fault"}

    doc["verdict_change"] = {"from": b_verdict, "to": c_verdict}
    doc["solver_trust_change"] = {"from": b_trust, "to": c_trust}
    doc["new_fault_rois"] = sorted(c_ids - b_ids)
    doc["resolved_fault_rois"] = sorted(b_ids - c_ids)

    b_entries = {e["id"]: e for e in bm["signals"]}
    c_entries = {e["id"]: e for e in cm["signals"]}
    common = sorted(set(b_entries) & set(c_entries))
    b_steady = next(r for r in b_rois if r["id"] == "steady_state")
    c_steady = next(r for r in c_rois if r["id"] == "steady_state")

    deltas = []
    for sid in common:
        bt, by = ba[b_entries[sid]["axis"]], bs[sid]
        ct, cy = ca[c_entries[sid]["axis"]], cs[sid]
        b_step = _is_step_entry(b_entries[sid], by)
        c_step = _is_step_entry(c_entries[sid], cy)
        b_st = _window_stats_map(b_entries, ba, bs, [sid], b_steady["t_start_s"], b_steady["t_stop_s"]).get(sid)
        c_st = _window_stats_map(c_entries, ca, cs, [sid], c_steady["t_start_s"], c_steady["t_stop_s"]).get(sid)
        if not b_st or not c_st or b_step or c_step:
            continue
        d_mean = c_st["mean"] - b_st["mean"]
        d_p2p = c_st["p2p"] - b_st["p2p"]
        b_min, b_max = float(np.min(by)), float(np.max(by))
        c_min, c_max = float(np.min(cy)), float(np.max(cy))
        d_min, d_max = c_min - b_min, c_max - b_max
        scale = max(abs(b_st["mean"]), abs(b_st["p2p"]), 1e-6)
        score = max(abs(d_mean), abs(d_p2p), abs(d_min), abs(d_max)) / scale
        deltas.append(
            {
                "signal": sid,
                "score": score,
                "d_steady_mean": d_mean,
                "d_steady_p2p": d_p2p,
                "d_full_min": d_min,
                "d_full_max": d_max,
                "pct_mean": (100.0 * d_mean / b_st["mean"]) if abs(b_st["mean"]) > 1e-9 else None,
            }
        )
    deltas.sort(key=lambda d: d["score"], reverse=True)
    doc["top_deltas"] = [
        {k: v for k, v in d.items() if k != "score"} for d in deltas[:8]
    ]

    b_gate = _compact_gate_summary(b_entries, ba, bs, b_steady["t_start_s"], b_steady["t_stop_s"])
    c_gate = _compact_gate_summary(c_entries, ca, cs, c_steady["t_start_s"], c_steady["t_stop_s"])
    if b_gate or c_gate:
        doc["gate_delta"] = {
            "d_shoot_through": (c_gate or {}).get("shoot_through_samples", 0)
            - (b_gate or {}).get("shoot_through_samples", 0),
            "baseline_f_sw_hz": (b_gate or {}).get("switching_freq_hz"),
            "candidate_f_sw_hz": (c_gate or {}).get("switching_freq_hz"),
        }

    return enforce_budget(doc, max_bytes, trim_order=("gate_delta", "top_deltas"))


def _parse_window_arg(raw: str | None) -> tuple[float | None, float | None]:
    if not raw:
        return None, None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 2:
        raise ValueError(f"--window expects 't_start,t_stop' in seconds, got {raw!r}")
    return float(parts[0]), float(parts[1])


def _emit(doc: dict[str, Any], pretty: bool) -> int:
    if pretty:
        print(json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(compact_json(doc))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent_context",
        description="AI-Native progressive context queries for SIM_YS waveforms.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_brief = sub.add_parser("brief", help="L0 budgeted summary & ranked ROIs")
    p_brief.add_argument("target", help=".wfs, diagnosis.json, or run directory")
    p_brief.add_argument("--max-bytes", type=int, default=3500)
    p_brief.add_argument("--pretty", action="store_true")

    p_insp = sub.add_parser("inspect", help="L1 ROI / window stats, sketches, trends, capped events")
    p_insp.add_argument("wfs", help=".wfs waveform archive")
    p_insp.add_argument("--roi", help="ROI ID from brief")
    p_insp.add_argument("--window", help="Explicit window 't_start,t_stop' in seconds")
    p_insp.add_argument("--signals", help="Comma-separated signal IDs")
    p_insp.add_argument("--no-trends", action="store_true")
    p_insp.add_argument("--no-sketch", action="store_true")
    p_insp.add_argument("--render-card", help="Render 960x540 4-panel multimodal PNG diagnostic card")
    p_insp.add_argument("--max-bytes", type=int, default=4096)
    p_insp.add_argument("--pretty", action="store_true")

    p_slice = sub.add_parser("slice", help="L2 peak-preserving downsampled columnar slice")
    p_slice.add_argument("wfs", help=".wfs waveform archive")
    p_slice.add_argument("--roi", help="ROI ID from brief")
    p_slice.add_argument("--window", help="Explicit window 't_start,t_stop' in seconds")
    p_slice.add_argument("--cycle-at", type=float, help="Center ~2 switching cycles at timestamp (s)")
    p_slice.add_argument("--signals", help="Comma-separated signal IDs")
    p_slice.add_argument("--points", type=int, default=64)
    p_slice.add_argument("--max-bytes", type=int, default=6144)
    p_slice.add_argument("--pretty", action="store_true")

    p_diff = sub.add_parser("diff", help="Delta-only comparison between two runs/WFS")
    p_diff.add_argument("baseline", help="Baseline .wfs, diagnosis.json, or run dir")
    p_diff.add_argument("candidate", help="Candidate .wfs, diagnosis.json, or run dir")
    p_diff.add_argument("--max-bytes", type=int, default=3072)
    p_diff.add_argument("--pretty", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "brief":
            return _emit(build_brief(args.target, max_bytes=args.max_bytes), args.pretty)
        if args.cmd == "inspect":
            t0, t1 = _parse_window_arg(args.window)
            sigs = [s.strip() for s in args.signals.split(",") if s.strip()] if args.signals else None
            return _emit(
                build_inspect(
                    args.wfs,
                    roi=args.roi,
                    t_start_s=t0,
                    t_stop_s=t1,
                    signals_req=sigs,
                    include_trends=not args.no_trends,
                    include_sketch=not args.no_sketch,
                    render_card=args.render_card,
                    max_bytes=args.max_bytes,
                ),
                args.pretty,
            )
        if args.cmd == "slice":
            t0, t1 = _parse_window_arg(args.window)
            sigs = [s.strip() for s in args.signals.split(",") if s.strip()] if args.signals else None
            return _emit(
                build_slice(
                    args.wfs,
                    roi=args.roi,
                    t_start_s=t0,
                    t_stop_s=t1,
                    cycle_at_s=args.cycle_at,
                    signals_req=sigs,
                    points=args.points,
                    max_bytes=args.max_bytes,
                ),
                args.pretty,
            )
        if args.cmd == "diff":
            return _emit(build_diff(args.baseline, args.candidate, max_bytes=args.max_bytes), args.pretty)
    except (OSError, ValueError, KeyError) as exc:
        from tools.agent_guardrails import poka_yoke_error

        msg = str(exc)
        code = "UNKNOWN_HANDLE" if "run handle" in msg.lower() else (
            "UNKNOWN_ROI" if "unknown roi" in msg.lower() else (
                "UNKNOWN_SIGNAL" if "unknown signal" in msg.lower() else "CONTEXT_ERROR"
            )
        )
        fix_cmd = "sim-ys runs list" if code == "UNKNOWN_HANDLE" else (
            "sim-ys brief <target>" if code in ("UNKNOWN_ROI", "UNKNOWN_SIGNAL") else None
        )
        print(
            compact_json(poka_yoke_error(code, msg, fix_cmd=fix_cmd)),
            file=sys.stderr,
        )
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
