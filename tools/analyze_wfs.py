#!/usr/bin/env python3
"""Headless WFS waveform & solver diagnostics analyzer for SIM_YS and AI agents."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from zipfile import ZipFile

import numpy as np


def _load_wfs(path: Path) -> tuple[dict, dict[str, np.ndarray], dict[str, np.ndarray]]:
    with ZipFile(path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        axes: dict[str, np.ndarray] = {}
        for ax_name in manifest["time_axes"]:
            with zf.open(ax_name) as member:
                axes[ax_name] = np.load(member, allow_pickle=False)
        signals: dict[str, np.ndarray] = {}
        for entry in manifest["signals"]:
            with zf.open(entry["array"]) as member:
                signals[entry["id"]] = np.load(member, allow_pickle=False)
    return manifest, axes, signals


def _window_mask(t: np.ndarray, t_start: float | None, t_stop: float | None, steady_pct: float) -> np.ndarray:
    t0 = float(t[0])
    t1 = float(t[-1])
    if t_start is None and t_stop is None:
        span = max(0.0, t1 - t0)
        lo = t1 - span * (steady_pct / 100.0)
        hi = t1
    else:
        lo = t0 if t_start is None else t_start
        hi = t1 if t_stop is None else t_stop
    mask = (t >= lo) & (t <= hi)
    if not np.any(mask):
        mask = np.ones_like(t, dtype=bool)
    return mask


def _time_weighted_mean(t: np.ndarray, y: np.ndarray, is_step: bool) -> float:
    if len(t) < 2 or float(t[-1] - t[0]) <= 0.0:
        return float(np.mean(y))
    dt = np.diff(t)
    total_t = float(t[-1] - t[0])
    if is_step:
        area = float(np.sum(y[:-1] * dt))
    else:
        area = float(np.sum(0.5 * (y[:-1] + y[1:]) * dt))
    return area / total_t


def _channel_stats(t: np.ndarray, y: np.ndarray, mask: np.ndarray, is_step: bool) -> dict:
    yf = y.astype(np.float64, copy=False)
    tw = t[mask]
    yw = yf[mask]
    w_mean = _time_weighted_mean(tw, yw, is_step)
    w_rms = float(np.sqrt(_time_weighted_mean(tw, yw * yw, is_step)))
    return {
        "full_min": float(np.min(yf)),
        "full_max": float(np.max(yf)),
        "full_mean": _time_weighted_mean(t, yf, is_step),
        "window_min": float(np.min(yw)),
        "window_max": float(np.max(yw)),
        "window_p2p": float(np.max(yw) - np.min(yw)),
        "window_mean": w_mean,
        "window_rms": w_rms,
        "final": float(yf[-1]),
    }


def _rising_edges(t: np.ndarray, b: np.ndarray) -> np.ndarray:
    idx = np.where((b[:-1] == 0) & (b[1:] != 0))[0]
    return t[idx + 1]


def _falling_edges(t: np.ndarray, b: np.ndarray) -> np.ndarray:
    idx = np.where((b[:-1] != 0) & (b[1:] == 0))[0]
    return t[idx + 1]


def _min_deadtime_ns(off_edges: np.ndarray, on_edges: np.ndarray) -> float | None:
    if len(off_edges) == 0 or len(on_edges) == 0:
        return None
    idx = np.searchsorted(on_edges, off_edges, side="left")
    valid = idx < len(on_edges)
    if not np.any(valid):
        return None
    dts = on_edges[idx[valid]] - off_edges[valid]
    return float(np.min(dts) * 1e9)


def _analyze_gate_pair(
    t_h: np.ndarray,
    h_arr: np.ndarray,
    t_l: np.ndarray,
    l_arr: np.ndarray,
    mask_h: np.ndarray,
    h_id: str,
    l_id: str,
) -> dict:
    if len(t_h) == len(t_l) and np.array_equal(t_h, t_l):
        hb = (h_arr[mask_h] > 0.5).astype(np.uint8)
        lb = (l_arr[mask_h] > 0.5).astype(np.uint8)
        tw = t_h[mask_h]
    else:
        tw = t_h[mask_h]
        hb = (h_arr[mask_h] > 0.5).astype(np.uint8)
        idx = np.clip(np.searchsorted(t_l, tw, side="right") - 1, 0, len(t_l) - 1)
        lb = (l_arr[idx] > 0.5).astype(np.uint8)

    shoot_through = int(np.sum((hb != 0) & (lb != 0)))
    h_rises = _rising_edges(tw, hb)
    h_falls = _falling_edges(tw, hb)
    l_rises = _rising_edges(tw, lb)
    l_falls = _falling_edges(tw, lb)

    freq_hz = None
    if len(h_rises) >= 2:
        periods = np.diff(h_rises)
        mean_period = float(np.mean(periods))
        if mean_period > 0.0:
            freq_hz = 1.0 / mean_period

    duty_h = _time_weighted_mean(tw, hb.astype(np.float64), True)
    duty_l = _time_weighted_mean(tw, lb.astype(np.float64), True)
    return {
        "h_id": h_id,
        "l_id": l_id,
        "shoot_through_samples": shoot_through,
        "h_rising_edges": int(len(h_rises)),
        "switching_freq_hz": freq_hz,
        "duty_h_mean": duty_h,
        "duty_l_mean": duty_l,
        "min_deadtime_red_ns": _min_deadtime_ns(l_falls, h_rises),
        "min_deadtime_fed_ns": _min_deadtime_ns(h_falls, l_rises),
    }


def analyze_wfs(
    path: Path,
    t_start: float | None = None,
    t_stop: float | None = None,
    steady_pct: float = 20.0,
    gate_pairs: list[tuple[str, str]] | None = None,
    channels_filter: set[str] | None = None,
) -> dict:
    manifest, axes, signals = _load_wfs(path)
    entries = {e["id"]: e for e in manifest["signals"]}

    axis_starts = [meta["start_s"] for meta in manifest["time_axes"].values()]
    axis_stops = [meta["stop_s"] for meta in manifest["time_axes"].values()]

    channel_reports: dict[str, dict] = {}
    for sig_id, entry in entries.items():
        if sig_id.startswith("diag/"):
            continue
        if channels_filter and sig_id not in channels_filter:
            continue
        t = axes[entry["axis"]]
        y = signals[sig_id]
        mask = _window_mask(t, t_start, t_stop, steady_pct)
        is_step = entry.get("kind") == "step" if "kind" in entry else bool(entry.get("is_step", False))
        channel_reports[sig_id] = {
            "unit": entry.get("unit", ""),
            "group": entry.get("group", ""),
            **_channel_stats(t, y, mask, is_step),
        }

    pairs = list(gate_pairs or [])
    if not pairs:
        for sig_id in entries:
            if sig_id.endswith("_h"):
                cand_l = sig_id[:-2] + "_l"
                if cand_l in entries:
                    pairs.append((sig_id, cand_l))

    gate_reports = []
    for h_id, l_id in pairs:
        if h_id not in entries or l_id not in entries:
            continue
        t_h = axes[entries[h_id]["axis"]]
        t_l = axes[entries[l_id]["axis"]]
        mask_h = _window_mask(t_h, t_start, t_stop, steady_pct)
        gate_reports.append(
            _analyze_gate_pair(t_h, signals[h_id], t_l, signals[l_id], mask_h, h_id, l_id)
        )

    solver_health: dict[str, float | int | None] = {}
    if "diag/step_h_s" in signals:
        h_vals = signals["diag/step_h_s"].astype(np.float64, copy=False)
        solver_health["diag_steps"] = int(len(h_vals))
        solver_health["step_h_min_s"] = float(np.min(h_vals))
        solver_health["step_h_median_s"] = float(np.median(h_vals))
        solver_health["step_h_max_s"] = float(np.max(h_vals))
    if "diag/newton_iters" in signals:
        solver_health["newton_iters_max"] = int(np.max(signals["diag/newton_iters"]))
        solver_health["newton_iters_total"] = int(np.sum(signals["diag/newton_iters"]))
    if "diag/rejected" in signals:
        solver_health["rejected_total"] = int(np.sum(signals["diag/rejected"]))
    if "diag/lu_refreshed" in signals:
        solver_health["lu_refresh_count"] = int(np.sum(signals["diag/lu_refreshed"] != 0))

    return {
        "file": str(path),
        "label": manifest.get("label", ""),
        "time_start_s": float(min(axis_starts)),
        "time_stop_s": float(max(axis_stops)),
        "channel_count": len(entries),
        "channels": channel_reports,
        "gate_pairs": gate_reports,
        "solver_health": solver_health,
    }


def _print_text_report(rep: dict) -> None:
    print(f"WFS: {rep['file']} ({rep['label']})")
    print(f"Time: [{rep['time_start_s']:.6g}, {rep['time_stop_s']:.6g}] s, Channels: {rep['channel_count']}")
    print("\n[Channels]")
    for cid, s in rep["channels"].items():
        unit = f" {s['unit']}" if s["unit"] else ""
        print(
            f"  {cid:<16} full=[{s['full_min']:.4g}, {s['full_max']:.4g}]{unit}  "
            f"win_mean={s['window_mean']:.5g}{unit}  win_pp={s['window_p2p']:.4g}{unit}  "
            f"final={s['final']:.5g}{unit}"
        )
    if rep["gate_pairs"]:
        print("\n[Gate Pairs]")
        for g in rep["gate_pairs"]:
            freq_khz = (g["switching_freq_hz"] / 1e3) if g["switching_freq_hz"] else 0.0
            red = f"{g['min_deadtime_red_ns']:.1f} ns" if g["min_deadtime_red_ns"] is not None else "n/a"
            fed = f"{g['min_deadtime_fed_ns']:.1f} ns" if g["min_deadtime_fed_ns"] is not None else "n/a"
            print(
                f"  {g['h_id']}/{g['l_id']}: shoot_through={g['shoot_through_samples']}, "
                f"f_sw={freq_khz:.3f} kHz, duty_h={g['duty_h_mean']:.4f}, "
                f"min_RED={red}, min_FED={fed}"
            )
    if rep["solver_health"]:
        sh = rep["solver_health"]
        print("\n[Solver Health]")
        print(
            f"  diag_steps={sh.get('diag_steps', 0)}, "
            f"h=[{sh.get('step_h_min_s', 0.0):.3e}, med={sh.get('step_h_median_s', 0.0):.3e}, {sh.get('step_h_max_s', 0.0):.3e}] s, "
            f"newton_max={sh.get('newton_iters_max', 0)}, rejected={sh.get('rejected_total', 0)}, "
            f"lu_refresh={sh.get('lu_refresh_count', 0)}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze SIM_YS .wfs waveform archives headlessly.")
    parser.add_argument("wfs_path", type=Path, help="Path to .wfs archive")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--t-start", type=float, default=None, help="Analysis window start (s)")
    parser.add_argument("--t-stop", type=float, default=None, help="Analysis window stop (s)")
    parser.add_argument("--steady-pct", type=float, default=20.0,
                        help="Trailing %% of run used when --t-start/--t-stop are omitted (default: 20)")
    parser.add_argument("--gate-pair", action="append", default=[],
                        help="Complementary gate pair H_ID,L_ID (repeatable)")
    parser.add_argument("--channels", type=str, default="", help="Comma-separated channel IDs to include")
    args = parser.parse_args(argv)

    pairs: list[tuple[str, str]] = []
    for item in args.gate_pair:
        parts = [p.strip() for p in item.split(",")]
        if len(parts) != 2 or not parts[0] or not parts[1]:
            print(f"Invalid --gate-pair '{item}', expected H_ID,L_ID", file=sys.stderr)
            return 2
        pairs.append((parts[0], parts[1]))

    ch_filter = {c.strip() for c in args.channels.split(",") if c.strip()} if args.channels else None
    report = analyze_wfs(
        args.wfs_path,
        t_start=args.t_start,
        t_stop=args.t_stop,
        steady_pct=args.steady_pct,
        gate_pairs=pairs or None,
        channels_filter=ch_filter,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_text_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
