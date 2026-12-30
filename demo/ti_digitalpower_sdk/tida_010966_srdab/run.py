#!/usr/bin/env python3
"""Run independent TIDA-010966 dual-half-bridge resonant transfer scenarios."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE.parent / "shared"))

from native_build import build, invoke
from waveform_math import trapezoid


SCENARIOS = {"bus_to_battery", "battery_to_bus"}
PERIOD_S = 1e-5
PHASE_COMMAND = 0.08


def _netlist(scenario: str) -> dict:
    command = PHASE_COMMAND if scenario == "bus_to_battery" else -PHASE_COMMAND
    return {
        "schema": "sim_ys.mna_netlist.v1",
        "name": f"TIDA-010966 independent SRDAB {scenario}",
        "description": "Independent dual-half-bridge model from public design values.",
        "simulation": {"t_stop_s": 0.001, "sample_period_s": 1e-7, "record_solver_steps": True},
        "dsp_bindings": {
            "clock_hz": 120_000_000,
            "modulators": [{
                "kind": "ps", "mod_ch": 0, "count_mode": "up_down",
                "max_pwm_count": 600, "phase_mode": "bidir",
                "max_phase_shift": 0.5, "init_pcmd": command,
                "init_duty_a": 0.5, "init_duty_b": 0.5,
                "red_counts_a": 12, "fed_counts_a": 12,
                "red_counts_b": 12, "fed_counts_b": 12,
                "soca": {"src": "zero", "prescale": 1},
            }],
            "adc": [
                {
                    "soc_id": 0, "sig_id": 0, "mod_ch": 0, "trigger": "soca",
                    "adc_bits": 12, "input_is_phys": True, "phys_span": 10.0,
                    "acq_time_s": 1e-7, "conv_delay_s": 3e-7,
                },
                {
                    "soc_id": 1, "sig_id": 1, "mod_ch": 0, "trigger": "soca",
                    "adc_bits": 12, "input_is_phys": True, "phys_span": 40.0, "zero_pu": 0.5,
                    "acq_time_s": 1e-7, "conv_delay_s": 3.2e-7,
                },
            ],
        },
        "control": {
            "closed_loop": True,
            "ref_bus_i_a": 2.5 if scenario == "bus_to_battery" else -2.5,
            "init_pcmd": command,
            "kp": 0.008,
            "ki": 45.0,
            "min_pcmd": -0.30,
            "max_pcmd": 0.30,
        },
        "elements": [
            {"type": "vdc", "name": "Vbus", "p": "vbus", "n": "0", "v": 24.0,
             "r_ser": 0.015},
            {"type": "vdc", "name": "Vbattery", "p": "vout", "n": "0", "v": 48.0,
             "r_ser": 0.025},
            {"type": "capacitor", "name": "C1", "p": "vbus", "n": "pri_mid",
             "c": 1e-6, "r_esr": 0.01, "v_init": 12.0},
            {"type": "capacitor", "name": "C2", "p": "pri_mid", "n": "0",
             "c": 1e-6, "r_esr": 0.01, "v_init": 12.0},
            {"type": "mosfet", "name": "Q1", "d": "vbus", "s": "va",
             "g_on": 100.0, "mod_ch": 0, "pin": "A_H"},
            {"type": "mosfet", "name": "Q2", "d": "va", "s": "0",
             "g_on": 100.0, "mod_ch": 0, "pin": "A_L"},
            {"type": "inductor", "name": "Lr", "p": "va", "n": "pri_dot",
             "l": 2.1e-6, "r_ser": 0.02},
            {"type": "transformer", "name": "T1", "p_pos": "pri_dot",
             "p_neg": "pri_mid", "s_pos": "vb", "s_neg": "sec_mid",
             "ratio": 2.0, "l_mag": 1e-3, "r_mag": 0.02},
            {"type": "mosfet", "name": "Q3", "d": "vout", "s": "vb",
             "g_on": 100.0, "mod_ch": 0, "pin": "B_H"},
            {"type": "mosfet", "name": "Q4", "d": "vb", "s": "0",
             "g_on": 100.0, "mod_ch": 0, "pin": "B_L"},
            {"type": "capacitor", "name": "C3", "p": "vout", "n": "sec_mid",
             "c": 1e-6, "r_esr": 0.01, "v_init": 24.0},
            {"type": "capacitor", "name": "C4", "p": "sec_mid", "n": "0",
             "c": 1e-6, "r_esr": 0.01, "v_init": 24.0},
        ],
        "signals": [
            {
                "sig_id": 0, "kind": "elem_i", "elem": "Lr", "gain": 0.2,
                "offset": 5.0, "clamp": True, "min": 0.0, "max": 10.0,
            },
            {
                "sig_id": 1, "kind": "elem_i", "elem": "Vbus", "gain": 1.0, "offset": 0.0,
            },
        ],
        "probes": [
            {"id": "bus_current_a", "label": "24 V port source current", "kind": "elem_i",
             "elem": "Vbus"},
            {"id": "battery_current_a", "label": "48 V port source current", "kind": "elem_i",
             "elem": "Vbattery"},
            {"id": "resonant_current_a", "label": "Series resonant current", "kind": "elem_i",
             "elem": "Lr"},
            {"id": "pri_mid_v", "label": "Primary split-cap midpoint", "kind": "node_v",
             "p": "pri_mid", "n": "0"},
            {"id": "sec_mid_v", "label": "Secondary split-cap midpoint", "kind": "node_v",
             "p": "sec_mid", "n": "0"},
            {"id": "va_v", "label": "Primary bridge midpoint", "kind": "node_v",
             "p": "va", "n": "pri_mid"},
            {"id": "vb_v", "label": "Secondary bridge midpoint", "kind": "node_v",
             "p": "vb", "n": "sec_mid"},
            {"id": "primary_h", "label": "Primary high gate", "kind": "gate",
             "mod_ch": 0, "pin": "A_H"},
            {"id": "primary_l", "label": "Primary low gate", "kind": "gate",
             "mod_ch": 0, "pin": "A_L"},
            {"id": "secondary_h", "label": "Secondary high gate", "kind": "gate",
             "mod_ch": 0, "pin": "B_H"},
            {"id": "secondary_l", "label": "Secondary low gate", "kind": "gate",
             "mod_ch": 0, "pin": "B_L"},
            {"id": "adc_resonant_current_a", "label": "Sampled resonant current",
             "kind": "adc_phys", "unit": "V", "soc_id": 0},
        ],
    }


def _native_metrics(stdout: str) -> dict[str, float]:
    values = {}
    for token in stdout.split():
        key, separator, value = token.partition("=")
        if separator:
            values[key] = float(value)
    return values


def _time_mean(values, times) -> float:
    return float(trapezoid(values, times) / (times[-1] - times[0]))


def _wave_metrics(wfs: Path, scenario: str) -> dict[str, float | str]:
    import numpy as np
    from tools.analyze_wfs import _load_wfs

    manifest, axes, signals = _load_wfs(wfs)
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    steady_start = 0.0005
    edges = {}
    for gate in ("primary_h", "secondary_h"):
        values = signals[gate]
        times = axes[entries[gate]["axis"]]
        rising = times[1:][(values[:-1] == 0) & (values[1:] == 1)]
        edges[gate] = rising[rising >= steady_start]
    if min(map(len, edges.values())) < 20:
        raise ValueError("insufficient steady dual-bridge gate edges")
    signed_offsets = []
    for edge in edges["primary_h"][:-1]:
        delta = edges["secondary_h"] - edge
        signed_offsets.append(float(delta[np.argmin(np.abs(delta))]))

    def steady(name: str):
        times = axes[entries[name]["axis"]]
        mask = times >= steady_start
        return signals[name][mask], times[mask]

    bus_i, port_times = steady("bus_current_a")
    battery_i, battery_times = steady("battery_current_a")
    res_i, res_times = steady("resonant_current_a")
    pri_mid, energy_times = steady("pri_mid_v")
    sec_mid, sec_times = steady("sec_mid_v")
    if (not np.array_equal(port_times, battery_times)
            or not np.array_equal(energy_times, sec_times)
            or not np.array_equal(energy_times, res_times)):
        raise ValueError("port/energy axes differ")
    bus_power = -24.0 * _time_mean(bus_i, port_times)
    battery_power = -48.0 * _time_mean(battery_i, battery_times)
    stored = (0.5e-6 * ((24.0 - pri_mid) ** 2 + pri_mid ** 2 +
                        (48.0 - sec_mid) ** 2 + sec_mid ** 2)
              + 0.5 * 2.1e-6 * res_i ** 2)
    storage_power = float((stored[-1] - stored[0]) / (energy_times[-1] - energy_times[0]))
    direction = ("bus_to_battery" if bus_power > 0.0 and battery_power < 0.0 else
                 "battery_to_bus" if battery_power > 0.0 and bus_power < 0.0 else
                 "indeterminate")
    input_power = bus_power if scenario == "bus_to_battery" else battery_power
    delivered_power = -battery_power if scenario == "bus_to_battery" else -bus_power
    return {
        "switching_frequency_hz": float(np.mean(1.0 / np.diff(edges["primary_h"]))),
        "phase_offset_rad": float(np.mean(signed_offsets) / PERIOD_S * 2.0 * math.pi),
        "bus_source_power_w": bus_power,
        "battery_source_power_w": battery_power,
        "input_power_w": input_power,
        "delivered_power_w": delivered_power,
        "split_capacitor_power_w": storage_power,
        "loss_balance_w": input_power - delivered_power - storage_power,
        "power_direction": direction,
    }


def _check(name: str, passed: bool, measured, expected: str) -> dict:
    return {"id": name, "passed": bool(passed), "measured": measured,
            "expected": expected}


def run(scenario: str, output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("out-dir must be unique or empty")
    output.mkdir(parents=True, exist_ok=True)
    netlist_path = output / "netlist.json"
    netlist_path.write_text(json.dumps(_netlist(scenario), indent=2) + "\n", encoding="utf-8")
    executable = build("ti_srdab_model", output)
    wfs = (output / "result.wfs").resolve()
    stdout = invoke([executable, "--netlist", netlist_path, "--wfs-out", wfs,
                     "--t-stop", "0.001"], output / "run.log", 220)
    metrics = _native_metrics(stdout) | _wave_metrics(wfs, scenario)
    expected_phase = metrics["phase_cmd_mean"] * math.pi
    checks = [
        _check("finite_wfs", wfs.is_file(), str(wfs), "fresh WFS exists"),
        _check("published_frequency_range", 80_000 <= metrics["switching_frequency_hz"] <= 300_000,
               metrics["switching_frequency_hz"], "80..300 kHz"),
        _check("phase_edge_consistency", abs(metrics["phase_offset_rad"] - expected_phase) <= 0.03,
               metrics["phase_offset_rad"], f"{expected_phase:.4f} rad +/- 0.03"),
        _check("sampled_current", metrics["adc_samples"] >= 90,
               metrics["adc_samples"], ">= 90 PWM-triggered ADC/ISRs"),
        _check("power_direction", metrics["power_direction"] == scenario,
               metrics["power_direction"], scenario),
        _check("input_power", metrics["input_power_w"] > 20.0,
               metrics["input_power_w"], "> 20 W from selected sending port"),
        _check("delivered_power", metrics["delivered_power_w"] > 10.0,
               metrics["delivered_power_w"], "> 10 W absorbed by receiving port"),
        _check("stored_energy_rate", abs(metrics["split_capacitor_power_w"]) <=
               0.1 * metrics["delivered_power_w"], metrics["split_capacitor_power_w"],
               "magnitude <= 10% of delivered port power"),
        _check("power_balance", 0.0 <= metrics["loss_balance_w"] <=
               0.35 * metrics["input_power_w"], metrics["loss_balance_w"],
               "nonnegative modeled loss <= 35% of input"),
        _check("isr_overruns", metrics["isr_overruns"] == 0,
               metrics["isr_overruns"], "0"),
    ]
    status = "PASS" if all(check["passed"] for check in checks) else "FAIL"
    return {"status": status, "wfs_path": str(wfs), "metrics": metrics,
            "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run(args.scenario, args.out_dir.resolve())
    except Exception as exc:
        result = {"status": "FAIL", "wfs_path": "", "metrics": {},
                  "checks": [{"id": "runner", "passed": False,
                              "measured": str(exc),
                              "expected": "successful independent simulation"}]}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
