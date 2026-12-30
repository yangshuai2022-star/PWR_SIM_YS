"""Exercise the single-channel Battery Formation model through its native SIM_YS runner."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import BadZipFile

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT), str(HERE.parent / "shared")]

from native_build import invoke
from tools.analyze_wfs import _analyze_gate_pair, _load_wfs


def check(name: str, passed: bool, value: object, limit: object) -> dict:
    return {"id": name, "passed": bool(passed), "value": value, "limit": limit}


def analyze(wfs: Path, native: dict, discharging: bool) -> tuple[dict, list[dict]]:
    manifest, axes, wave = _load_wfs(wfs)
    signals = {entry["id"]: entry["axis"] for entry in manifest["signals"]}
    if not all(np.isfinite(axis).all() and np.all(np.diff(axis) >= 0) for axis in axes.values()):
        raise ValueError("Nonfinite or nonmonotonic WFS time axes")
    if not all(np.isfinite(samples).all() for samples in wave.values()):
        raise ValueError("Nonfinite WFS waveform")
    t = axes[signals["vbat_v"]]
    before = (0.035 <= t) & (t <= 0.095) if discharging else ((0.006 <= t) & (t <= 0.016))
    tail = 0.25 <= t
    if before.sum() < 100 or tail.sum() < 500 or float(t[-1]) < 0.2999:
        raise ValueError("Incomplete WFS capture")
    vbat, current, reference, cv = (wave[k] for k in ("vbat_v", "ibat_a", "iref_a", "cv_active"))
    adc_v, adc_i = wave["adc_vbat"], wave["adc_ibat"]
    duty = wave["duty"]
    tg = axes[signals["pwm_h"]]
    gate = _analyze_gate_pair(tg, wave["pwm_h"], tg, wave["pwm_l"],
                              np.ones(tg.shape, dtype=bool), "pwm_h", "pwm_l")
    frequency = gate["switching_freq_hz"]
    deadtimes = [gate["min_deadtime_red_ns"], gate["min_deadtime_fed_ns"]]
    first_current, final_current = float(current[before].mean()), float(current[tail].mean())
    final_op_v, peak_v = float(vbat[tail].mean()), float(vbat.max())
    batt_w = float(wave["pbat_w"][tail].mean())
    bus_w = float(wave["pbus_w"][tail].mean())
    charge = float(wave["charge_c"][-1])
    integral_c = float(np.sum(np.diff(t) * (current[:-1] + current[1:]) * 0.5))
    sensor_error = float(np.max(np.abs(vbat - wave["ocv_v"] - wave["polarization_v"] - 0.025 * current)))
    cv_fraction = float(cv[tail].mean())
    cv_edges = t[1:][(cv[:-1] == 0) & (cv[1:] == 1)]
    cv_start = float(cv_edges[0]) if cv_edges.size > 0 else None
    observed = {
        **native,
        "before_event_mean_current_a": first_current,
        "tail_current_a": final_current,
        "tail_reference_a": float(reference[tail].mean()),
        "tail_terminal_v": final_op_v,
        "peak_terminal_v": peak_v,
        "tail_battery_power_w": batt_w,
        "tail_bus_power_w": bus_w,
        "net_charge_c": charge,
        "cv_start_s": cv_start,
        "observed_pwm_hz": frequency,
        "gate_deadtime_ns": deadtimes,
        "gate_overlap_samples": gate["shoot_through_samples"],
    }
    adc_codes = np.concatenate((adc_v, adc_i))
    checks = [
        check("rested_initial_cell", abs(float(vbat[0]) - 3.90) < 1e-6 and abs(float(current[0])) < 1e-6,
              [float(vbat[0]), float(current[0])], [3.9, 0.0]),
        check("adc_rate_and_overruns", 4685 <= native["adc_isr_calls"] <= 4689
              and native["adc_isr_overruns"] == 0, [native["adc_isr_calls"], native["adc_isr_overruns"]],
              [4685, 4689, 0]),
        check("adc_codes", adc_codes.min() >= 0 and adc_codes.max() <= 65535
              and np.all(adc_codes == np.floor(adc_codes)),
              [int(adc_codes.min()), int(adc_codes.max())], [0, 65535]),
        check("bipolar_current_sign", np.all(adc_i[tail] < 32768) if discharging else np.all(adc_i[tail] > 32768),
              float(adc_i[tail].mean()), "< 32768 for discharge, > 32768 for charge"),
        check("battery_equivalent_circuit", sensor_error < 1e-10 and abs(charge - integral_c) < 0.004,
              [sensor_error, abs(charge - integral_c)], [1e-10, 0.004]),
        check("loss_and_power_sign", bus_w > batt_w and (batt_w < 0.0 and bus_w < 0.0 if discharging
              else batt_w > 0.0 and bus_w > 0.0), [bus_w, batt_w], "bus power − battery power > 0 W"),
        check("active_pwm", frequency is not None and abs(frequency - 187500.0) < 1000.0
              and 0.1 <= duty.min() < duty.max() <= 0.7 and float(np.ptp(duty)) > 0.015,
              frequency, [186500.0, 188500.0]),
        check("deadband_and_no_overlap", gate["shoot_through_samples"] == 0 and all(
              value is not None and abs(value - 150.0) < 3.0 for value in deadtimes),
              [*deadtimes, gate["shoot_through_samples"]], [150.0, 150.0, 0]),
    ]
    if discharging:
        checks += [
            check("discharge_current_command", abs(first_current + 1.0) < 0.03 and abs(final_current + 3.0) < 0.03,
                  [first_current, final_current], [-1.0, -3.0]),
            check("discharge_voltage_and_charge_direction", final_op_v > 2.8 and charge < 0
                  and cv_fraction == 0.0, [final_op_v, charge, cv_fraction], [2.8, 0.0, 0.0]),
        ]
    else:
        checks += [
            check("constant_current", abs(first_current - 5.0) < 0.05 and float(cv[before].mean()) == 0.0,
                  first_current, 5.0),
            check("cc_to_cv", cv_start is not None and 0.016 < cv_start < 0.075 and cv_fraction > 0.98,
                  [cv_start, cv_fraction], [0.016, 0.075, 0.98]),
            check("constant_voltage_current_taper", abs(final_op_v - 4.2) < 0.006 and peak_v < 4.28
                  and 1.9 < final_current < 3.2 and charge > 0.0,
                  [final_op_v, final_current, peak_v], [4.2, [1.9, 3.2], 4.28]),
        ]
    return observed, checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("charge_cc_cv", "discharge_current_step"))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    wfs = out / "waveforms.wfs"
    result = {"status": "FAIL", "wfs_path": str(wfs), "metrics": {}, "checks": []}
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise ValueError("out-dir must be unique or empty")
        prebuilt_dir = os.environ.get("SIM_YS_PREBUILT_BIN_DIR")
        prebuilt = (Path(prebuilt_dir) / ("battery_formation_model.exe" if os.name == "nt" else "battery_formation_model")) if prebuilt_dir else None
        if prebuilt and prebuilt.is_file():
            exe = prebuilt.resolve()
        else:
            cache_root = os.environ.get("SIM_YS_DEMO_BUILD_CACHE")
            build = Path(cache_root).resolve() / "tida_010086_battery" if cache_root else out / "build"
            if not (build / "CMakeCache.txt").is_file():
                invoke(["cmake", "-S", HERE, "-B", build, "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_TESTING=OFF"],
                       out / "build.log", 80)
            invoke(["cmake", "--build", build, "--config", "Release", "--target", "battery_formation_model",
                    "--parallel", "4"], out / "build.log", 100)
            exe = build / "bin" / ("battery_formation_model.exe" if os.name == "nt" else "battery_formation_model")
        discharging = args.scenario == "discharge_current_step"
        command = [exe, "--wfs-out", wfs]
        if discharging:
            command.append("--discharge")
        native = json.loads(invoke(command, out / "solver.log", 30))
        metrics, checks = analyze(wfs, native, discharging)
        result.update(metrics=metrics, checks=checks)
        if all(item["passed"] for item in checks):
            result["status"] = "PASS"
    except (OSError, RuntimeError, ValueError, KeyError, BadZipFile, subprocess.TimeoutExpired) as error:
        result["error"] = str(error)
    print(json.dumps(result, allow_nan=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
