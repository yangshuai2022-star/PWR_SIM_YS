#!/usr/bin/env python3
"""Compare SIM_YS WFS/FRA results with bench CSV measurements."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
from zipfile import BadZipFile

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scope.waveform_scope.archive import archive_case, load_capture
from scope.waveform_scope.scope_data import Source, read_csv


def _trace(t, y, name):
    t, y = np.asarray(t, dtype=float), np.asarray(y, dtype=float)
    if t.ndim != 1 or t.shape != y.shape or t.size < 2 or not np.isfinite(t).all():
        raise ValueError(f"{name} requires at least two paired samples with finite times")
    if t[-1] <= t[0] or np.any(t[1:] < t[:-1]):
        raise ValueError(f"{name} time must be nondecreasing and span a positive interval")
    return t, y


def _overlap_grid(reference, lower, upper):
    start, stop = max(reference[0], lower), min(reference[-1], upper)
    if stop <= start:
        raise ValueError("No positive overlap between measurement and simulation")
    inner = reference[reference.searchsorted(start, side="right"):reference.searchsorted(stop)]
    return np.unique(np.r_[start, inner, stop])


def _require_finite(*values):
    if any(not np.isfinite(value).all() for value in values):
        raise ValueError("Comparison interval contains missing or nonfinite signal samples")


def _rmse(error):
    return float(np.sqrt(np.mean(np.square(error))))


def _difference_pct(actual, reference, scale):
    if abs(reference) <= 8 * np.finfo(float).eps * scale:
        return None
    return float(100 * abs(actual - reference) / abs(reference))


def _select_channel(channels, requested, preferred, option):
    if requested is not None:
        if requested not in channels:
            raise ValueError(f"Unknown {option} {requested!r}. Available: {', '.join(channels)}")
        return requested
    for name in preferred:
        if name in channels:
            return name
    if len(channels) == 1:
        return next(iter(channels))
    raise ValueError(f"Specify {option}. Available: {', '.join(channels) or '(none)'}")


def compare_time_series(sim_path, bench_path, sim_signal=None, bench_col=None):
    """Interpolate onto bench timestamps and boundaries in the common time window.

    Peak is the largest absolute amplitude. Percentage errors are absolute and
    null when the bench reference is zero to floating-point precision.
    """
    capture = load_capture(archive_case(Path(sim_path)))
    bench = {signal.id: signal for signal in read_csv(Source(Path(bench_path), "", "Bench"))}
    bench_names = (bench_col,) if bench_col is not None else tuple(bench)
    matching = [key for key in capture.signals if key in bench_names or key.rsplit(".", 1)[-1] in bench_names]
    sim_key = _select_channel(capture.signals, sim_signal, matching if len(matching) == 1 else (), "--sim-signal")
    bench_key = _select_channel(bench, bench_col, (sim_key, sim_key.rsplit(".", 1)[-1]), "--bench-col")
    model, measure = capture.signals[sim_key], bench[bench_key]
    sim_t, sim_y = _trace(model.time, model.value, "Simulation")
    bench_t, bench_y = _trace(measure.time, measure.value, "Bench trace")
    grid = _overlap_grid(bench_t, sim_t[0], sim_t[-1])
    actual, reference = np.interp(grid, sim_t, sim_y), np.interp(grid, bench_t, bench_y)
    _require_finite(actual, reference)
    error = actual - reference
    peak = np.abs(reference).max()
    return {"sim_signal": sim_key, "bench_col": bench_key, "samples": int(grid.size),
            "t_start_s": float(grid[0]), "t_stop_s": float(grid[-1]),
            "rmse": _rmse(error), "mae": float(np.mean(np.abs(error))),
            "max_abs_err": float(np.max(np.abs(error))),
            "peak_err_pct": _difference_pct(np.abs(actual).max(), peak, peak),
            "mean_err_pct": _difference_pct(actual.mean(), reference.mean(), peak)}


def _read_bode(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        lines = (line for line in stream if line.strip() and not line.lstrip().startswith(("#", "//")))
        header = next(lines, "")
        reader = csv.reader(lines, delimiter=";" if ";" in header else ",")
        headers = next(csv.reader([header], delimiter=reader.dialect.delimiter), [])
        names = [name.strip().lower() for name in headers]
        columns = []
        for aliases in ({"freq_hz", "frequency_hz"}, {"mag_db", "gain_db", "magnitude_db"}, {"phase_deg"}):
            indices = [i for i, name in enumerate(names) if name in aliases]
            if len(indices) != 1:
                raise ValueError(f"{path} needs one of these columns: {', '.join(sorted(aliases))}")
            columns.append(indices[0])
        try:
            rows = [tuple(float(row[i]) for i in columns) for row in reader]
        except (IndexError, ValueError) as error:
            raise ValueError(f"Invalid FRA row in {path}") from error
    if len(rows) < 2:
        raise ValueError(f"{path} requires at least two frequency points")
    freq, mag, phase = np.asarray(sorted(rows)).T
    _require_finite(freq, mag, phase)
    if freq[0] <= 0 or np.any(freq[1:] <= freq[:-1]):
        raise ValueError(f"{path} requires positive, unique frequencies")
    return np.log10(freq), mag, np.unwrap(phase, period=360)


def _wrap_phase(phase):
    return (phase + 180) % 360 - 180


def _crossover(log_freq, mag, phase):
    if not np.any(mag):
        return None, None
    crossings = np.flatnonzero((mag[:-1] == 0) | (mag[1:] == 0) | (np.signbit(mag[:-1]) != np.signbit(mag[1:])))
    if not crossings.size:
        return None, None
    index = crossings[0]
    f0, f1 = log_freq[index:index + 2]
    m0, m1 = mag[index:index + 2]
    at_zero = f0 if m0 == 0 else f0 - m0 * (f1 - f0) / (m1 - m0)
    return float(10 ** at_zero), float(_wrap_phase(180 + np.interp(at_zero, log_freq, phase)))


def compare_bode(sim_path, bench_path):
    """Compare on the bench log-frequency grid and report sim minus bench margins.

    The first 0 dB crossing in each original sweep is used independently.
    """
    sim_f, sim_mag, sim_phase = _read_bode(sim_path)
    bench_f, bench_mag, bench_phase = _read_bode(bench_path)
    grid = _overlap_grid(bench_f, sim_f[0], sim_f[-1])
    mag_error = np.interp(grid, sim_f, sim_mag) - np.interp(grid, bench_f, bench_mag)
    phase_error = np.interp(grid, sim_f, sim_phase) - np.interp(grid, bench_f, bench_phase)
    sim_fc, sim_pm = _crossover(sim_f, sim_mag, sim_phase)
    bench_fc, bench_pm = _crossover(bench_f, bench_mag, bench_phase)
    return {"samples": int(grid.size), "freq_start_hz": float(10 ** grid[0]), "freq_stop_hz": float(10 ** grid[-1]),
            "mag_rmse_db": _rmse(mag_error), "phase_rmse_deg": _rmse(_wrap_phase(phase_error)),
            "sim_fc_hz": sim_fc, "bench_fc_hz": bench_fc, "sim_pm_deg": sim_pm, "bench_pm_deg": bench_pm,
            "delta_fc_hz": None if sim_fc is None or bench_fc is None else sim_fc - bench_fc,
            "delta_pm_deg": None if sim_pm is None or bench_pm is None else _wrap_phase(sim_pm - bench_pm)}


def _coordinate_delay(objective, best, step, lower, upper):
    for _ in range(48):
        neighbors = np.clip([best[2] - step, best[2] + step], lower, upper)
        candidate = min((objective(delay) for delay in neighbors))
        if candidate < best:
            best = candidate
        else:
            step *= 0.5
        if step <= (upper - lower) * 1e-9:
            break
    return best


def calibrate_esr_delay(sim_t, sim_y, bench_t, bench_y, esr_sensitivity, *,
                        esr_bounds_ohm, delay_bounds_s, nominal_esr_ohm=0.0):
    """Fit y(t-delay) + (ESR-nominal_ESR) * sensitivity(t-delay).

    Sensitivity is d(signal)/d(ESR) sampled on sim_t (e.g. capacitor branch
    current for a voltage trace). Positive delay shifts the model trace later.
    Every trial uses the same bench samples within the full bounded overlap.
    """
    sim_t, sim_y = _trace(sim_t, sim_y, "Simulation")
    bench_t, bench_y = _trace(bench_t, bench_y, "Bench trace")
    sensitivity = np.asarray(esr_sensitivity, dtype=float)
    if sensitivity.shape != sim_t.shape:
        raise ValueError("ESR sensitivity must use the simulation time axis")
    _require_finite(sim_y, bench_y, sensitivity)
    esr_min, esr_max = esr_bounds_ohm
    delay_min, delay_max = delay_bounds_s
    if (not np.isfinite([esr_min, esr_max, delay_min, delay_max, nominal_esr_ohm]).all()
            or not 0 <= esr_min <= esr_max or nominal_esr_ohm < 0 or delay_min > delay_max):
        raise ValueError("Expected finite ordered bounds and nonnegative ESR")
    grid = _overlap_grid(bench_t, sim_t[0] + delay_max, sim_t[-1] + delay_min)
    target = np.interp(grid, bench_t, bench_y)
    support = slice(max(0, sim_t.searchsorted(grid[0] - delay_max) - 1),
                    sim_t.searchsorted(grid[-1] - delay_min, side="right") + 1)
    if esr_min != esr_max and not np.any(sensitivity[support]):
        raise ValueError("No ESR sensitivity in the calibration interval")

    def objective(delay):
        residual = target - np.interp(grid - delay, sim_t, sim_y)
        basis = np.interp(grid - delay, sim_t, sensitivity)
        norm = np.dot(basis, basis)
        # ESR is a bounded linear least-squares fit at each trial delay.
        change = np.dot(basis, residual) / norm if norm else 0.0
        esr = float(np.clip(nominal_esr_ohm + change, esr_min, esr_max))
        return _rmse(residual - (esr - nominal_esr_ohm) * basis), esr, float(delay)

    delays = np.linspace(delay_min, delay_max, 65)
    best = min(map(objective, delays)) if delay_min < delay_max else objective(delay_min)
    if delay_min < delay_max:
        step = delays[1] - delays[0]
        lower, upper = max(delay_min, best[2] - step), min(delay_max, best[2] + step)
        try:
            from scipy.optimize import minimize_scalar
        except ImportError:
            best = _coordinate_delay(objective, best, step, lower, upper)
        else:
            fit = minimize_scalar(lambda delay: objective(delay)[0], bounds=(lower, upper), method="bounded",
                                  options={"xatol": step * 1e-7})
            if fit.success:
                best = min(best, objective(fit.x))
            else:
                best = _coordinate_delay(objective, best, step, lower, upper)
    rmse, esr, delay = best
    baseline_delay = float(np.clip(0.0, delay_min, delay_max))
    baseline = np.interp(grid - baseline_delay, sim_t, sim_y)
    return {"esr_ohm": esr, "delay_s": delay, "rmse": rmse, "baseline_rmse": _rmse(target - baseline),
            "baseline_delay_s": baseline_delay,
            "requires_human_review": True,
            "hardware_verification_disclaimer": "Model-fit estimates require human review and hardware verification."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("time", "bode"), required=True)
    parser.add_argument("--sim", type=Path, required=True, help="Simulation WFS or FRA CSV")
    parser.add_argument("--bench", type=Path, required=True, help="Bench oscilloscope or VNA CSV")
    parser.add_argument("--sim-signal", help="WFS signal ID for time comparison")
    parser.add_argument("--bench-col", help="Bench signal column for time comparison")
    parser.add_argument("--out", type=Path, help="Write JSON to this file instead of stdout")
    args = parser.parse_args(argv)
    if args.kind == "bode" and (args.sim_signal is not None or args.bench_col is not None):
        parser.error("--sim-signal and --bench-col apply only to time comparisons")
    try:
        if args.kind == "time":
            report = compare_time_series(args.sim, args.bench, args.sim_signal, args.bench_col)
        else:
            report = compare_bode(args.sim, args.bench)
        output = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if args.out is None:
            sys.stdout.write(output)
        else:
            args.out.write_text(output, encoding="utf-8")
    except (BadZipFile, csv.Error, KeyError, OSError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
