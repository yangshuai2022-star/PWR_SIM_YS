#!/usr/bin/env python3
"""Multi-core parallel Virtual FRA sweep & power_control_tools.fra auto-design pipeline."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from power_control_tools import (
    ControllerKind,
    DigitalTransferFunction,
    DiscretizationMethod,
    render_c99_single_file,
)
from power_control_tools.fra import (
    FRAMeasurementKind,
    FRASourceFormat,
    analyze_fra_quality,
    analyze_loop_response,
    auto_design_controller,
    deembed_controller,
    digital_frequency_response,
    fit_rational_frequency_response,
    load_fra_file,
)


def _run_single_point(task: tuple) -> dict:
    runner, mode, ckpt_path, sim_mode, fra_mode, freq_hz, init_amp, settle_cycles, meas_cycles, config_path = task
    amp = float(init_amp)
    last_data = None
    attempts = 0
    for attempt in range(4):
        attempts = attempt + 1
        cmd = [
            runner,
            "--mode", sim_mode,
            "--load-ckpt", ckpt_path,
            "--fra-mode", fra_mode,
            "--fra-freq", f"{freq_hz:.12g}",
            "--fra-amp", f"{amp:.12g}",
            "--fra-settle", str(settle_cycles),
            "--fra-meas", str(meas_cycles),
        ]
        if config_path:
            cmd.extend(["--config", config_path])
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Runner failed at {freq_hz:.3f} Hz: {proc.stdout}\n{proc.stderr}")
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
        if not lines:
            raise RuntimeError(f"Missing JSON FRA line at {freq_hz:.3f} Hz: {proc.stdout}")
        data = json.loads(lines[-1])
        data["used_amp"] = amp
        data["attempts"] = attempts
        last_data = data
        if not data.get("saturated", False) and data.get("exc_mag", 0.0) >= 1e-9:
            break
        if data.get("saturated", False):
            amp *= 0.5
        elif data.get("exc_mag", 0.0) < 1e-9:
            amp *= 2.0
    assert last_data is not None
    return last_data


def _load_dtf_from_json(path: Path) -> tuple[DigitalTransferFunction, dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    fs_hz = float(raw["fs_hz"])
    if "b" in raw and "a" in raw:
        b = tuple(float(v) for v in raw["b"])
        a = tuple(float(v) for v in raw["a"])
    elif "sos" in raw:
        from scipy import signal as sp_sig
        b_arr, a_arr = sp_sig.sos2tf(np.asarray(raw["sos"], dtype=float))
        b = tuple(float(v) for v in b_arr)
        a = tuple(float(v) for v in a_arr)
    else:
        raise ValueError(f"Controller JSON missing b/a or sos: {path}")
    dtf = DigitalTransferFunction(b, a, fs_hz, raw.get("name", "Controller"), raw.get("source", str(path))).normalized()
    return dtf, raw


def _save_dtf_json(dtf: DigitalTransferFunction, path: Path, u_min: float, u_max: float, source_note: str) -> None:
    d = dtf.normalized()
    payload = {
        "name": d.name,
        "fs_hz": float(d.sample_rate_hz),
        "u_min": float(u_min),
        "u_max": float(u_max),
        "b": [float(v) for v in d.b],
        "a": [float(v) for v in d.a],
        "sos": [[float(x) for x in row] for row in d.sos],
        "source": source_note,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def run_fra_sweep(
    *,
    runner: Path,
    fra_mode: str,
    sim_mode: str | None = None,
    ctrl_json: Path | None = None,
    f_start: float = 100.0,
    f_stop: float = 45000.0,
    points: int = 240,
    amp: float = 0.020,
    settle_cycles: int = 6,
    meas_cycles: int = 8,
    warm_t_stop: float = 0.0045,
    workers: int | None = None,
    out_csv: Path,
    auto_design: bool = False,
    controller_kind: str = "3p3z",
    target_fc: float = 7000.0,
    target_pm: float = 55.0,
    out_ctrl_json: Path | None = None,
    out_ctrl_h: Path | None = None,
    ctrl_prefix: str = "BUCK_VMC_TUNED",
    fit_plant: bool = False,
    runner_config: Path | None = None,
) -> dict:
    t_begin = time.perf_counter()
    if sim_mode is None:
        sim_mode = "open-loop" if fra_mode == "plant" else "closed-loop"
    max_workers = max(1, workers or (os.cpu_count() or 2))

    freqs = np.geomspace(float(f_start), float(f_stop), int(points))
    out_csv.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        ckpt_path = Path(tmpdir) / "warm_start.ckpt"
        ckpt_cmd = [
            str(runner),
            "--mode", sim_mode,
            "--save-ckpt", str(ckpt_path),
            "--t-stop", f"{warm_t_stop:.9g}",
        ]
        if ctrl_json is not None:
            ckpt_cmd.extend(["--ctrl-json", str(ctrl_json)])
        if runner_config is not None:
            ckpt_cmd.extend(["--config", str(runner_config)])
        ckpt_proc = subprocess.run(ckpt_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
        if ckpt_proc.returncode != 0 or not ckpt_path.is_file():
            raise RuntimeError(f"Warm-start checkpoint failed: {ckpt_proc.stdout}\n{ckpt_proc.stderr}")

        cfg_str = str(runner_config) if runner_config is not None else ""
        tasks = [
            (str(runner), fra_mode, str(ckpt_path), sim_mode, fra_mode,
             float(f), float(amp), int(settle_cycles), int(meas_cycles), cfg_str)
            for f in freqs
        ]
        if max_workers == 1:
            results = [_run_single_point(t) for t in tasks]
        else:
            with ProcessPoolExecutor(max_workers=max_workers) as pool:
                results = list(pool.map(_run_single_point, tasks, chunksize=1))

    results.sort(key=lambda r: float(r["freq_hz"]))

    # Write canonical 3-column CSV loadable directly by power_control_tools.fra.load_fra_file.
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Frequency_Hz", "Gain_dB", "Phase_deg"])
        for r in results:
            writer.writerow([f"{r['freq_hz']:.9g}", f"{r['gain_db']:.9g}", f"{r['phase_deg']:.9g}"])

    meas = load_fra_file(out_csv, FRASourceFormat.GENERIC)
    quality = analyze_fra_quality(meas)
    complex_resp = meas.complex_response()

    ctrl_dtf = None
    ctrl_raw = {}
    if ctrl_json is not None:
        ctrl_dtf, ctrl_raw = _load_dtf_from_json(ctrl_json)

    fs_hz = float(ctrl_dtf.sample_rate_hz) if ctrl_dtf is not None else 100e3
    u_min = float(ctrl_raw.get("u_min", 0.02))
    u_max = float(ctrl_raw.get("u_max", 0.90))

    stability_summary = None
    if fra_mode == "complete_loop":
        stab = analyze_loop_response(meas.frequency_hz, complex_resp)
        stability_summary = {
            "main_crossover_hz": stab.main_crossover_hz,
            "phase_margin_deg": stab.phase_margin_deg,
            "gain_margin_db": stab.gain_margin_db,
            "worst_phase_margin_deg": stab.worst_phase_margin_deg,
            "worst_gain_margin_db": stab.worst_gain_margin_db,
            "ms": float(stab.ms) if math.isfinite(stab.ms) else None,
            "mt": float(stab.mt) if math.isfinite(stab.mt) else None,
            "status": stab.status,
        }

    plant_resp = complex_resp
    deembed_summary = None
    if fra_mode == "complete_loop" and ctrl_dtf is not None:
        c_resp = digital_frequency_response(ctrl_dtf, meas.frequency_hz)
        de = deembed_controller(complex_resp, c_resp)
        plant_resp = de.equivalent_plant
        deembed_summary = {
            "passed": bool(de.passed),
            "magnitude_error_db_max": float(de.magnitude_error_db_max),
            "phase_error_deg_max": float(de.phase_error_deg_max),
        }

    fit_summary = None
    if fit_plant:
        fit = fit_rational_frequency_response(meas.frequency_hz, plant_resp, max_order=3)
        fit_summary = {
            "order_p": int(fit.plant.pole_count) if hasattr(fit.plant, "pole_count") else None,
            "rms_mag_db": float(fit.metrics.magnitude_rms_db) if hasattr(fit, "metrics") else None,
            "rms_phase_deg": float(fit.metrics.phase_rms_deg) if hasattr(fit, "metrics") else None,
        }

    auto_summary = None
    if auto_design:
        if fra_mode == "complete_loop" and ctrl_dtf is None:
            raise ValueError("--auto-design in complete_loop mode requires --ctrl-json for controller de-embedding")
        design = auto_design_controller(
            meas.frequency_hz,
            plant_resp,
            controller_kind=ControllerKind(controller_kind),
            sample_rate_hz=fs_hz,
            discretization_method=DiscretizationMethod.TUSTIN,
            target_crossover_hz=float(target_fc),
            target_phase_margin_deg=float(target_pm),
        )
        if design.selected is None:
            raise RuntimeError(f"Auto design failed: {design.status} - {design.message}")
        sel = design.selected
        json_path = out_ctrl_json or out_csv.with_name(f"{out_csv.stem}_designed_ctrl.json")
        hdr_path = out_ctrl_h or out_csv.with_name(f"{out_csv.stem}_designed_ctrl.h")
        _save_dtf_json(sel.controller, json_path, u_min, u_max,
                       f"Virtual FRA auto-design Fc={sel.achieved_crossover_hz:.1f}Hz PM={sel.achieved_phase_margin_deg:.1f}deg")
        hdr_text = render_c99_single_file(sel.controller, prefix=ctrl_prefix)
        hdr_path.parent.mkdir(parents=True, exist_ok=True)
        hdr_path.write_text(hdr_text, encoding="utf-8")
        auto_summary = {
            "status": design.status,
            "fallback_used": bool(design.fallback_used),
            "accepted": bool(sel.accepted),
            "controller_kind": sel.controller_kind.value,
            "achieved_crossover_hz": sel.achieved_crossover_hz,
            "achieved_phase_margin_deg": sel.achieved_phase_margin_deg,
            "gain_margin_db": sel.gain_margin_db,
            "ms": float(sel.ms) if math.isfinite(sel.ms) else None,
            "mt": float(sel.mt) if math.isfinite(sel.mt) else None,
            "out_ctrl_json": str(json_path),
            "out_ctrl_h": str(hdr_path),
        }

    elapsed_s = time.perf_counter() - t_begin
    sat_points = [float(r["freq_hz"]) for r in results if r.get("saturated", False)]
    meta = {
        "measurement_kind": FRAMeasurementKind.COMPLETE_LOOP.value if fra_mode == "complete_loop" else FRAMeasurementKind.PLANT.value,
        "runner": str(runner),
        "sim_mode": sim_mode,
        "fs_hz": fs_hz,
        "operating_point": {"warm_t_stop_s": warm_t_stop, "points": len(results), "init_amp": amp},
        "workers": max_workers,
        "elapsed_s": elapsed_s,
        "saturated_points": sat_points,
        "controller_hz": ctrl_raw if ctrl_raw else None,
        "stability_metrics": stability_summary,
        "deembed": deembed_summary,
        "fit_plant": fit_summary,
        "quality_summary": {
            "status": quality.status,
            "warning_count": quality.warning_count,
            "median_points_per_decade": float(quality.median_points_per_decade),
            "issues": [
                {"frequency_hz": iss.frequency_hz, "kind": iss.kind,
                 "severity": iss.severity, "message": iss.message}
                for iss in quality.issues
            ],
        },
        "auto_design_summary": auto_summary,
        "points": results,
    }
    meta_path = out_csv.with_suffix(".json")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return meta


def _default_runner() -> Path:
    for cand in (
        ROOT / "build" / "buck_vmc_sim",
        ROOT / "bin" / "buck_vmc_sim",
        ROOT / "bin" / "buck_vmc_sim.exe",
    ):
        if cand.is_file():
            return cand
    return ROOT / "build" / "buck_vmc_sim"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-core parallel Virtual FRA sweep for SIM_YS.")
    parser.add_argument("--runner", type=Path, default=_default_runner())
    parser.add_argument("--mode", choices=("complete_loop", "plant"), default="complete_loop")
    parser.add_argument("--sim-mode", choices=("open-loop", "closed-loop"), default=None)
    parser.add_argument("--ctrl-json", type=Path, default=None)
    parser.add_argument("--f-start", type=float, default=100.0)
    parser.add_argument("--f-stop", type=float, default=45000.0)
    parser.add_argument("--points", type=int, default=240)
    parser.add_argument("--amp", type=float, default=0.020)
    parser.add_argument("--settle-cycles", type=int, default=6)
    parser.add_argument("--meas-cycles", type=int, default=8)
    parser.add_argument("--warm-t-stop", type=float, default=0.0045)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--out-csv", type=Path, default=ROOT / "build" / "fra_sweep.csv")
    parser.add_argument("--auto-design", action="store_true")
    parser.add_argument("--controller-kind", type=str, default="3p3z")
    parser.add_argument("--target-fc", type=float, default=7000.0)
    parser.add_argument("--target-pm", type=float, default=55.0)
    parser.add_argument("--out-ctrl-json", type=Path, default=None)
    parser.add_argument("--out-ctrl-h", type=Path, default=None)
    parser.add_argument("--ctrl-prefix", type=str, default="BUCK_VMC_TUNED")
    parser.add_argument("--fit-plant", action="store_true")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)

    meta = run_fra_sweep(
        runner=args.runner,
        fra_mode=args.mode,
        sim_mode=args.sim_mode,
        ctrl_json=args.ctrl_json,
        f_start=args.f_start,
        f_stop=args.f_stop,
        points=args.points,
        amp=args.amp,
        settle_cycles=args.settle_cycles,
        meas_cycles=args.meas_cycles,
        warm_t_stop=args.warm_t_stop,
        workers=args.workers,
        out_csv=args.out_csv,
        auto_design=args.auto_design,
        controller_kind=args.controller_kind,
        target_fc=args.target_fc,
        target_pm=args.target_pm,
        out_ctrl_json=args.out_ctrl_json,
        out_ctrl_h=args.out_ctrl_h,
        ctrl_prefix=args.ctrl_prefix,
        fit_plant=args.fit_plant,
        runner_config=args.config,
    )
    print(json.dumps({
        "out_csv": str(args.out_csv),
        "points": len(meta["points"]),
        "median_points_per_decade": round(meta["quality_summary"]["median_points_per_decade"], 2),
        "elapsed_s": round(meta["elapsed_s"], 3),
        "workers": meta["workers"],
        "saturated_points": len(meta["saturated_points"]),
        "stability_metrics": meta["stability_metrics"],
        "auto_design_summary": meta["auto_design_summary"],
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
