#!/usr/bin/env python3
"""Run an independent TIDA-010062 half-bridge LLC switching model."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from demo.ti_digitalpower_sdk.shared.native_build import build, invoke
SCENARIOS = {"nominal_voltage_pfm"}


def _netlist() -> dict:
    return {
        "schema": "sim_ys.mna_netlist.v1",
        "name": "TIDA-010062 independent half-bridge LLC",
        "description": "Independent public-parameter model; no TI firmware source is included.",
        "simulation": {"t_stop_s": 0.006, "sample_period_s": 2.5e-7},
        "dsp_bindings": {
            "clock_hz": 200_000_000,
            "modulators": [{
                "kind": "pfm", "mod_ch": 0, "count_mode": "up_down",
                "pfm_dir": "period_inc", "min_pwm_count": 400,
                "max_pwm_count": 1250, "init_pcmd": 0.3694,
                "init_duty_cmd": 0.5, "red_counts": 20, "fed_counts": 20,
                "soca": {"src": "zero", "prescale": 1},
            }],
            "adc": [{
                "soc_id": 0, "sig_id": 0, "mod_ch": 0, "trigger": "soca",
                "adc_bits": 12, "input_is_phys": True, "phys_span": 20.0,
                "acq_time_s": 1e-7, "conv_delay_s": 3e-7,
            }],
        },
        "control": {
            "kind": "voltage_pfm_pi", "mod_ch": 0, "soc_id": 0,
            "ref_v": 12.0, "start_ref_v": 11.5, "softstart_s": 0.001,
            "kp": 0.025, "ki": 8.0, "exec_delay_s": 8e-7,
        },
        "elements": [
            {"type": "vdc", "name": "Vin", "p": "vin", "n": "0", "v": 385.0,
             "r_ser": 0.05},
            {"type": "halfbridge", "name": "HB", "dc_p": "vin", "sw": "sw",
             "dc_n": "0", "mod_ch": 0, "g_on": 20.0, "coss_f": 2e-10},
            {"type": "capacitor", "name": "Cr", "p": "sw", "n": "tank",
             "c": 66e-9, "r_esr": 0.025, "v_init": 192.5},
            {"type": "inductor", "name": "Lr", "p": "tank", "n": "pri",
             "l": 19e-6, "r_ser": 0.035},
            {"type": "transformer", "name": "T1", "p_pos": "pri", "p_neg": "0",
             "s_pos": "sec_a", "s_neg": "sec_b", "ratio": 0.0625,
             "l_mag": 114e-6, "r_mag": 0.05},
            {"type": "diode_bridge", "name": "Rect", "ac_p": "sec_a",
             "ac_n": "sec_b", "dc_p": "vout", "dc_n": "0", "vf": 0.05,
             "g_on": 1000.0, "g_off": 1e-8},
            {"type": "capacitor", "name": "Cout", "p": "vout", "n": "0",
             "c": 4.7e-3, "r_esr": 0.003, "v_init": 11.5},
            {"type": "resistor", "name": "Rload", "p": "vout", "n": "0",
             "r": 0.18},
        ],
        "signals": [{"sig_id": 0, "kind": "node_v", "p": "vout", "n": "0"}],
        "probes": [
            {"id": "vout_v", "label": "Output voltage", "kind": "node_v",
             "p": "vout", "n": "0"},
            {"id": "vsw_v", "label": "Half-bridge switch node", "kind": "node_v",
             "p": "sw", "n": "0"},
            {"id": "vsec_v", "label": "Secondary winding voltage", "kind": "node_v",
             "p": "sec_a", "n": "sec_b"},
            {"id": "ir_a", "label": "Resonant current", "kind": "elem_i",
             "elem": "Lr"},
            {"id": "pfm_h", "label": "High-side gate", "kind": "gate",
             "mod_ch": 0, "pin": "A_H"},
            {"id": "pfm_l", "label": "Low-side gate", "kind": "gate",
             "mod_ch": 0, "pin": "A_L"},
            {"id": "adc_vout_v", "label": "Sampled output voltage",
             "kind": "adc_phys", "unit": "V", "soc_id": 0},
        ],
    }


def _native_metrics(stdout: str) -> dict[str, float]:
    result = {}
    for token in stdout.split():
        key, separator, value = token.partition("=")
        if separator:
            result[key] = float(value)
    return result


def _wave_metrics(wfs: Path) -> dict[str, float]:
    import numpy as np
    from tools.analyze_wfs import _load_wfs

    manifest, axes, signals = _load_wfs(wfs)
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    gate = signals["pfm_h"]
    times = axes[entries["pfm_h"]["axis"]]
    rising = times[1:][(gate[:-1] == 0) & (gate[1:] == 1)]
    periods = np.diff(rising)
    tail = periods[rising[1:] >= 0.0045]
    if len(tail) < 10:
        raise ValueError("insufficient steady-state PFM gate edges")
    adc = signals["adc_vout_v"]
    current = signals["ir_a"]
    current_times = axes[entries["ir_a"]["axis"]]
    current_tail = current[current_times >= 0.0045]
    return {
        "frequency_mean_hz": float(np.mean(1.0 / tail)),
        "frequency_min_hz": float(np.min(1.0 / tail)),
        "frequency_max_hz": float(np.max(1.0 / tail)),
        "adc_final_v": float(adc[-1]),
        "resonant_current_rms_a": float(np.sqrt(np.mean(current_tail * current_tail))),
    }


def _check(name: str, passed: bool, measured, expected: str) -> dict:
    return {"id": name, "passed": bool(passed), "measured": measured,
            "expected": expected}


def run(output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("out-dir must be unique or empty")
    output.mkdir(parents=True, exist_ok=True)
    netlist = _netlist()
    netlist_path = output / "netlist.json"
    netlist_path.write_text(json.dumps(netlist, indent=2) + "\n", encoding="utf-8")
    executable = build("mna_netlist_runner", output)
    wfs = (output / "result.wfs").resolve()
    native = invoke([
        executable, "--netlist", netlist_path, "--wfs-out", wfs,
        "--t-stop", "0.006", "--steady-start", "0.0045", "--steady-stop", "0.006",
    ], output / "simulation.log", 120)
    metrics = _native_metrics(native) | _wave_metrics(wfs)
    checks = [
        _check("finite_wfs", wfs.is_file() and metrics["finite"] == 1,
               str(wfs), "fresh finite WFS exists"),
        _check("stable_switching", metrics["frequency_min_hz"] >= 80_000 and
               metrics["frequency_max_hz"] <= 250_000,
               [metrics["frequency_min_hz"], metrics["frequency_max_hz"]],
               "all steady cycles within published 80..250 kHz range"),
        _check("sampled_control", metrics["controller_updates"] >= 500,
               metrics["controller_updates"], ">= 500 PWM-triggered ADC/ISR updates"),
        _check("regulated_voltage", 11.6 <= metrics["vout_mean"] <= 12.4,
               metrics["vout_mean"], "11.6..12.4 V steady mean"),
        _check("bounded_ripple", metrics["vout_p2p"] <= 0.8,
               metrics["vout_p2p"], "<= 0.8 V steady peak-to-peak"),
        _check("complementary_gate_safety", metrics["shoot_through"] == 0,
               metrics["shoot_through"], "0 simultaneous high/low samples"),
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
        result = run(args.out_dir.resolve())
    except Exception as exc:
        result = {"status": "FAIL", "wfs_path": "", "metrics": {},
                  "checks": [{"id": "runner", "passed": False,
                              "measured": str(exc),
                              "expected": "successful independent simulation"}]}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
