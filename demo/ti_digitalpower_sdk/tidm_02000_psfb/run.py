#!/usr/bin/env python3
"""Run an independent TIDM-02000 PSFB switching model."""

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


SCENARIOS = {"regulated_300w"}
PERIOD_S = 1e-5


def _netlist() -> dict:
    return {
        "schema": "sim_ys.mna_netlist.v1",
        "name": "TIDM-02000 independent PSFB voltage-mode demonstration",
        "description": "Independent public-operating-point model; no TI firmware is included.",
        "simulation": {"t_stop_s": 0.008, "sample_period_s": 2.5e-7},
        "dsp_bindings": {
            "clock_hz": 200_000_000,
            "modulators": [{
                "kind": "ps", "mod_ch": 0, "count_mode": "up_down",
                "max_pwm_count": 1000, "phase_mode": "unidir",
                "max_phase_shift": 0.5, "init_pcmd": 0.48,
                "init_duty_a": 0.5, "init_duty_b": 0.5,
                "red_counts_a": 20, "fed_counts_a": 20,
                "red_counts_b": 20, "fed_counts_b": 20,
                "soca": {"src": "zero", "prescale": 1},
            }],
            "adc": [{
                "soc_id": 0, "sig_id": 0, "mod_ch": 0, "trigger": "soca",
                "adc_bits": 12, "input_is_phys": True, "phys_span": 20.0,
                "acq_time_s": 1e-7, "conv_delay_s": 3e-7,
            }],
        },
        "control": {
            "soc_id": 0, "mod_ch": 0, "ref_v": 12.0, "feedforward": 0.48,
            "kp": 0.025, "ki": 7.0, "min_command": 0.05, "max_command": 0.9,
        },
        "elements": [
            {"type": "vdc", "name": "Vin", "p": "vin", "n": "0", "v": 400.0,
             "r_ser": 0.05},
            {"type": "mosfet", "name": "Q1", "d": "vin", "s": "pri_a",
             "g_on": 5.0, "mod_ch": 0, "pin": "A_H"},
            {"type": "mosfet", "name": "Q4", "d": "pri_a", "s": "0",
             "g_on": 5.0, "mod_ch": 0, "pin": "A_L"},
            {"type": "mosfet", "name": "Q2", "d": "vin", "s": "pri_b",
             "g_on": 5.0, "mod_ch": 0, "pin": "B_H"},
            {"type": "mosfet", "name": "Q3", "d": "pri_b", "s": "0",
             "g_on": 5.0, "mod_ch": 0, "pin": "B_L"},
            {"type": "resistor", "name": "Rpri", "p": "pri_a", "n": "shim_a",
             "r": 0.05},
            {"type": "inductor", "name": "Lshim", "p": "shim_a", "n": "xfmr_p",
             "l": 2e-6, "r_ser": 0.02},
            {"type": "transformer", "name": "T1", "p_pos": "xfmr_p",
             "p_neg": "pri_b", "s_pos": "sec_a", "s_neg": "sec_b",
             "ratio": 0.0625, "l_mag": 1e-3, "r_mag": 0.05},
            {"type": "diode_bridge", "name": "Rect", "ac_p": "sec_a",
             "ac_n": "sec_b", "dc_p": "rect", "dc_n": "0", "vf": 0.05,
             "g_on": 1000.0, "g_off": 1e-8},
            {"type": "inductor", "name": "Lout", "p": "rect", "n": "vout",
             "l": 20e-6, "r_ser": 0.002},
            {"type": "capacitor", "name": "Cout", "p": "vout", "n": "0",
             "c": 2.2e-3, "r_esr": 0.003, "v_init": 11.5},
            {"type": "resistor", "name": "Rload", "p": "vout", "n": "0",
             "r": 0.48},
        ],
        "signals": [{"sig_id": 0, "kind": "node_v", "p": "vout", "n": "0"}],
        "probes": [
            {"id": "vout_v", "label": "Output voltage", "kind": "node_v",
             "p": "vout", "n": "0"},
            {"id": "vpri_v", "label": "Primary bridge voltage", "kind": "node_v",
             "p": "pri_a", "n": "pri_b"},
            {"id": "vrect_v", "label": "Rectified secondary voltage", "kind": "node_v",
             "p": "rect", "n": "0"},
            {"id": "ipri_a", "label": "Primary current", "kind": "elem_i",
             "elem": "Lshim"},
            {"id": "iout_a", "label": "Output inductor current", "kind": "elem_i",
             "elem": "Lout"},
            {"id": "leg_a_h", "label": "Primary leg A high", "kind": "gate",
             "mod_ch": 0, "pin": "A_H"},
            {"id": "leg_a_l", "label": "Primary leg A low", "kind": "gate",
             "mod_ch": 0, "pin": "A_L"},
            {"id": "leg_b_h", "label": "Primary leg B high", "kind": "gate",
             "mod_ch": 0, "pin": "B_H"},
            {"id": "leg_b_l", "label": "Primary leg B low", "kind": "gate",
             "mod_ch": 0, "pin": "B_L"},
            {"id": "adc_vout_v", "label": "Sampled output voltage",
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


def _wave_metrics(wfs: Path) -> dict[str, float]:
    import numpy as np
    from tools.analyze_wfs import _load_wfs

    manifest, axes, signals = _load_wfs(wfs)
    entries = {entry["id"]: entry for entry in manifest["signals"]}
    edges = {}
    for gate in ("leg_a_h", "leg_b_h"):
        values = signals[gate]
        times = axes[entries[gate]["axis"]]
        rising = times[1:][(values[:-1] == 0) & (values[1:] == 1)]
        edges[gate] = rising[rising >= 0.006]
    if min(map(len, edges.values())) < 10:
        raise ValueError("insufficient steady-state PSFB gate edges")
    periods = np.diff(edges["leg_a_h"])
    offsets = []
    for edge in edges["leg_a_h"][:-1]:
        candidate = edges["leg_b_h"][edges["leg_b_h"] >= edge]
        if len(candidate):
            offsets.append(float(candidate[0] - edge))
    adc = signals["adc_vout_v"]
    return {
        "switching_frequency_hz": float(np.mean(1.0 / periods)),
        "phase_offset_rad": float(np.mean(offsets) / PERIOD_S * 2.0 * math.pi),
        "adc_final_v": float(adc[-1]),
    }


def _check(name: str, passed: bool, measured, expected: str) -> dict:
    return {"id": name, "passed": bool(passed), "measured": measured,
            "expected": expected}


def run(output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("out-dir must be unique or empty")
    output.mkdir(parents=True, exist_ok=True)
    netlist_path = output / "netlist.json"
    netlist_path.write_text(json.dumps(_netlist(), indent=2) + "\n", encoding="utf-8")
    executable = build("ti_psfb_model", output)
    wfs = (output / "result.wfs").resolve()
    stdout = invoke([executable, "--netlist", netlist_path, "--wfs-out", wfs,
                     "--t-stop", "0.008", "--steady-start", "0.006"],
                    output / "run.log", 220)
    metrics = _native_metrics(stdout) | _wave_metrics(wfs)
    checks = [
        _check("finite_wfs", wfs.is_file(), str(wfs), "fresh WFS exists"),
        _check("switching_frequency", abs(metrics["switching_frequency_hz"] - 100_000) <= 150,
               metrics["switching_frequency_hz"], "100 kHz +/- 150 Hz"),
        _check("sampled_control", metrics["controller_updates"] >= 750,
               metrics["controller_updates"], ">= 750 PWM-triggered ADC/ISR updates"),
        _check("regulated_voltage", 11.6 <= metrics["vout_mean"] <= 12.4,
               metrics["vout_mean"], "11.6..12.4 V steady mean"),
        _check("bounded_ripple", metrics["vout_p2p"] <= 1.0,
               metrics["vout_p2p"], "<= 1.0 V steady peak-to-peak"),
        _check("phase_active", metrics["command_max"] - metrics["command_min"] >= 0.01,
               metrics["command_max"] - metrics["command_min"],
               ">= 0.01 normalized command span"),
        _check("phase_bounded", metrics["command_min"] >= 0.05 and
               metrics["command_max"] <= 0.9,
               [metrics["command_min"], metrics["command_max"]], "within [0.05, 0.9]"),
        _check("phase_edge_consistency",
               abs(metrics["phase_offset_rad"] - metrics["command_final"] * math.pi) <= 0.05,
               metrics["phase_offset_rad"], "final command*pi +/- 0.05 rad"),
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
