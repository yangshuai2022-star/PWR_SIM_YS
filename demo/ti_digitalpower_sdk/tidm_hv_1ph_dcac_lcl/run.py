"""Build and verify the independent sampled-current LCL inverter demo."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT), str(HERE.parent / "shared")]
from native_build import invoke
from tools.analyze_wfs import _load_wfs

LINE_HZ = 60.0
SWITCH_PERIOD = 50e-6
ADC_LATENCY = 400e-9
LI, CF, LG = 3e-3, 1e-6, 0.94e-3
RI, RD, RG = 0.18, 12.0, 0.11


def load(wfs: Path) -> tuple[np.ndarray, np.ndarray, dict]:
    manifest, axes, wave = _load_wfs(wfs)
    entries = {entry["id"]: entry["axis"] for entry in manifest["signals"]}
    plant_t, adc_t = (axes[entries[key]] for key in ("grid_v", "adc_grid_v"))
    if (plant_t.size < 99000 or adc_t.size < 9990 or
            not np.isclose(plant_t[-1], 0.5, atol=1e-9)):
        raise ValueError("Incomplete LCL waveform capture")
    if not all(np.isfinite(axis).all() and np.all(np.diff(axis) > 0) for axis in axes.values()):
        raise ValueError("Nonfinite or nonmonotonic WFS time axes")
    if not all(np.isfinite(samples).all() for samples in wave.values()):
        raise ValueError("Nonfinite WFS waveform")
    return plant_t, adc_t, wave


def mid(signal: np.ndarray) -> np.ndarray:
    return 0.5 * (signal[:-1] + signal[1:])


def integral(t: np.ndarray, y: np.ndarray) -> float:
    return float(np.sum(np.diff(t) * mid(y)))


def check(name: str, passed: bool, value: object, limit: object) -> dict:
    return {"id": name, "passed": bool(passed), "value": value, "limit": limit}


def mean_in_window(t: np.ndarray, y: np.ndarray, start: float, stop: float) -> float:
    window = (start <= t) & (t <= stop)
    times = t[window]
    return integral(times, y[window]) / float(times[-1] - times[0])


def analyze(wfs: Path, bypass: Path, native: dict, step: bool) -> tuple[dict, list[dict]]:
    t, adc_t, w = load(wfs)
    tb, ab, wb = load(bypass)
    dt = np.diff(t)
    va, ia, ii, vc, ic, vn, vi, power = (w[key] for key in (
        "grid_v", "grid_a", "inv_a", "cap_v", "cap_a", "node_v", "bridge_v", "grid_power_w"))
    early = (0.15, 13.0 / LINE_HZ)
    late = (0.35, 0.50)
    tail = (late[0] <= t) & (t <= late[1])
    adc_tail = adc_t >= late[0]
    target_pre, target_post = (160.0, 350.0) if step else (300.0, 300.0)
    p_pre, p_post = (mean_in_window(t, power, *window) for window in (early, late))
    bypass_p = mean_in_window(tb, wb["grid_power_w"], *late)
    tv2 = integral(t[tail], va[tail] ** 2)
    ti2 = integral(t[tail], ia[tail] ** 2)
    pf = integral(t[tail], power[tail]) / np.sqrt(tv2 * ti2) if tv2 > 0 and ti2 > 0 else 0.0

    # Bridge voltage remains at its value after each recorded switching event until the next one.
    inverter_energy = float(np.sum(dt * vi[:-1] * mid(ii)))
    grid_energy = integral(t, power)
    loss_energy = integral(t, RI * ii ** 2 + RD * ic ** 2 + RG * ia ** 2)
    storage = 0.5 * (LI * ii ** 2 + CF * vc ** 2 + LG * ia ** 2)
    stored_delta = float(storage[-1] - storage[0])
    energy_residual = inverter_energy - grid_energy - loss_energy - stored_delta
    energy_error = abs(energy_residual) / max(abs(inverter_energy), 1.0)
    increments = (
        (vi[:-1] - RI * mid(ii) - mid(vn)) * dt / LI,
        mid(ii - ia) * dt / CF,
        (mid(vn) - RG * mid(ia) - mid(va)) * dt / LG,
    )
    lcl_errors = [
        float(np.sum(abs(np.diff(x) - inc)) / max(np.sum(abs(inc)), 1e-12))
        for x, inc in zip((ii, vc, ia), increments)
    ]
    kcl_error = float(np.max(abs(ii - ia - ic)))
    damping_error = float(np.max(abs(vn - vc - RD * ic)))

    gate_a, gate_b = w["leg_a_h"], w["leg_b_h"]
    pwm_rates = []
    for gate in (gate_a, gate_b):
        edges = t[1:][(gate[:-1] == 0) & (gate[1:] == 1)]
        pwm_rates.append(float((len(edges) - 1) / (edges[-1] - edges[0])) if len(edges) > 1 else 0.0)
    bridge_levels = np.unique(vi).tolist()
    gates_drive_bridge = np.array_equal(vi, 380.0 * (gate_a - gate_b))
    load_times = adc_t[:-1] - ADC_LATENCY + SWITCH_PERIOD
    after = np.searchsorted(t, load_times + 1e-9, side="right") - 1
    before = np.searchsorted(t, adc_t[:-1] + 1.2e-6, side="right") - 1
    active_modulation = w["leg_a_duty"] - w["leg_b_duty"]
    next_zero_error = float(np.max(abs(active_modulation[after] - w["modulation_cmd"][:-1])))
    applied_early_error = float(np.max(abs(active_modulation[before] - w["modulation_cmd"][:-1])))

    adc_errors = {}
    adc_ranges = {}
    for key, waveform, span in (("adc_grid_v", va, 400.0), ("adc_grid_a", ia, 20.0)):
        samples = np.interp(adc_t - 300e-9, t, waveform)
        estimate = np.floor((samples / span + 0.5) * 4096.0)
        adc_errors[key] = float(np.max(abs(estimate - w[key])))
        adc_ranges[key] = [float(w[key].min()), float(w[key].max())]
    predicted_phase = 2.0 * np.pi * LINE_HZ * (adc_t - ADC_LATENCY + SWITCH_PERIOD)
    pll_error = abs(w["pll_unit_sine"] - np.sin(predicted_phase))
    initial_pll_error = float(pll_error[0])
    final_pll_error = float(np.sqrt(np.mean(pll_error[adc_tail] ** 2)))
    pll_range = [float(w["pll_hz"][adc_tail].min()), float(w["pll_hz"][adc_tail].max())]
    cap_pk = float(np.max(abs(ic)))
    cap_vpp = float(np.ptp(vc))
    grid_peak = float(np.max(abs(ia)))

    metrics = {
        **native,
        "pre_grid_power_w": p_pre,
        "final_grid_power_w": p_post,
        "bypass_grid_power_w": bypass_p,
        "effective_power_factor": float(pf),
        "grid_current_rms_a": float(np.sqrt(ti2 / (t[tail][-1] - t[tail][0]))),
        "grid_current_peak_a": grid_peak,
        "capacitor_voltage_vpp": cap_vpp,
        "capacitor_peak_current_a": cap_pk,
        "lcl_state_integration_relative_errors": lcl_errors,
        "lcl_energy_balance_j": [inverter_energy, grid_energy, loss_energy, stored_delta],
        "lcl_energy_balance_residual_j": energy_residual,
        "lcl_energy_balance_relative_error": energy_error,
        "pwm_leg_hz": pwm_rates,
        "bridge_levels_v": bridge_levels,
        "pwm_next_zero_max_error_pu": next_zero_error,
        "adc_code_ranges": adc_ranges,
        "adc_max_model_error_codes": adc_errors,
        "pll_initial_sine_error_pu": initial_pll_error,
        "pll_tail_sine_rmse_pu": final_pll_error,
        "pll_tail_frequency_range_hz": pll_range,
    }
    checks = [
        check("adc_isr_rate_and_no_overruns", native["adc_isr_calls"] == adc_t.size == 10000
              and native["adc_isr_overruns"] == 0 and abs(adc_t[0] - ADC_LATENCY) < 1e-9
              and np.allclose(np.diff(adc_t), SWITCH_PERIOD, rtol=0, atol=1e-9),
              [native["adc_isr_calls"], native["adc_isr_overruns"], float(adc_t[0])], [10000, 0, ADC_LATENCY]),
        check("adc_independent_bipolar_spans", all(0 < lo < hi < 4095 for lo, hi in adc_ranges.values())
              and max(adc_errors.values()) <= 2.0, adc_errors, 2.0),
        check("sampled_pll_acquires_phase", initial_pll_error > 0.1 and final_pll_error < 0.02
              and 59.8 < pll_range[0] <= pll_range[1] < 60.2,
              [initial_pll_error, final_pll_error, pll_range], [0.1, 0.02, [59.8, 60.2]]),
        check("switching_full_bridge", gates_drive_bridge and bridge_levels == [-380.0, 0.0, 380.0]
              and all(abs(rate - 20000.0) < 20.0 for rate in pwm_rates),
              [bridge_levels, pwm_rates], [[-380.0, 0.0, 380.0], 20000.0]),
        check("pwm_shadow_load_at_next_zero", next_zero_error < 0.001 and applied_early_error > 0.005,
              [next_zero_error, applied_early_error], [0.001, 0.005]),
        check("lcl_dynamics_and_capacitor_branch", max(lcl_errors) < 0.05 and kcl_error < 1e-9
              and damping_error < 1e-9 and 280.0 < cap_vpp < 400.0 and 0.20 < cap_pk < 1.0,
              [lcl_errors, kcl_error, damping_error, cap_vpp, cap_pk], [0.05, 1e-9, 1e-9, [280, 400], [0.20, 1.0]]),
        check("lcl_energy_closure", inverter_energy > grid_energy > 0 and energy_error < 0.005,
              [energy_residual, energy_error], 0.005),
        check("grid_power_tracking", abs(p_pre / target_pre - 1.0) < 0.05 and abs(p_post / target_post - 1.0) < 0.05,
              [p_pre, p_post], [target_pre, target_post]),
        check("grid_power_factor_and_peak_current", pf > 0.98 and grid_peak < 5.5,
              [float(pf), grid_peak], [0.98, 5.5]),
        check("pr_feedback_required_for_export", p_post > 5.0 * max(bypass_p, 0.0) and bypass_p < 0.1 * target_post
              and np.max(abs(w["pr_correction_v"])) > 2 and np.all(wb["pr_correction_v"] == 0.0)
              and np.array_equal(adc_t, ab) and np.array_equal(w["adc_grid_v"], wb["adc_grid_v"])
              and np.array_equal(w["pll_unit_sine"], wb["pll_unit_sine"])
              and np.array_equal(w["command_w"], wb["command_w"]),
              [p_post, bypass_p], [target_post, 0.1 * target_post]),
    ]
    if step:
        checks.append(check("current_and_power_change_after_step", p_post - p_pre > 170.0
                            and max(abs(w["current_ref_a"][adc_tail])) > 4.4,
                            [p_post - p_pre, float(max(abs(w["current_ref_a"][adc_tail])))], [170.0, 4.4]))
    return metrics, checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("normal_power", "power_step"))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    wfs = out / "waveforms.wfs"
    result = {"status": "FAIL", "wfs_path": str(wfs), "metrics": {}, "checks": []}
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise ValueError("out-dir must be unique or empty")
        target = "lcl_inverter_model"
        prebuilt_dir = os.environ.get("SIM_YS_PREBUILT_BIN_DIR")
        prebuilt = (Path(prebuilt_dir) / (target + (".exe" if os.name == "nt" else ""))) if prebuilt_dir else None
        if prebuilt and prebuilt.is_file():
            executable = prebuilt.resolve()
        else:
            cache_root = os.environ.get("SIM_YS_DEMO_BUILD_CACHE")
            build = Path(cache_root).resolve() / "tidm_hv_1ph_dcac_lcl" if cache_root else out / "build"
            if not (build / "CMakeCache.txt").is_file():
                invoke(["cmake", "-S", HERE, "-B", build, "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_TESTING=OFF"],
                       out / "build.log", 80)
            invoke(["cmake", "--build", build, "--config", "Release", "--target", target, "--parallel", "4"],
                   out / "build.log", 100)
            executable = build / "bin" / (target + (".exe" if os.name == "nt" else ""))
        step = args.scenario == "power_step"
        command = [executable, "--power-step"] if step else [executable]
        native = json.loads(invoke([*command, "--wfs-out", wfs], out / "solver.log", 30))
        with TemporaryDirectory(dir=out, prefix="feedback-bypass-") as scratch:
            bypass = Path(scratch) / "bypass.wfs"
            invoke([*command, "--bypass-current", "--wfs-out", bypass], out / "solver.log", 30)
            metrics, checks = analyze(wfs, bypass, native, step)
        result.update(metrics=metrics, checks=checks)
        if all(item["passed"] for item in checks):
            result["status"] = "PASS"
    except (OSError, RuntimeError, ValueError, KeyError, BadZipFile, subprocess.TimeoutExpired) as error:
        result["error"] = str(error)
    print(json.dumps(result, allow_nan=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
