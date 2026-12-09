"""Run and verify the four-phase negatively coupled Buck model."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

import numpy as np


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from demo.ti_digitalpower_sdk.shared.native_build import build, invoke
from demo.ti_digitalpower_sdk.shared.waveform_math import trapezoid
from tools.analyze_wfs import _load_wfs, analyze_wfs


def run(scenario: str, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("out-dir must be unique or empty")
    wfs = output / "waveforms.wfs"
    executable = build("ti_coupled_buck_model", output)
    counters = json.loads(invoke([executable, scenario, wfs], output / "simulation.log", 120))
    manifest, axes, signals = _load_wfs(wfs)
    axis = next(entry["axis"] for entry in manifest["signals"] if entry["id"] == "vout_v")
    time = axes[axis]
    tail = time >= 0.007
    duration = float(time[-1] - time[tail][0])
    current = np.asarray([signals[f"i{k}"] for k in range(1, 5)])
    mean_i = trapezoid(current[:, tail], time[tail], axis=1) / duration
    max_ripple = float(np.max(np.ptp(current[:, tail], axis=1)))
    aggregate_ripple = float(np.ptp(np.sum(current[:, tail], axis=0)))
    vout = signals["vout_v"]
    tail_voltage = float(trapezoid(vout[tail], time[tail]) / duration)
    rise = []
    for phase in range(1, 5):
        gate = signals[f"pwm_h{phase}"]
        edges = time[1:][(gate[1:] != 0) & (gate[:-1] == 0)]
        rise.append(edges[edges >= 0.007])
    if any(len(edges) < 20 for edges in rise):
        raise ValueError("insufficient steady-window PWM edges for all four phases")
    expected_period = 5.0e-6
    relative_phase = [float((edges[0] - rise[0][0]) % expected_period / expected_period) for edges in rise]
    relative_phase[0] = 0.0
    phase_error = max(abs((measured - expected + 0.5) % 1.0 - 0.5) for measured, expected in
                      zip(relative_phase, (0.0, 0.5, 0.25, 0.75)))
    gate_pairs = [(f"pwm_h{k}", f"pwm_l{k}") for k in range(1, 5)]
    waveform = analyze_wfs(wfs, t_start=0.007, t_stop=0.008, gate_pairs=gate_pairs)
    deadtime = [[pair["min_deadtime_red_ns"], pair["min_deadtime_fed_ns"]] for pair in waveform["gate_pairs"]]
    frequency = [float(1.0 / np.median(np.diff(edges))) for edges in rise]
    ripple = float(np.ptp(vout[tail]))
    voltage_min = float(np.min(vout))
    voltage_max = float(np.max(vout))
    adc_codes = [signals["adc_vout"][tail], *[signals[f"adc_i{k}"][tail] for k in range(1, 5)]]
    metrics = {
        **counters, "vout_mean_v": tail_voltage, "vout_p2p_v": ripple, "vout_min_v": voltage_min,
        "vout_max_v": voltage_max, "phase_currents_mean_a": mean_i.tolist(),
        "phase_current_spread_a": float(np.ptp(mean_i)), "largest_phase_ripple_a": max_ripple,
        "aggregate_inductor_ripple_a": aggregate_ripple, "phase_frequencies_hz": frequency,
        "phase_offsets_deg": [360 * fraction for fraction in relative_phase],
        "phase_min_red_fed_deadtime_ns": deadtime,
    }
    checks = [
        ("finite_waveform", all(np.isfinite(values).all() for values in signals.values()) and abs(time[-1] - 0.008) <= 1e-8),
        ("regulated_output", 11.85 <= tail_voltage <= 12.15 and ripple <= 0.20),
        ("voltage_envelope", voltage_min >= 11.2 and voltage_max <= 12.7),
        ("current_sharing", float(np.ptp(mean_i)) <= 3.0 and float(np.min(mean_i)) > 15),
        ("interleaved_phases", phase_error <= 0.02 and all(199_000 <= value <= 201_000 for value in frequency)),
        ("combined_current_ripple", aggregate_ripple <= 0.8 * max_ripple),
        ("valid_adc", all(np.all((0 < values) & (values < 4095)) for values in adc_codes)
         and 1599 <= counters["adc_isr_updates"] <= 1601 and counters["adc_isr_overruns"] == 0),
        ("no_gate_overlap", counters["gate_overlap_samples"] == 0
         and all(pair["shoot_through_samples"] == 0 for pair in waveform["gate_pairs"])),
        ("recorded_deadtime", all(value is not None and 39.9 <= value <= 40.1 for leg in deadtime for value in leg)),
    ]
    if scenario == "load_step":
        before = (time >= 0.003) & (time < 0.004)
        difference = float(np.mean(signals["load_a"][tail]) - np.mean(signals["load_a"][before]))
        metrics["observed_load_step_a"] = difference
        checks.append(("load_step", 49 <= difference <= 62))
    passed = all(item[1] for item in checks)
    return {"status": "PASS" if passed else "FAIL", "wfs_path": str(wfs), "metrics": metrics,
            "checks": [{"id": name, "passed": bool(ok)} for name, ok in checks]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("nominal", "load_step"), required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run(args.scenario, args.out_dir.resolve())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        result = {"status": "FAIL", "wfs_path": None, "metrics": {}, "checks": [], "error": str(error)}
    print(json.dumps(result, allow_nan=False))
    return int(result["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
