#!/usr/bin/env python3
"""Digital Fixed-Point Range, Headroom & Multi-Layer Error Analyzer (P1-03).

Strictly separates:
  1. configured_range : theoretical min/max implied by (bits, signed, q_frac)
  2. observed_range   : min/max/used_bits/saturation_hits measured on current run
  3. proven_range     : explicitly marked NOT_PROVEN unless formally proven
                        (never recommends shrinking bit-width from finite runs alone)

Also supports layer-to-layer quantization error comparison:
  float_ref -> c_fixed -> rtl_fixed (MAE, MaxAbs, RMSE, LSB error).
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any, Mapping

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scope") not in sys.path:
    sys.path.insert(0, str(ROOT / "scope"))

from waveform_scope.scope_config import resolve_signal_key
from waveform_scope.scope_data import Store, file_case


def _theoretical_bounds(bits: int, signed: bool) -> tuple[int, int]:
    if bits < 1 or bits > 64:
        raise ValueError(f"bits must be in 1..64, got {bits}")
    if signed:
        return (-(1 << (bits - 1)), (1 << (bits - 1)) - 1)
    return (0, (1 << bits) - 1)


def _used_bits(vmin: float, vmax: float, signed: bool) -> int:
    if signed:
        peak = max(abs(vmin), abs(vmax))
        if peak < 1.0:
            return 1
        # Need sign bit + magnitude bits
        mag = int(math.ceil(peak))
        return int(math.floor(math.log2(mag))) + 2
    peak = max(0.0, vmax)
    if peak < 1.0:
        return 1
    return int(math.floor(math.log2(int(math.ceil(peak))))) + 1


def analyze_signal_fixedpoint(
    name: str,
    values: np.ndarray,
    *,
    bits: int,
    signed: bool = True,
    q_frac: int = 0,
    values_are_physical: bool = False,
    ref_values: np.ndarray | None = None,
) -> dict[str, Any]:
    arr = np.asarray(values, dtype=np.float64)
    fin = arr[np.isfinite(arr)]
    if fin.size == 0:
        raise ValueError(f"Signal {name!r} has no finite samples")

    scale = float(1 << q_frac) if q_frac > 0 else 1.0
    codes = np.rint(fin * scale) if values_are_physical else fin

    th_min, th_max = _theoretical_bounds(bits, signed)
    obs_min = float(codes.min())
    obs_max = float(codes.max())
    used = _used_bits(obs_min, obs_max, signed)

    sat_lo = int(np.sum(codes <= th_min)) if signed else 0
    sat_hi = int(np.sum(codes >= th_max))
    overflow_hits = int(np.sum((codes < th_min) | (codes > th_max)))
    neg_hits = int(np.sum(codes < 0)) if not signed else 0

    headroom_bits = max(0, bits - used)
    if overflow_hits > 0:
        risk = "OVERFLOW_DETECTED"
    elif neg_hits > 0:
        risk = "NEGATIVE_IN_UNSIGNED"
    elif (sat_lo + sat_hi) > 0:
        risk = "SATURATION_HIT"
    elif headroom_bits == 0:
        risk = "ZERO_HEADROOM"
    elif headroom_bits == 1:
        risk = "TIGHT_MARGIN"
    else:
        risk = "OK_OBSERVED_ONLY"

    entry: dict[str, Any] = {
        "name": name,
        "bits": bits,
        "signed": signed,
        "q_frac": q_frac,
        "configured_range": {"min_code": th_min, "max_code": th_max},
        "observed_range": {
            "samples": int(fin.size),
            "min_code": obs_min,
            "max_code": obs_max,
            "used_bits": used,
            "headroom_bits": headroom_bits,
            "saturation_low_hits": sat_lo,
            "saturation_high_hits": sat_hi,
            "overflow_hits": overflow_hits,
        },
        "proven_range": "NOT_PROVEN",
        "risk": risk,
        "note": (
            "Observed range covers current simulation scenarios only; "
            "do not reduce bit-width without full input-space proof."
        ),
    }

    if ref_values is not None:
        ref = np.asarray(ref_values, dtype=np.float64)
        n = min(arr.size, ref.size)
        diff = arr[:n] - ref[:n]
        fin_d = diff[np.isfinite(diff)]
        if fin_d.size:
            lsb = 1.0 / scale
            entry["quantization_error"] = {
                "mae": float(np.mean(np.abs(fin_d))),
                "max_abs": float(np.max(np.abs(fin_d))),
                "rmse": float(np.sqrt(np.mean(np.square(fin_d)))),
                "max_abs_lsb": float(np.max(np.abs(fin_d)) / lsb),
            }
    return entry


def analyze_fixedpoint_capture(
    waveform_path: str | Path,
    spec_list: list[dict[str, Any]],
) -> dict[str, Any]:
    case = file_case(Path(waveform_path))
    store = Store({case.id: case})
    cap = store.get(case.id)
    avail = list(cap.signals.keys())

    results: list[dict[str, Any]] = []
    for item in spec_list:
        sig_name = str(item["signal"])
        matched = resolve_signal_key(sig_name, avail)
        if matched is None:
            raise ValueError(f"Signal {sig_name!r} not found in {waveform_path}")
        sig = cap.signals[matched]
        ref_arr = None
        if item.get("ref_signal"):
            ref_key = resolve_signal_key(str(item["ref_signal"]), avail)
            if ref_key is None:
                raise ValueError(f"Reference signal {item['ref_signal']!r} not found")
            ref_sig = cap.signals[ref_key]
            if ref_sig.time.shape == sig.time.shape and np.array_equal(ref_sig.time, sig.time):
                ref_arr = ref_sig.value
            else:
                ref_arr = np.interp(sig.time, ref_sig.time, ref_sig.value)
        results.append(analyze_signal_fixedpoint(
            name=str(item.get("name") or sig_name),
            values=sig.value,
            bits=int(item["bits"]),
            signed=bool(item.get("signed", True)),
            q_frac=int(item.get("q_frac", 0)),
            values_are_physical=bool(item.get("physical", False)),
            ref_values=ref_arr,
        ))

    has_overflow = any(r["risk"] in ("OVERFLOW_DETECTED", "NEGATIVE_IN_UNSIGNED") for r in results)
    return {
        "schema": "sim_ys.ams_fixedpoint_report.v1",
        "waveform": str(Path(waveform_path).resolve()),
        "verdict": "FAIL" if has_overflow else "PASS",
        "passed": not has_overflow,
        "signals": results,
    }


def format_fixedpoint_table(report: dict[str, Any]) -> str:
    lines = [
        f"=== SIM_YS Fixed-Point Analysis: {report['verdict']} ===",
        f"{'Variable':22s} {'Defined':12s} {'Used':6s} {'Headroom':9s} {'Sat/Ovf':9s} {'Risk'}",
        "-" * 78,
    ]
    for r in report["signals"]:
        obs = r["observed_range"]
        fmt = f"{r['bits']} {'s' if r['signed'] else 'u'}" + (f" Q{r['q_frac']}" if r["q_frac"] else "")
        sat_ovf = f"{obs['saturation_low_hits'] + obs['saturation_high_hits']}/{obs['overflow_hits']}"
        lines.append(
            f"{r['name']:22s} {fmt:12s} {obs['used_bits']:<6d} {obs['headroom_bits']:<9d} {sat_ovf:9s} {r['risk']}"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze fixed-point bit-width, saturation, and error on a capture.")
    parser.add_argument("waveform", help="Path to .wfs or .csv capture")
    parser.add_argument("--spec", required=True, help="JSON list of {signal, bits, signed, q_frac, ref_signal?}")
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    parser.add_argument("--out", help="Optional path to write JSON report")
    args = parser.parse_args(argv)

    raw = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    specs = raw["signals"] if isinstance(raw, dict) and "signals" in raw else raw
    rep = analyze_fixedpoint_capture(args.waveform, specs)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(format_fixedpoint_table(rep), end="")
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
