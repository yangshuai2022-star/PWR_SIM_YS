"""Evaluate the normal-charge and charge-power-step OBC scenarios."""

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
from tools.analyze_wfs import _load_wfs


def integral(t: np.ndarray, y: np.ndarray) -> float:
    return float(np.sum(np.diff(t) * (y[:-1] + y[1:]) * 0.5))


def check(name: str, passed: bool, value: object, limit: object) -> dict:
    return {"id": name, "passed": bool(passed), "value": value, "limit": limit}


def analyze(wfs: Path, native: dict, step: bool) -> tuple[dict, list[dict]]:
    manifest, axes, wave = _load_wfs(wfs)
    entries = {entry["id"]: entry["axis"] for entry in manifest["signals"]}
    if not all(np.isfinite(axis).all() and np.all(np.diff(axis) >= 0) for axis in axes.values()):
        raise ValueError("Nonfinite or nonmonotonic WFS time axes")
    if not all(np.isfinite(samples).all() for samples in wave.values()):
        raise ValueError("Nonfinite WFS waveform")
    t = axes[entries["vbus_v"]]
    pre = (0.10 <= t) & (t < 0.16)
    tail = (0.32 <= t) & (t <= 0.4)
    if float(t[-1]) < 0.3999 or pre.sum() < 1000 or tail.sum() < 1500:
        raise ValueError("Incomplete WFS capture")

    expected_prepower = 3300.0 if step else 4800.0
    expected_postpower = 6000.0 if step else 4800.0
    va, ia, vbus, ibat = (wave[key] for key in ("grid_v", "grid_a", "vbus_v", "ibat_a"))
    boosts, phase, duty = (wave[key] for key in ("boost_a", "clllc_phase_rad", "pfc_duty"))
    pac, ppfc, pdc, pbat = (wave[key] for key in ("pac_w", "pfc_dc_w", "clllc_dc_w", "pbat_w"))
    pre_p, post_p = float(pbat[pre].mean()), float(pbat[tail].mean())
    pre_ac, post_ac = float(pac[pre].mean()), float(pac[tail].mean())
    time_tail = t[tail]
    duration_tail = float(time_tail[-1] - time_tail[0])
    rms_v = np.sqrt(integral(time_tail, va[tail] ** 2) / duration_tail)
    rms_i = np.sqrt(integral(time_tail, ia[tail] ** 2) / duration_tail)
    pf = integral(time_tail, pac[tail]) / duration_tail / (rms_v * rms_i)
    bus_mean, bus_ripple = float(vbus[tail].mean()), float(np.ptp(vbus[tail]))
    bus_range = [float(vbus.min()), float(vbus.max())]

    ac_energy, pfc_energy, rear_energy, battery_energy = (integral(t, p) for p in (pac, ppfc, pdc, pbat))
    boost_delta = 0.5 * 180e-6 * float(boosts[-1] ** 2 - boosts[0] ** 2)
    link_delta = 0.5 * 2.2e-3 * float(vbus[-1] ** 2 - vbus[0] ** 2)
    clllc_delta = 0.5 * 0.7e-3 * float(ibat[-1] ** 2 - ibat[0] ** 2)
    boost_loss = integral(t, 0.055 * boosts ** 2)
    clllc_loss = integral(t, 0.48 * ibat ** 2)
    residuals = [
        ac_energy - pfc_energy - boost_loss - boost_delta,
        pfc_energy - rear_energy - link_delta,
        rear_energy - battery_energy - clllc_loss - clllc_delta,
    ]
    relative_error = max(map(abs, residuals)) / ac_energy if ac_energy > 0.0 else 1.0

    edges = {}
    for key in ("pfc_gate", "clllc_leg_a_h", "clllc_leg_b_h"):
        gate = wave[key]
        gate_time = axes[entries[key]]
        edges[key] = gate_time[1:][(gate[:-1] == 0) & (gate[1:] == 1)]
        if edges[key].size < 70:
            raise ValueError(f"Insufficient gate activity: {key}")
    observed_freq = {key: float((edge.size - 1) / (edge[-1] - edge[0])) for key, edge in edges.items()}
    bridge_a, bridge_b = edges["clllc_leg_a_h"], edges["clllc_leg_b_h"]
    bridge_period = 1.0 / observed_freq["clllc_leg_a_h"]
    edge_positions = np.searchsorted(bridge_b, bridge_a)
    left = edge_positions[(edge_positions > 0) & (edge_positions < bridge_b.size)]
    selected = bridge_a[(edge_positions > 0) & (edge_positions < bridge_b.size)]
    relative_edge_shift = np.minimum(bridge_b[left] - selected, selected - bridge_b[left - 1])
    gate_phase = 2.0 * np.pi * float(np.median(relative_edge_shift)) / bridge_period
    late_phase = float(np.mean(phase[(0.398 <= t) & (t < 0.399)]))
    code = np.concatenate([wave[name] for name in
                           ("adc_grid_v", "adc_boost_a", "adc_vbus", "adc_vbat", "adc_ibat")])
    mismatch = ppfc[tail] - pdc[tail]
    measurements = {
        **native,
        "pfc_pwm_hz": observed_freq["pfc_gate"],
        "clllc_pwm_hz": observed_freq["clllc_leg_a_h"],
        "observed_clllc_phase_rad": gate_phase,
        "grid_current_rms_a": float(rms_i),
        "effective_power_factor": float(pf),
        "initial_battery_power_mean_w": pre_p,
        "final_battery_power_mean_w": post_p,
        "initial_adc_control_grid_power_w": pre_ac,
        "final_adc_control_grid_power_w": post_ac,
        "final_dc_link_mean_v": bus_mean,
        "final_dc_link_ripple_vpp": bus_ripple,
        "dc_link_range_v": bus_range,
        "battery_current_tail_mean_a": float(ibat[tail].mean()),
        "battery_peak_current_a": float(ibat.max()),
        "port_energies_j": [ac_energy, pfc_energy, rear_energy, battery_energy],
        "link_energy_delta_j": link_delta,
        "energy_balance_residuals_j": residuals,
        "relative_port_balance_error": relative_error,
    }
    checks = [
        check("sample_rate_and_no_overruns", 47990 <= native["adc_isr_calls"] <= 48005
              and native["adc_isr_overruns"] == 0 and 7990 <= native["rear_updates"] <= 8005,
              [native["adc_isr_calls"], native["rear_updates"], native["adc_isr_overruns"]], [48000, 8000, 0]),
        check("adc_codes", code.min() >= 0 and code.max() <= 4095 and np.all(code == np.floor(code)),
              [int(code.min()), int(code.max())], [0, 4095]),
        check("grid_current_and_power_factor", pf >= 0.985 and rms_i <= 32.0,
              [float(pf), float(rms_i)], [0.985, 32.0]),
        check("battery_power_tracking", abs(pre_p / expected_prepower - 1.0) < 0.045
              and abs(post_p / expected_postpower - 1.0) < 0.045,
              [pre_p, post_p], [expected_prepower, expected_postpower]),
        check("battery_current_limit", float(ibat[tail].min()) > 0.0 and float(ibat.max()) < 20.5,
              float(ibat.max()), 20.5),
        check("shared_bus_regulation", 397.0 <= bus_mean <= 423.0 and 365.0 <= bus_range[0] < bus_range[1] <= 455.0
              and 8.0 <= bus_ripple <= 55.0, [bus_mean, bus_ripple, bus_range], [410.0, [8.0, 55.0], [365.0, 455.0]]),
        check("link_buffer_charges_and_discharges", float(mismatch.min()) < -0.3 * post_p
              and float(mismatch.max()) > 0.3 * post_p,
              [float(mismatch.min()), float(mismatch.max())], 0.3 * post_p),
        check("stage_energy_balance", ac_energy > battery_energy > 0.0 and relative_error < 0.005,
              [relative_error, residuals], 0.005),
        check("pfc_and_clllc_gate_frequencies", abs(observed_freq["pfc_gate"] - 120000.0) < 2400.0
              and all(abs(observed_freq[key] - 500000.0) < 5000.0
                      for key in ("clllc_leg_a_h", "clllc_leg_b_h")), observed_freq, [120000.0, 500000.0]),
        check("effective_rear_phase", 0.4 < gate_phase < np.pi and abs(gate_phase - late_phase) < 0.10,
              [gate_phase, late_phase], 0.10),
    ]
    if step:
        checks.append(check("both_stages_deliver_more_after_step", post_p - pre_p > 2200.0
                            and post_ac - pre_ac > 2100.0,
                            [post_p - pre_p, post_ac - pre_ac], [2200.0, 2100.0]))
    return measurements, checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("normal_charge", "charge_power_step"))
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
        prebuilt = (Path(prebuilt_dir) / ("obc_model.exe" if os.name == "nt" else "obc_model")) if prebuilt_dir else None
        if prebuilt and prebuilt.is_file():
            executable = prebuilt.resolve()
        else:
            cache_root = os.environ.get("SIM_YS_DEMO_BUILD_CACHE")
            build = Path(cache_root).resolve() / "tidm_02013_obc" if cache_root else out / "build"
            if not (build / "CMakeCache.txt").is_file():
                invoke(["cmake", "-S", HERE, "-B", build, "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_TESTING=OFF"],
                       out / "build.log", 80)
            invoke(["cmake", "--build", build, "--config", "Release", "--target", "obc_model",
                    "--parallel", "4"], out / "build.log", 100)
            executable = build / "bin" / ("obc_model.exe" if os.name == "nt" else "obc_model")
        step = args.scenario == "charge_power_step"
        command = [executable, "--wfs-out", wfs]
        if step:
            command.append("--power-step")
        native = json.loads(invoke(command, out / "solver.log", 40))
        metrics, checks = analyze(wfs, native, step)
        result.update(metrics=metrics, checks=checks)
        if all(item["passed"] for item in checks):
            result["status"] = "PASS"
    except (OSError, RuntimeError, ValueError, KeyError, BadZipFile, subprocess.TimeoutExpired) as error:
        result["error"] = str(error)
    print(json.dumps(result, allow_nan=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
