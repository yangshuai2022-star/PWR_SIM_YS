#!/usr/bin/env python3
"""Run independent forward and reverse TIDM-02002 CLLLC switching models."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE.parent / "shared"))

from native_build import build, invoke
from waveform_math import trapezoid


SCENARIOS = {"forward_400_to_300", "reverse_300_to_400"}
F_NOMINAL_HZ = 500_000.0


def _active_bridge(source_node: str, ac_a: str, ac_b: str, g_on: float) -> list[dict]:
    return [
        {"type": "mosfet", "name": "Qdrive1", "d": source_node, "s": ac_a,
         "g_on": g_on, "mod_ch": 0, "pin": "A_H"},
        {"type": "mosfet", "name": "Qdrive2", "d": ac_a, "s": "0",
         "g_on": g_on, "mod_ch": 0, "pin": "A_L"},
        {"type": "mosfet", "name": "Qdrive3", "d": source_node, "s": ac_b,
         "g_on": g_on, "mod_ch": 0, "pin": "A_L"},
        {"type": "mosfet", "name": "Qdrive4", "d": ac_b, "s": "0",
         "g_on": g_on, "mod_ch": 0, "pin": "A_H"},
    ]


def _netlist(scenario: str) -> dict:
    forward = scenario == "forward_400_to_300"
    source_v = 400.0 if forward else 300.0
    ref_v = 300.0 if forward else 400.0
    load_r = 20.0 if forward else 160.0
    elements = [
        {"type": "vdc", "name": "Vsource", "p": "dc_source", "n": "0",
         "v": source_v, "r_ser": 0.03 if forward else 0.10},
    ]
    elements += _active_bridge("dc_source", "drive_a", "drive_b", 10.0 if forward else 2.0)
    if forward:
        elements += [
            {"type": "capacitor", "name": "Crp", "p": "drive_a", "n": "rp_c",
             "c": 52.7e-9, "r_esr": 0.015, "v_init": 0.0},
            {"type": "inductor", "name": "Lrp", "p": "rp_c", "n": "pri_dot",
             "l": 25e-6 / 13.0, "r_ser": 0.015},
            {"type": "transformer", "name": "T1", "p_pos": "pri_dot",
             "p_neg": "drive_b", "s_pos": "sec_dot", "s_neg": "sec_return",
             "ratio": 1.0 / 1.33, "l_mag": 25e-6, "r_mag": 0.02},
            {"type": "inductor", "name": "Lrs", "p": "sec_dot", "n": "rs_l",
             "l": (25e-6 / 13.0) / (1.33 * 1.33), "r_ser": 0.01},
            {"type": "capacitor", "name": "Crs", "p": "rs_l", "n": "recv_a",
             "c": 52.7e-9 * 1.33 * 1.33, "r_esr": 0.01, "v_init": 0.0},
            {"type": "resistor", "name": "RsecCommonMode", "p": "recv_a",
             "n": "0", "r": 4700.0},
            {"type": "resistor", "name": "RsecReturn", "p": "sec_return",
             "n": "recv_b", "r": 0.01},
        ]
    else:
        elements += [
            {"type": "capacitor", "name": "Crs", "p": "drive_a", "n": "rs_c",
             "c": 52.7e-9 * 1.33 * 1.33, "r_esr": 0.01, "v_init": 0.0},
            {"type": "inductor", "name": "Lrs", "p": "rs_c", "n": "sec_dot",
             "l": (25e-6 / 13.0) / (1.33 * 1.33), "r_ser": 0.01},
            {"type": "transformer", "name": "T1", "p_pos": "sec_dot",
             "p_neg": "drive_b", "s_pos": "pri_dot", "s_neg": "pri_return",
             "ratio": 1.33, "l_mag": 25e-6 / (1.33 * 1.33), "r_mag": 0.02},
            {"type": "inductor", "name": "Lrp", "p": "pri_dot", "n": "rp_l",
             "l": 25e-6 / 13.0, "r_ser": 0.015},
            {"type": "capacitor", "name": "Crp", "p": "rp_l", "n": "recv_a",
             "c": 52.7e-9, "r_esr": 0.015, "v_init": 0.0},
            # Reference the receiving tank when the four rectifier diodes are off.
            {"type": "resistor", "name": "RpriCommonMode", "p": "recv_a", "n": "0", "r": 4700.0},
            {"type": "resistor", "name": "RpriReturn", "p": "pri_return",
             "n": "recv_b", "r": 0.01},
        ]
    elements += [
        {"type": "diode_bridge", "name": "ReceiveRect", "ac_p": "recv_a",
         "ac_n": "recv_b", "dc_p": "vout", "dc_n": "0", "vf": 0.05,
         "g_on": 100.0, "g_off": 1e-8},
        {"type": "capacitor", "name": "Cout", "p": "vout", "n": "0",
         "c": 1e-3, "r_esr": 0.01, "v_init": ref_v * (0.98 if forward else 0.995)},
        {"type": "resistor", "name": "Rload", "p": "vout", "n": "0", "r": load_r},
    ]
    netlist = {
        "schema": "sim_ys.mna_netlist.v1",
        "name": f"TIDM-02002 independent CLLLC {scenario}",
        "description": "Independent public-parameter model; receiving bridge uses a low-drop rectifier equivalent.",
        "simulation": {"t_stop_s": 0.004 if forward else 0.0005,
                       "sample_period_s": 1e-7},
        "dsp_bindings": {
            "clock_hz": 200_000_000,
            "modulators": [{
                "kind": "pfm", "mod_ch": 0, "count_mode": "up_down",
                "pfm_dir": "period_inc", "min_pwm_count": 143,
                "max_pwm_count": 333, "init_pcmd": 0.30,
                "init_duty_cmd": 0.5, "red_counts": 10, "fed_counts": 10,
                "soca": {"src": "zero", "prescale": 1},
            }],
            "adc": [{
                "soc_id": 0, "sig_id": 0, "mod_ch": 0, "trigger": "soca",
                "adc_bits": 12, "input_is_phys": True,
                "phys_span": 500.0 if forward else 700.0,
                "acq_time_s": 8e-8, "conv_delay_s": 2.2e-7,
            }],
        },
        "control": {
            "kind": "voltage_pfm_pi", "mod_ch": 0, "soc_id": 0,
            "ref_v": ref_v,
            "start_ref_v": ref_v * 0.98 if forward else ref_v,
            "softstart_s": 5e-4 if forward else 0.0,
            "kp": 0.006 if forward else 0.004,
            "ki": 3.0,
            "exec_delay_s": 3e-7,
        },
        "elements": elements,
        "signals": [{"sig_id": 0, "kind": "node_v", "p": "vout", "n": "0"}],
        "probes": [
            {"id": "vout_v", "label": "Receiving DC voltage", "kind": "node_v",
             "p": "vout", "n": "0"},
            {"id": "vdrive_v", "label": "Sending bridge voltage", "kind": "node_v",
             "p": "drive_a", "n": "drive_b"},
            {"id": "isource_a", "label": "Sending DC source current", "kind": "elem_i",
             "elem": "Vsource"},
            {"id": "irp_a", "label": "Primary resonant current", "kind": "elem_i",
             "elem": "Lrp"},
            {"id": "irs_a", "label": "Secondary resonant current", "kind": "elem_i",
             "elem": "Lrs"},
            {"id": "bridge_h", "label": "Sending diagonal high", "kind": "gate",
             "mod_ch": 0, "pin": "A_H"},
            {"id": "bridge_l", "label": "Sending diagonal low", "kind": "gate",
             "mod_ch": 0, "pin": "A_L"},
            {"id": "adc_vout_v", "label": "Sampled receiving voltage",
             "kind": "adc_phys", "unit": "V", "soc_id": 0},
        ],
    }
    return netlist


def _native_metrics(stdout: str) -> dict[str, float]:
    values = {}
    for token in stdout.split():
        key, separator, value = token.partition("=")
        if separator:
            values[key] = float(value)
    return values


def _wave_metrics(wfs: Path, scenario: str, steady_start: float) -> dict[str, float | str]:
    import numpy as np
    from tools.analyze_wfs import _load_wfs

    manifest, axes, signals = _load_wfs(wfs)
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    gate = signals["bridge_h"]
    gate_times = axes[entries["bridge_h"]["axis"]]
    rising = gate_times[1:][(gate[:-1] == 0) & (gate[1:] == 1)]
    rising = rising[rising >= steady_start]
    if len(rising) < 20:
        raise ValueError("insufficient steady-state CLLLC gate edges")
    source_current = signals["isource_a"]
    current_times = axes[entries["isource_a"]["axis"]]
    current_mask = current_times >= steady_start
    steady_current = source_current[current_mask]
    vout = signals["vout_v"]
    vout_times = axes[entries["vout_v"]["axis"]]
    vout_mask = vout_times >= steady_start
    steady_vout = vout[vout_mask]
    source_v = 400.0 if scenario == "forward_400_to_300" else 300.0
    load_r = 20.0 if scenario == "forward_400_to_300" else 160.0
    source_duration = float(current_times[-1] - current_times[current_mask][0])
    vout_steady_times = vout_times[vout_mask]
    vout_duration = float(vout_steady_times[-1] - vout_steady_times[0])
    source_power = float(-source_v * trapezoid(steady_current, current_times[current_mask]) / source_duration)
    load_power = float(trapezoid(steady_vout * steady_vout, vout_steady_times) / vout_duration / load_r)
    capacitor_power = float(0.5e-3 * (steady_vout[-1] * steady_vout[-1] -
                            steady_vout[0] * steady_vout[0]) / vout_duration)
    selected_direction = ("primary_to_secondary" if scenario == "forward_400_to_300"
                          else "secondary_to_primary")
    return {
        "switching_frequency_hz": float(np.mean(1.0 / np.diff(rising))),
        "source_power_w": source_power,
        "load_power_w": load_power,
        "output_capacitor_power_w": capacitor_power,
        "received_power_w": load_power + capacitor_power,
        "adc_final_v": float(signals["adc_vout_v"][-1]),
        "power_direction": (selected_direction if source_power > 0.0
                            else "opposes_selected_direction"),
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
    executable = build("mna_netlist_runner", output)
    wfs = (output / "result.wfs").resolve()
    stop_s = 0.004 if scenario == "forward_400_to_300" else 0.0005
    steady_start = 0.003 if scenario == "forward_400_to_300" else 0.0003
    stdout = invoke([executable, "--netlist", netlist_path, "--wfs-out", wfs,
                     "--t-stop", str(stop_s), "--steady-start", str(steady_start),
                     "--steady-stop", str(stop_s),
                     "--rtol", "2e-5", "--atol-v", "2e-4", "--atol-i", "2e-5"], output / "run.log", 220)
    metrics = _native_metrics(stdout) | _wave_metrics(wfs, scenario, steady_start)
    reference = 300.0 if scenario == "forward_400_to_300" else 400.0
    expected_direction = ("primary_to_secondary" if scenario == "forward_400_to_300"
                          else "secondary_to_primary")
    checks = [
        _check("finite_wfs", wfs.is_file() and metrics["finite"] == 1,
               str(wfs), "fresh finite WFS exists"),
        _check("published_frequency_range", 300_000 <= metrics["switching_frequency_hz"] <= 700_000,
               metrics["switching_frequency_hz"], "300..700 kHz"),
        _check("near_nominal_frequency", abs(metrics["switching_frequency_hz"] - F_NOMINAL_HZ) <= 100_000,
               metrics["switching_frequency_hz"], "500 kHz +/- 100 kHz"),
        _check("regulated_receive_voltage" if scenario == "forward_400_to_300" else
               "receive_voltage_window", abs(metrics["vout_mean"] - reference) <= 0.04 * reference,
               metrics["vout_mean"], f"within 4% of {reference} V"),
        _check("bounded_ripple", metrics["vout_p2p"] <= 0.04 * reference,
               metrics["vout_p2p"], "<= 4% of receive voltage"),
        _check("source_delivers_power",
               metrics["source_power_w"] > (500.0 if scenario == "forward_400_to_300" else 250.0),
               metrics["source_power_w"],
               "> 500 W forward or > 250 W reverse from selected sending port"),
        _check("load_receives_power", metrics["load_power_w"] > 500.0,
               metrics["load_power_w"], "> 500 W at selected receiving port"),
        _check("net_received_power",
               metrics["received_power_w"] > (500.0 if scenario == "forward_400_to_300" else 100.0),
               metrics["received_power_w"],
               "load power plus capacitor energy rate is positive and material"),
        _check("power_direction", metrics["power_direction"] == expected_direction,
               metrics["power_direction"], expected_direction),
        _check("complementary_gate_safety", metrics["shoot_through"] == 0,
               metrics["shoot_through"], "0 simultaneous high/low samples"),
        _check("isr_overruns", metrics["isr_overruns"] == 0,
               metrics["isr_overruns"], "0"),
    ]
    min_updates = 1200 if scenario == "forward_400_to_300" else 150
    checks.insert(3, _check("sampled_control", metrics["controller_updates"] >= min_updates,
                           metrics["controller_updates"],
                           f">= {min_updates} PWM-triggered ADC/ISR updates"))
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
