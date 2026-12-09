"""Build, execute and check the two independent synchronous Buck models."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import numpy as np


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from tools.analyze_wfs import _load_wfs, analyze_wfs
from demo.ti_digitalpower_sdk.shared.native_build import build, invoke


def check(name: str, passed: bool, value: object, limit: object) -> dict:
    return {"id": name, "passed": bool(passed), "value": value, "limit": limit}


def analyze(wfs: Path, native: str, *, pcmc: bool, model: dict) -> tuple[dict, list[dict]]:
    plant = model if pcmc else model["plant"]
    expected_t = model["t_stop_s"] if pcmc else model["simulation"]["t_stop_s"]
    switch_hz = model["f_sw_hz"] if pcmc else model["dsp_peripherals"]["f_sw_hz"]
    dead_ns = model["deadband_s"] * 1e9 if pcmc else model["dsp_peripherals"]["deadband_red_ns"]
    current_span = model["adc_il_span_a"] if pcmc else model["dsp_peripherals"]["adc_il_span_a"]
    voltage_span = model["adc_vout_span_v"] if pcmc else model["dsp_peripherals"]["adc_vout_span_v"]
    step_t = plant["load_step_t_s"]
    vref = plant["vref_target_v"]
    before_i = vref / plant["r_load_init_ohm"]
    after_i = vref / plant["r_load_step_ohm"]
    command = "dac_ipeak_a" if pcmc else "duty_cmd"
    command_limits = ([model["current_command_min_a"], model["current_command_max_a"]]
                      if pcmc else [model["dsp_peripherals"]["duty_min"],
                                    model["dsp_peripherals"]["duty_max"]])
    manifest, axes, signals = _load_wfs(wfs)
    times = axes[next(signal["axis"] for signal in manifest["signals"] if signal["id"] == "vout_v")]
    diagnostic_ids = (("diag/step_h_s", "diag/newton_iters", "diag/rejected", "diag/lu_refreshed")
                      if pcmc else ("step_h_s", "newton_iters", "rejected_before", "lu_refreshed"))
    wave_ids = {"vout_v", "vref_v", "adc_vout_v", "il_a", "pwm_h", "pwm_l", "vsw_v",
                command, *diagnostic_ids}
    if pcmc:
        wave_ids.update(("dac_ramp_a", "cmp_cbc_out"))
    if not wave_ids.issubset(signals):
        raise RuntimeError(f"Missing WFS channels: {', '.join(sorted(wave_ids - signals.keys()))}")
    if not all(np.isfinite(signals[name]).all() for name in wave_ids):
        raise RuntimeError("Nonfinite waveform sample")
    if (not all(np.isfinite(axis).all() and np.all(np.diff(axis) >= 0) for axis in axes.values())
            or times.size < 100 or abs(float(times[-1]) - expected_t) > 2e-7):
        raise RuntimeError("Incomplete or nonmonotonic WFS time axes")

    steady = analyze_wfs(wfs, t_start=expected_t - 0.0015, t_stop=expected_t,
                         gate_pairs=[("pwm_h", "pwm_l")])
    before = analyze_wfs(wfs, t_start=step_t - 0.001, t_stop=step_t - 0.0001, channels_filter={"il_a"})
    transient = analyze_wfs(wfs, t_start=step_t, t_stop=step_t + 0.0015, channels_filter={"vout_v"})
    voltage = steady["channels"]["vout_v"]
    gate = steady["gate_pairs"][0]
    steps, newton, rejected, lu = (signals[name] for name in diagnostic_ids)
    diagnostics = {
        "diag_steps": int(steps.size),
        "step_h_min_s": float(steps.min()),
        "step_h_median_s": float(np.median(steps)),
        "step_h_max_s": float(steps.max()),
        "newton_iters_max": int(newton.max()),
        "rejected_total": int(rejected.sum()),
        "lu_refresh_count": int(np.count_nonzero(lu)),
    }
    counts = {name: int(value) for name, value in re.findall(
        r"\b(shoot_through|overruns|ost|cbc_trips)=(\d+)", native)}
    startup_v = float(signals["vout_v"][0])
    reference_v = float(signals["vref_v"][-1])
    ramp_s = model["softstart_s"] if pcmc else model["dsp_peripherals"]["softstart_time_s"]
    ramp_midpoint_v = float(signals["vref_v"][np.searchsorted(times, ramp_s * 0.5)])
    adc = signals["adc_vout_v"]
    adc_lsb = voltage_span / 4096
    adc_code_error = float(np.max(np.abs(adc / adc_lsb - np.round(adc / adc_lsb))))
    overlap = max(counts["shoot_through"], gate["shoot_through_samples"])
    il_before = before["channels"]["il_a"]["window_mean"]
    il_after = steady["channels"]["il_a"]["window_mean"]
    peak = max(abs(float(np.min(signals["il_a"]))), abs(float(np.max(signals["il_a"]))))
    deadtime = [gate["min_deadtime_red_ns"], gate["min_deadtime_fed_ns"]]
    frequency = gate["switching_freq_hz"]
    transient_min = transient["channels"]["vout_v"]["window_min"]
    command_range = [float(signals[command].min()), float(signals[command].max())]
    metrics = {
        "steady_vout_mean_v": voltage["window_mean"],
        "steady_vout_p2p_v": voltage["window_p2p"],
        "load_step_time_s": step_t,
        "load_step_min_vout_v": transient_min,
        "load_step_current_before_a": il_before,
        "load_step_current_after_a": il_after,
        "inductor_peak_a": peak,
        "switching_frequency_hz": frequency,
        "gate_high_duty": gate["duty_h_mean"],
        "deadtime_red_ns": deadtime[0],
        "deadtime_fed_ns": deadtime[1],
        "adc_lsb_v": adc_lsb,
        "adc_isr_overruns": counts["overruns"],
        "shoot_through_samples": overlap,
        "ost_latched": counts["ost"],
        "cbc_trips": counts.get("cbc_trips"),
        "control_command_range": command_range,
        "solver_health": diagnostics,
    }
    checks = [
        check("startup_and_reference", abs(startup_v) <= 0.02 and abs(reference_v - vref) <= 0.002
              and abs(ramp_midpoint_v - vref * 0.5) <= 0.02,
              [startup_v, ramp_midpoint_v, reference_v], [0.0, vref * 0.5, vref]),
        check("voltage_regulation", abs(voltage["window_mean"] - vref) <= 0.12,
              voltage["window_mean"], [vref - 0.12, vref + 0.12]),
        check("steady_voltage_ripple", voltage["window_p2p"] <= 0.12, voltage["window_p2p"], 0.12),
        check("load_step_response", abs(il_before - before_i) <= 0.16 and abs(il_after - after_i) <= 0.16
              and il_after - il_before >= 0.70, [il_before, il_after], [before_i, after_i]),
        check("load_step_minimum_vout", transient_min >= vref - 0.35, transient_min, vref - 0.35),
        check("timebase", frequency is not None and abs(frequency / switch_hz - 1) <= 0.02,
              frequency, switch_hz),
        check("deadband", all(value is not None and abs(value - dead_ns) <= 5 for value in deadtime),
              deadtime, dead_ns),
        check("adc_12bit", adc_code_error < 1e-8 and 0.0 <= adc.min() < adc.max() < voltage_span,
              adc_code_error, 1e-8),
        check("control_command_limits", command_limits[0] <= command_range[0] < command_range[1]
              <= command_limits[1], command_range, command_limits),
        check("switching_gate_duty", 0.16 <= gate["duty_h_mean"] <= 0.31,
              gate["duty_h_mean"], [0.16, 0.31]),
        check("limited_inductor_current", peak < current_span, peak, current_span),
        check("no_overlap_or_trip", overlap == counts["overruns"] == counts["ost"] == 0,
              [overlap, counts["overruns"], counts["ost"]], [0, 0, 0]),
        check("solver_accepted_steps", diagnostics["diag_steps"] > 0 and diagnostics["step_h_min_s"] > 0,
              diagnostics["diag_steps"], 1),
    ]
    if pcmc:
        compares = signals["cmp_cbc_out"]
        compare_events = (compares[:-1] == 0) & (compares[1:] == 1)
        compare_events &= times[1:] >= expected_t - 0.0015
        high_gate = signals["pwm_h"]
        cutoffs = compare_events & (high_gate[:-1] == 1) & (high_gate[1:] == 0)
        event_count = int(np.count_nonzero(compare_events))
        cutoff_count = int(np.count_nonzero(cutoffs))
        metrics["steady_comparator_rises"] = event_count
        metrics["steady_comparator_gate_cutoffs"] = cutoff_count
        checks.append(check("peak_current_actions", counts["cbc_trips"] > 100
                            and event_count > 100 and cutoff_count == event_count,
                            [counts["cbc_trips"], event_count, cutoff_count],
                            ["> 100 CBC events", "each steady comparator rise cuts the high gate"]))
    return metrics, checks


def run(demo_dir: Path, *, pcmc: bool) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("startup_load_step",))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    wfs = out / "waveforms.wfs"
    path = demo_dir / "model.json"
    payload = {"status": "FAIL", "wfs_path": str(wfs), "metrics": {}, "checks": []}
    try:
        if wfs.exists():
            raise RuntimeError(f"Expected a fresh output directory: {out}")
        model = json.loads(path.read_text(encoding="utf-8"))
        if pcmc:
            exe = build("buck_pcmc_demo", out)
            controller = []
        else:
            exe = build("ti_buck_vmc_model", out)
            coefficients = json.loads((demo_dir / "compensation.json").read_text(encoding="utf-8"))
            span = model["dsp_peripherals"]["adc_vout_span_v"]
            coefficients["b"] = [coef / span for coef in coefficients.pop("b_pu")]
            ctrl_config = out / "controller.json"
            ctrl_config.write_text(json.dumps(coefficients, indent=2) + "\n", encoding="utf-8")
            controller = ["--ctrl-json", str(ctrl_config)]
        command = [str(exe), "--config", str(path), "--wfs-out", str(wfs), *controller]
        native = invoke(command, out / "solver.log", 90)
        metrics, checks = analyze(wfs, native, pcmc=pcmc, model=model)
        payload["metrics"] = metrics
        payload["checks"] = checks
        sources = [path] if pcmc else [path, demo_dir / "compensation.json", ctrl_config]
        payload["configuration_sha256"] = {item.name: hashlib.sha256(item.read_bytes()).hexdigest()
                                           for item in sources}
        if all(result["passed"] for result in checks):
            payload["status"] = "PASS"
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        payload["error"] = str(error)
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    return 0 if payload["status"] == "PASS" else 1
