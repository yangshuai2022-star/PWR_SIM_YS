#!/usr/bin/env python3
"""S7: Automatic Model Calibration with Fisher Information Identifiability.

Aligns bench CSV waveforms onto the simulation time base, computes a normalized
central-difference Jacobian in parallel via SimDaemonPool, analyzes the Fisher
Information Matrix (F = J^T J / sigma^2) via SVD and parameter correlation
(|r_ij| > 0.90) to classify each candidate parameter as IDENTIFIABLE,
CONFOUNDED, or UNIDENTIFIABLE, fits ONLY IDENTIFIABLE parameters with
`scipy.optimize.least_squares` (TRF), and evaluates holdout accuracy.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import sys
import tempfile
from typing import Any

import numpy as np
from scipy.optimize import least_squares

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.adversarial_hunt import _params_to_intervention
from tools.sim_daemon import SimDaemonPool

SCHEMA = "sim_ys.auto_calibrate.v1"


def _load_bench_csv(path: Path, signal_col: str, t_start_s: float | None, t_stop_s: float | None) -> tuple[np.ndarray, np.ndarray]:
    times: list[float] = []
    vals: list[float] = []
    with path.open("r", encoding="utf-8", errors="ignore", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValueError(f"Empty CSV: {path}")
        t_col = "time_s" if "time_s" in reader.fieldnames else reader.fieldnames[0]
        if signal_col not in reader.fieldnames:
            raise ValueError(f"Signal column '{signal_col}' not found in {reader.fieldnames}")
        for row in reader:
            t = float(row[t_col])
            v = float(row[signal_col])
            if t_start_s is not None and t < t_start_s:
                continue
            if t_stop_s is not None and t > t_stop_s:
                continue
            times.append(t)
            vals.append(v)
    if len(times) < 5:
        raise ValueError(f"Insufficient samples ({len(times)}) in {path}")
    return np.asarray(times, dtype=float), np.asarray(vals, dtype=float)


def _read_wfs_signal(wfs_path: Path, signal_id: str) -> tuple[np.ndarray, np.ndarray]:
    scope_dir = ROOT / "scope"
    if str(scope_dir) not in sys.path:
        sys.path.insert(0, str(scope_dir))
    from waveform_scope.archive import archive_case, load_capture

    cap = load_capture(archive_case(wfs_path))
    if signal_id not in cap.signals:
        raise KeyError(f"Signal '{signal_id}' not found in {wfs_path}")
    sig = cap.signals[signal_id]
    return np.asarray(sig.time, dtype=float), np.asarray(sig.value, dtype=float)


def _align_lag_s(t_ref: np.ndarray, y_ref: np.ndarray, t_sim: np.ndarray, y_sim: np.ndarray) -> float:
    """Estimate sub-window cross-correlation lag (seconds) between bench and sim."""
    if len(t_ref) < 8 or len(t_sim) < 8:
        return 0.0
    dt = float(np.median(np.diff(t_ref)))
    if dt <= 0.0:
        return 0.0
    grid = np.linspace(max(t_ref[0], t_sim[0]), min(t_ref[-1], t_sim[-1]), min(256, len(t_ref)))
    if len(grid) < 8:
        return 0.0
    a = np.interp(grid, t_ref, y_ref)
    b = np.interp(grid, t_sim, y_sim)
    a -= np.mean(a)
    b -= np.mean(b)
    if np.std(a) < 1e-12 or np.std(b) < 1e-12:
        return 0.0
    corr = np.correlate(a, b, mode="full")
    lag_idx = int(np.argmax(corr)) - (len(grid) - 1)
    max_lag_idx = max(1, len(grid) // 10)
    lag_idx = max(-max_lag_idx, min(max_lag_idx, lag_idx))
    step_s = float(grid[1] - grid[0])
    return float(lag_idx * step_s)


def _rmse(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.sqrt(np.mean((a - b) ** 2)))


def calibrate_model(
    netlist_path: str | Path,
    bench_csv: str | Path,
    params_to_fit: dict[str, dict[str, float]],
    signal_col: str,
    *,
    sim_signal: str | None = None,
    t_start_s: float | None = None,
    t_stop_s: float | None = None,
    holdout_csv: str | Path | None = None,
    noise_sigma: float | None = None,
    corr_threshold: float = 0.90,
    max_nfev: int = 12,
    pool: SimDaemonPool | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    """Identify and fit only identifiable parameters against a bench CSV waveform."""
    nl = Path(netlist_path).resolve()
    if not nl.is_file():
        raise FileNotFoundError(f"Netlist not found: {nl}")
    nl_doc = json.loads(nl.read_text(encoding="utf-8"))
    csv_path = Path(bench_csv).resolve()
    if not csv_path.is_file():
        raise FileNotFoundError(f"Bench CSV not found: {csv_path}")

    t_bench, y_bench = _load_bench_csv(csv_path, signal_col, t_start_s, t_stop_s)
    sig_id = sim_signal or signal_col
    run_t_stop = float(t_stop_s) if t_stop_s is not None else float(t_bench[-1])
    sigma = float(noise_sigma) if noise_sigma is not None and noise_sigma > 0.0 else max(1e-4, 0.01 * float(np.std(y_bench) or 1.0))

    pnames = sorted(params_to_fit.keys())
    nominal = np.array([float(params_to_fit[k]["nominal"]) for k in pnames], dtype=float)
    lo_b = np.array([float(params_to_fit[k]["min"]) for k in pnames], dtype=float)
    hi_b = np.array([float(params_to_fit[k]["max"]) for k in pnames], dtype=float)
    scales = np.array([max(1e-12, abs(n), 0.1 * (h - l)) for n, l, h in zip(nominal, lo_b, hi_b)], dtype=float)

    own_pool = pool is None
    active_pool = pool if pool is not None else SimDaemonPool(workers=workers)
    try:
        mid = active_pool.load_model(nl)["model_id"]
        with tempfile.TemporaryDirectory(prefix="sim_ys_cal_") as td:
            td_path = Path(td)

            def _sim_vec(vec: np.ndarray, tag: str) -> tuple[np.ndarray, np.ndarray]:
                pdict = {k: float(v) for k, v in zip(pnames, vec)}
                iv = _params_to_intervention(pdict, nl_doc)
                wfs = td_path / f"{tag}.wfs"
                res = active_pool.run_cold(mid, t_stop_s=run_t_stop, intervention=iv, wfs_out=wfs)
                if not res.get("ok") or not wfs.is_file():
                    raise RuntimeError(f"Calibration simulation failed ({tag}): {res.get('error')}")
                return _read_wfs_signal(wfs, sig_id)

            # Baseline + time-base alignment
            t0_sim, y0_sim = _sim_vec(nominal, "base")
            lag_s = _align_lag_s(t_bench, y_bench, t0_sim, y0_sim)
            t_grid = np.linspace(
                max(float(t_bench[0]), float(t0_sim[0] + lag_s)),
                min(float(t_bench[-1]), float(t0_sim[-1] + lag_s)),
                min(200, len(t_bench)),
            )
            y_target = np.interp(t_grid, t_bench, y_bench)
            y_base_interp = np.interp(t_grid, t0_sim + lag_s, y0_sim)
            rmse_before = _rmse(y_base_interp, y_target)
            max_err_before = float(np.max(np.abs(y_base_interp - y_target)))

            # Parallel central-difference Jacobian normalized by parameter scale & noise sigma
            jobs: list[dict[str, Any]] = []
            deltas = np.maximum(1e-6 * scales, 0.02 * (hi_b - lo_b))
            for j, name in enumerate(pnames):
                vp = nominal.copy()
                vm = nominal.copy()
                vp[j] = min(hi_b[j], nominal[j] + deltas[j])
                vm[j] = max(lo_b[j], nominal[j] - deltas[j])
                jobs.append({"id": f"jp_{j}", "intervention": _params_to_intervention({k: float(v) for k, v in zip(pnames, vp)}, nl_doc), "wfs_out": str(td_path / f"jp_{j}.wfs")})
                jobs.append({"id": f"jm_{j}", "intervention": _params_to_intervention({k: float(v) for k, v in zip(pnames, vm)}, nl_doc), "wfs_out": str(td_path / f"jm_{j}.wfs")})
            j_res = active_pool.run_cold_batch(mid, jobs, t_stop_s=run_t_stop)

            n_pts = len(t_grid)
            n_p = len(pnames)
            J = np.zeros((n_pts, n_p), dtype=float)
            for j in range(n_p):
                rp, rm = j_res[2 * j], j_res[2 * j + 1]
                vp_val = min(hi_b[j], nominal[j] + deltas[j])
                vm_val = max(lo_b[j], nominal[j] - deltas[j])
                step_norm = (vp_val - vm_val) / scales[j]
                if not rp.get("ok") or not rm.get("ok") or step_norm <= 1e-15:
                    continue
                tp, yp = _read_wfs_signal(Path(jobs[2 * j]["wfs_out"]), sig_id)
                tm, ym = _read_wfs_signal(Path(jobs[2 * j + 1]["wfs_out"]), sig_id)
                yp_i = np.interp(t_grid, tp + lag_s, yp)
                ym_i = np.interp(t_grid, tm + lag_s, ym)
                J[:, j] = (yp_i - ym_i) / (step_norm * sigma)

            # Fisher Information Matrix & SVD / correlation identifiability analysis
            fim = J.T @ J
            sens_norms = np.linalg.norm(J, axis=0)
            max_sens = float(np.max(sens_norms)) if n_p > 0 else 0.0
            _, svals, _ = np.linalg.svd(J, full_matrices=False) if n_p > 0 else (None, np.array([]), None)

            reg = max(1e-8, 1e-6 * float(np.max(np.diag(fim))) if n_p > 0 else 1e-8)
            cov = np.linalg.pinv(fim + reg * np.eye(n_p))
            std_d = np.sqrt(np.maximum(np.diag(cov), 1e-30))
            corr = cov / np.outer(std_d, std_d)
            corr = np.clip(corr, -1.0, 1.0)

            ident_status: dict[str, str] = {}
            confounded_pairs: list[dict[str, Any]] = []
            advice: list[str] = []
            for j, name in enumerate(pnames):
                if max_sens <= 1e-9 or sens_norms[j] < 0.01 * max_sens:
                    ident_status[name] = "UNIDENTIFIABLE"
                    advice.append(
                        f"Parameter '{name}' shows negligible sensitivity on '{sig_id}'; "
                        "add a direct node/current probe or operating-point step sensitive to it."
                    )
                else:
                    ident_status[name] = "IDENTIFIABLE"

            for i in range(n_p):
                for j in range(i + 1, n_p):
                    if ident_status[pnames[i]] == "UNIDENTIFIABLE" or ident_status[pnames[j]] == "UNIDENTIFIABLE":
                        continue
                    rij = float(corr[i, j])
                    if abs(rij) > corr_threshold:
                        confounded_pairs.append({
                            "pair": [pnames[i], pnames[j]],
                            "correlation": round(rij, 4),
                        })
                        # Keep the stronger-sensitivity parameter identifiable; mark weaker one CONFOUNDED
                        weaker = pnames[j] if sens_norms[i] >= sens_norms[j] else pnames[i]
                        ident_status[weaker] = "CONFOUNDED"
                        advice.append(
                            f"'{pnames[i]}' and '{pnames[j]}' are confounded (|r|={abs(rij):.3f}); "
                            "add synchronized gate-voltage and branch-current capture or load-step excitation to separate them."
                        )

            fit_idx = [j for j, name in enumerate(pnames) if ident_status[name] == "IDENTIFIABLE"]
            fitted_vec = nominal.copy()
            fit_evals = 0
            if fit_idx:
                x0 = np.array([nominal[j] / scales[j] for j in fit_idx], dtype=float)
                lb = np.array([lo_b[j] / scales[j] for j in fit_idx], dtype=float)
                ub = np.array([hi_b[j] / scales[j] for j in fit_idx], dtype=float)

                def _resid(x_scaled: np.ndarray) -> np.ndarray:
                    nonlocal fit_evals
                    fit_evals += 1
                    cand = nominal.copy()
                    for k_pos, j_idx in enumerate(fit_idx):
                        cand[j_idx] = float(x_scaled[k_pos] * scales[j_idx])
                    ts, ys = _sim_vec(cand, f"fit_{fit_evals}")
                    ys_i = np.interp(t_grid, ts + lag_s, ys)
                    return (ys_i - y_target) / sigma

                ls = least_squares(_resid, x0, bounds=(lb, ub), max_nfev=max_nfev, method="trf")
                for k_pos, j_idx in enumerate(fit_idx):
                    fitted_vec[j_idx] = float(ls.x[k_pos] * scales[j_idx])

            tf_sim, yf_sim = _sim_vec(fitted_vec, "final")
            yf_interp = np.interp(t_grid, tf_sim + lag_s, yf_sim)
            rmse_after = _rmse(yf_interp, y_target)
            max_err_after = float(np.max(np.abs(yf_interp - y_target)))

            holdout_metrics: dict[str, Any] | None = None
            if holdout_csv is not None:
                hc = Path(holdout_csv).resolve()
                if hc.is_file():
                    th, yh = _load_bench_csv(hc, signal_col, None, None)
                    h_stop = float(th[-1])
                    pdict_f = {k: float(v) for k, v in zip(pnames, fitted_vec)}
                    h_wfs = td_path / "holdout.wfs"
                    active_pool.run_cold(mid, t_stop_s=h_stop, intervention=_params_to_intervention(pdict_f, nl_doc), wfs_out=h_wfs)
                    ths, yhs = _read_wfs_signal(h_wfs, sig_id)
                    yh_interp = np.interp(th, ths + lag_s, yhs)
                    holdout_metrics = {
                        "holdout_csv": str(hc),
                        "rmse": round(_rmse(yh_interp, yh), 9),
                        "max_abs_err": round(float(np.max(np.abs(yh_interp - yh))), 9),
                    }

            param_report: list[dict[str, Any]] = []
            for j, name in enumerate(pnames):
                param_report.append({
                    "name": name,
                    "initial": round(float(nominal[j]), 9),
                    "fitted": round(float(fitted_vec[j]), 9),
                    "status": ident_status[name],
                    "sensitivity_norm": round(float(sens_norms[j]), 6),
                    "frozen_in_fit": j not in fit_idx,
                })

            return {
                "schema": SCHEMA,
                "ok": True,
                "netlist": str(nl),
                "bench_csv": str(csv_path),
                "signal": sig_id,
                "time_lag_s": round(lag_s, 12),
                "noise_sigma": round(sigma, 9),
                "singular_values": [round(float(s), 6) for s in svals.tolist()],
                "parameters": param_report,
                "confounded_pairs": confounded_pairs,
                "measurement_advice": advice or ["All fitted parameters appear locally identifiable on the supplied waveform."],
                "rmse_before": round(rmse_before, 9),
                "rmse_after": round(rmse_after, 9),
                "max_abs_err_before": round(max_err_before, 9),
                "max_abs_err_after": round(max_err_after, 9),
                "fit_evals": fit_evals,
                "holdout": holdout_metrics,
                "evidence_grade": "INFERRED",
            }
    finally:
        if own_pool:
            active_pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS automatic model calibration with FIM identifiability")
    parser.add_argument("netlist")
    parser.add_argument("--bench-csv", required=True)
    parser.add_argument("--params-json", required=True)
    parser.add_argument("--signal", required=True)
    parser.add_argument("--sim-signal", default=None)
    parser.add_argument("--holdout-csv", default=None)
    parser.add_argument("--max-nfev", type=int, default=12)
    args = parser.parse_args(argv)
    params = json.loads(Path(args.params_json).read_text(encoding="utf-8")) if Path(args.params_json).is_file() else json.loads(args.params_json)
    rep = calibrate_model(
        args.netlist, args.bench_csv, params, args.signal,
        sim_signal=args.sim_signal, holdout_csv=args.holdout_csv, max_nfev=args.max_nfev,
    )
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
