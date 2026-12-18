#!/usr/bin/env python3
"""Run an independent switching model derived from public TIDA-010054 parameters."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from demo.ti_digitalpower_sdk.shared.native_build import build, invoke
SCENARIOS = {"nominal_forward_sps", "reverse_phase_sps", "sampled_voltage_loop", "low_voltage_eps"}
F_SW_HZ = 100_000.0
PHASE_NOMINAL_RAD = 0.4
PERIOD_S = 1.0 / F_SW_HZ
EPS_VOUT_V = 300.0
EPS_PHASE_RAD = 0.55
# Match the EPS power in the switching model with the same dead time and rails.
SPS_COMPARISON_PHASE_RAD = 0.055
# Reflect the secondary voltage to the primary and match bridge fundamentals.
EPS_NOTCH_RAD = 2.0 * math.acos((24.0 / 15.0) * EPS_VOUT_V / 800.0)


def _phase_modulator(channel, phase_rad):
    return {
        "kind": "ps", "mod_ch": channel, "count_mode": "up_down", "max_pwm_count": 600,
        "phase_mode": "bidir", "max_phase_shift": 0.5, "init_pcmd": phase_rad / math.pi,
        "init_duty_a": 0.5, "init_duty_b": 0.5,
        "red_counts_a": 24, "fed_counts_a": 24, "red_counts_b": 24, "fed_counts_b": 24,
    }


def _netlist(scenario: str) -> dict:
    voltage_loop = scenario in ("sampled_voltage_loop", "nominal_forward_sps")
    reverse = scenario == "reverse_phase_sps"
    eps = scenario == "low_voltage_eps"
    current_loop = reverse or eps
    closed_loop = voltage_loop or current_loop
    low_voltage = eps or scenario == "low_voltage_sps_comparison"
    phase = {"reverse_phase_sps": -PHASE_NOMINAL_RAD, "low_voltage_eps": EPS_PHASE_RAD,
             "low_voltage_sps_comparison": SPS_COMPARISON_PHASE_RAD}.get(scenario, PHASE_NOMINAL_RAD)
    elements = [
        {"type": "vdc", "name": "Vin", "p": "vin", "n": "0", "v": 800.0, "r_ser": 0.02},
        {"type": "mosfet", "name": "QP1", "d": "vin", "s": "pri_a", "g_on": 1 / 0.075,
         "mod_ch": 0, "pin": "A_H"},
        {"type": "mosfet", "name": "QP2", "d": "pri_a", "s": "0", "g_on": 1 / 0.075,
         "mod_ch": 0, "pin": "A_L"},
        {"type": "mosfet", "name": "QP3", "d": "vin", "s": "pri_b", "g_on": 1 / 0.075,
         "mod_ch": 0, "pin": "A_L"},
        {"type": "mosfet", "name": "QP4", "d": "pri_b", "s": "0", "g_on": 1 / 0.075,
         "mod_ch": 0, "pin": "A_H"},
        {"type": "resistor", "name": "Rpri", "p": "pri_a", "n": "pri_r", "r": 0.043},
        {"type": "inductor", "name": "Llk", "p": "pri_r", "n": "pri_dot", "l": 35e-6,
         "r_ser": 1e-4},
        {"type": "coupled_inductor", "name": "T1", "p_pos": "pri_dot", "p_neg": "pri_b",
         "s_pos": "sec_dot", "s_neg": "sec_b", "ratio": 0.625, "l_mag": 720e-6,
         "r_mag": 1e-4},
        {"type": "resistor", "name": "Rsec", "p": "sec_dot", "n": "sec_a", "r": 0.016},
        {"type": "mosfet", "name": "QS1", "d": "vout", "s": "sec_a", "g_on": 1 / 0.030,
         "mod_ch": 0, "pin": "B_H"},
        {"type": "mosfet", "name": "QS2", "d": "sec_a", "s": "0", "g_on": 1 / 0.030,
         "mod_ch": 0, "pin": "B_L"},
        {"type": "mosfet", "name": "QS3", "d": "vout", "s": "sec_b", "g_on": 1 / 0.030,
         "mod_ch": 0, "pin": "B_L"},
        {"type": "mosfet", "name": "QS4", "d": "sec_b", "s": "0", "g_on": 1 / 0.030,
         "mod_ch": 0, "pin": "B_H"},
    ]
    if reverse or low_voltage:
        voltage = EPS_VOUT_V if low_voltage else 500.0
        elements += [
            {"type": "vdc", "name": "Vsec", "p": "vout", "n": "0", "v": voltage, "r_ser": 0.02},
            {"type": "capacitor", "name": "Cout", "p": "vout", "n": "0", "c": 100e-6,
             "r_esr": 0.01, "v_init": voltage},
        ]
    else:
        elements += [
            {"type": "capacitor", "name": "Cout", "p": "vout", "n": "0", "c": 470e-6,
             "r_esr": 0.01, "v_init": 470.0 if scenario == "sampled_voltage_loop" else 495.0},
            {"type": "resistor", "name": "Rload", "p": "vout", "n": "0", "r": 25.0},
        ]

    modulators = [{**_phase_modulator(0, phase), "soca": {"src": "zero", "prescale": 1}}]
    leg_probes = []
    if eps:
        for leg, phase_rad in enumerate((EPS_NOTCH_RAD / 2.0, math.pi - EPS_NOTCH_RAD / 2.0), start=1):
            modulators.append(_phase_modulator(leg, phase_rad))
            for switch, role in enumerate(("H", "L"), start=(2 * leg - 1)):
                pin = f"B_{role}"
                fet = next(element for element in elements if element["name"] == f"QP{switch}")
                fet.update(mod_ch=leg, pin=pin)
                leg_probes.append({"id": f"pri_leg_{leg}_{role.lower()}", "label": f"Primary leg {leg} {role}",
                                   "kind": "gate", "mod_ch": leg, "pin": pin})

    adcs = [{
        "soc_id": 0, "sig_id": 0, "mod_ch": 0, "trigger": "soca",
        "adc_bits": 12, "input_is_phys": True, "phys_span": 1000.0,
        "acq_time_s": 1e-7, "conv_delay_s": 3e-7,
    }]
    signals = [{"sig_id": 0, "kind": "node_v", "p": "vout", "n": "0"}]
    if current_loop:
        signals.append({"sig_id": 1, "kind": "elem_i", "elem": "Vsec", "gain": 1.0, "offset": 0.0})
        adcs.append({
            "soc_id": 1, "sig_id": 1, "mod_ch": 0, "trigger": "soca",
            "adc_bits": 12, "input_is_phys": True, "phys_span": 100.0, "zero_pu": 0.5,
            "acq_time_s": 1e-7, "conv_delay_s": 3.2e-7,
        })
    ctrl_doc = {
        "closed_loop": closed_loop,
        "mode": "current" if current_loop else "voltage",
        "mod_ch": 0,
        "soc_id": 1 if current_loop else 0,
        "phase_rad": phase,
        "ref_v": (-18.0 if reverse else 13.5) if current_loop else 500.0,
        "kp_rad_per_v": 0.0012 if current_loop else 0.0015,
        "ki_rad_per_v_s": 8.0 if current_loop else 1.5,
        "min_phase_rad": -0.44,
        "max_phase_rad": 0.8 if eps else 0.44,
    }
    t_stop_s = 0.012 if scenario == "sampled_voltage_loop" else (0.003 if scenario == "nominal_forward_sps" else 0.0015)

    return {
        "schema": "sim_ys.mna_netlist.v1",
        "name": f"TIDA-010054 independent {scenario}",
        "description": "Independent model; no TI firmware or model source is included.",
        "simulation": {"t_stop_s": t_stop_s, "sample_period_s": 1e-7},
        "dsp_bindings": {
            "clock_hz": 120_000_000,
            "modulators": modulators,
            "adc": adcs,
        },
        "control": ctrl_doc,
        "elements": elements,
        "signals": signals,
        "probes": [
            {"id": "vout_v", "label": "Secondary DC voltage", "kind": "node_v", "p": "vout", "n": "0"},
            {"id": "vpri_v", "label": "Primary bridge voltage", "kind": "node_v", "p": "pri_a", "n": "pri_b"},
            {"id": "vsec_v", "label": "Secondary bridge voltage", "kind": "node_v", "p": "sec_a", "n": "sec_b"},
            {"id": "ilk_a", "label": "Leakage inductor current", "kind": "elem_i", "elem": "Llk"},
            {"id": "ps_a_h", "label": "Phase zero reference" if eps else "Primary diagonal 1",
             "kind": "gate", "mod_ch": 0, "pin": "A_H"},
            {"id": "ps_a_l", "label": "Reference complement" if eps else "Primary diagonal 2",
             "kind": "gate", "mod_ch": 0, "pin": "A_L"},
            {"id": "ps_b_h", "label": "Secondary diagonal 1", "kind": "gate", "mod_ch": 0, "pin": "B_H"},
            {"id": "ps_b_l", "label": "Secondary diagonal 2", "kind": "gate", "mod_ch": 0, "pin": "B_L"},
            {"id": "adc_vout_v", "label": "Sampled secondary voltage", "kind": "adc_phys", "unit": "V", "soc_id": 0},
            *leg_probes,
        ],
    }


def _native_metrics(stdout: str) -> dict[str, float]:
    values = {}
    for token in stdout.split():
        key, separator, value = token.partition("=")
        if separator:
            values[key] = float(value)
    return values


def _wave_metrics(wfs: Path, steady_start: float) -> dict[str, float]:
    import numpy as np
    from tools.analyze_wfs import _load_wfs

    manifest, axes, signals = _load_wfs(wfs)
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    edges = {}
    primary_legs = ("pri_leg_1_h", "pri_leg_2_h") if "pri_leg_1_h" in signals else ()
    for gate in ("ps_a_h", "ps_b_h", *primary_legs):
        values = signals[gate]
        times = axes[entries[gate]["axis"]]
        rising = times[1:][(values[:-1] == 0) & (values[1:] == 1)]
        edges[gate] = rising[rising >= steady_start]
    if min(map(len, edges.values())) < 2:
        raise ValueError("insufficient gate edges")
    signed_offset = (float(edges["ps_b_h"][0] - edges["ps_a_h"][0]) + 0.5 * PERIOD_S) % PERIOD_S - 0.5 * PERIOD_S
    primary_period = float(edges["ps_a_h"][1] - edges["ps_a_h"][0])
    adc = signals["adc_vout_v"]
    metrics = {
        "switching_frequency_hz": 1.0 / primary_period,
        "phase_offset_s": signed_offset,
        "phase_offset_rad": signed_offset / PERIOD_S * 2.0 * math.pi,
        "adc_final_v": float(adc[-1]),
    }
    if primary_legs:
        spacing = float((edges[primary_legs[1]][0] - edges[primary_legs[0]][0]) % PERIOD_S)
        metrics["primary_leg_spacing_rad"] = spacing / PERIOD_S * 2.0 * math.pi
        primary_time = axes[entries["vpri_v"]["axis"]]
        window = primary_time >= steady_start
        # Left-held samples represent the zero-voltage interval between PWM transitions.
        widths = np.diff(primary_time[window])
        zero = np.abs(signals["vpri_v"][window][:-1]) < 25.0
        metrics["primary_zero_state_fraction"] = float(np.sum(widths[zero]) / np.sum(widths))
    return metrics


def _check(name: str, passed: bool, measured, expected: str) -> dict:
    return {"id": name, "passed": bool(passed), "measured": measured, "expected": expected}


def _solve(scenario: str, output: Path, executable: Path, *, comparison: bool = False):
    netlist = _netlist(scenario)
    netlist_path = output / ("sps_comparison.json" if comparison else "netlist.json")
    netlist_path.write_text(json.dumps(netlist, indent=2) + "\n", encoding="utf-8")
    wfs = (output / ("sps_comparison.wfs" if comparison else "result.wfs")).resolve()
    stop_s = netlist["simulation"]["t_stop_s"]
    steady_start = 0.009 if scenario == "sampled_voltage_loop" else (0.002 if scenario == "nominal_forward_sps" else 0.0008)
    native = invoke([
        executable, "--netlist", netlist_path, "--wfs-out", wfs,
        "--t-stop", str(stop_s), "--steady-start", str(steady_start),
    ], output / "simulation.log", 120)
    return wfs, _native_metrics(native) | _wave_metrics(wfs, steady_start)


def run(scenario: str, output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("out-dir must be unique or empty")
    output.mkdir(parents=True, exist_ok=True)
    executable = build("ti_dab_model", output)
    wfs, metrics = _solve(scenario, output, executable)
    expected_phase = metrics["phase_mean_rad"]
    checks = [
        _check("finite_wfs", wfs.is_file(), str(wfs), "fresh WFS exists"),
        _check("switching_frequency", abs(metrics["switching_frequency_hz"] - F_SW_HZ) <= 150,
               metrics["switching_frequency_hz"], "100 kHz +/- 150 Hz"),
        _check("phase_offset", abs(metrics["phase_offset_rad"] - expected_phase) <= 0.015,
               metrics["phase_offset_rad"], f"{expected_phase} rad +/- 0.015 rad"),
        _check("shoot_through", metrics["shoot_through"] == 0, metrics["shoot_through"], "0 samples"),
        _check("isr_overruns", metrics["isr_overruns"] == 0, metrics["isr_overruns"], "0"),
    ]
    if scenario == "low_voltage_eps":
        _comparison_wfs, baseline = _solve("low_voltage_sps_comparison", output, executable, comparison=True)
        mismatch = abs(metrics["power_mean_w"] - baseline["power_mean_w"]) / abs(baseline["power_mean_w"])
        reduction = 1.0 - metrics["ilk_rms_a"] / baseline["ilk_rms_a"]
        metrics.update(sps_power_mean_w=baseline["power_mean_w"], sps_ilk_rms_a=baseline["ilk_rms_a"],
                       eps_sps_power_mismatch_pu=mismatch, eps_rms_reduction_pu=reduction)
        checks += [
            _check("low_voltage_eps_power", 3000 <= metrics["power_mean_w"] <= 5000 and
                   295 <= metrics["vout_mean_v"] <= 305 and 295 <= metrics["adc_final_v"] <= 305,
                   [metrics["power_mean_w"], metrics["vout_mean_v"], metrics["adc_final_v"]],
                   "3..5 kW and a modeled 300 V DC port with ADC readback"),
            _check("primary_inner_phase", abs(metrics["primary_leg_spacing_rad"] - (math.pi - EPS_NOTCH_RAD)) <= 0.04,
                   metrics["primary_leg_spacing_rad"], "pi - EPS notch angle, within 0.04 rad"),
            _check("nominal_zero_intervals", 0.51 <= metrics["primary_zero_state_fraction"] <= 0.67,
                   metrics["primary_zero_state_fraction"], "51..67% of the period near zero differential voltage"),
            _check("matched_power_comparison", mismatch <= 0.15 and baseline["power_mean_w"] >= 3000
                   and baseline["shoot_through"] == 0 and 295 <= baseline["vout_mean_v"] <= 305
                   and abs(baseline["phase_offset_rad"] - SPS_COMPARISON_PHASE_RAD) <= 0.015,
                   mismatch, "within 15% of fresh SPS baseline above 3 kW at the same DC ports"),
            _check("lower_leakage_rms", reduction >= 0.10, reduction, "at least 10% below SPS at this operating point"),
        ]
    elif scenario == "reverse_phase_sps":
        checks += [
            _check("adc_triggered", metrics["adc_samples"] >= 100,
                   metrics["adc_samples"], ">= 100 closed-loop current PI ISRs"),
            _check("reverse_power", metrics["power_mean_w"] < -5000,
                   metrics["power_mean_w"], "primary bridge power < -5 kW"),
        ]
    elif scenario == "nominal_forward_sps":
        checks += [
            _check("adc_triggered", metrics["adc_samples"] >= 200,
                   metrics["adc_samples"], ">= 200 closed-loop voltage PI ISRs"),
            _check("forward_power", 7000 <= metrics["power_mean_w"] <= 13000,
                   metrics["power_mean_w"], "7..13 kW switching-model band"),
            _check("secondary_voltage", 485 <= metrics["vout_mean_v"] <= 515,
                   metrics["vout_mean_v"], "485..515 V regulated"),
        ]
    else:
        checks += [
            _check("adc_triggered", metrics["adc_samples"] >= 500,
                   metrics["adc_samples"], ">= 500 EPWM-triggered conversions/ISRs"),
            _check("regulated_voltage", 490 <= metrics["vout_mean_v"] <= 510,
                   metrics["vout_mean_v"], "490..510 V steady window"),
            _check("phase_active", metrics["command_max_rad"] - metrics["command_min_rad"] >= 0.005,
                   metrics["command_max_rad"] - metrics["command_min_rad"], ">= 0.005 rad command span"),
            _check("phase_bounded", metrics["phase_min_rad"] >= -0.440001 and metrics["phase_max_rad"] <= 0.440001,
                   [metrics["phase_min_rad"], metrics["phase_max_rad"]], "within [-0.44, 0.44] rad"),
        ]
    status = "PASS" if all(check["passed"] for check in checks) else "FAIL"
    return {"status": status, "wfs_path": str(wfs), "metrics": metrics, "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run(args.scenario, args.out_dir.resolve())
    except Exception as exc:
        result = {"status": "FAIL", "wfs_path": "", "metrics": {},
                  "checks": [{"id": "runner", "passed": False, "measured": str(exc),
                              "expected": "successful independent simulation"}]}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
