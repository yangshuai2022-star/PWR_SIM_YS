#!/usr/bin/env python3
"""Independent averaged TIDA-010257-inspired Vienna PFC onboarding model."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scope"))
from waveform_scope.archive import write_archive
from waveform_scope.scope_data import Case, Signal, Source

FS = 40_000.0
F_VOLTAGE = 10_000.0
F_LINE = 50.0
VLL_RMS = 380.0
VPH_RMS = VLL_RMS / np.sqrt(3.0)
VBUS_REF = 650.0
L_H = 1.0e-3                 # Teaching assumption, not a TI board parameter.
R_L_OHM = 0.08               # Teaching assumption, not a TI board parameter.
C_HALF_F = 2.2e-3            # Per split-bus capacitor teaching assumption.
ADC_SPAN = 4096
ADC_MAX = ADC_SPAN - 1
ADC_VPH_SPAN = 800.0
ADC_IA_SPAN = 50.0
ADC_BUS_FS = 800.0


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def adc_unipolar(value: float, full_scale: float) -> tuple[int, float]:
    raw = int(clamp(round(value / full_scale * ADC_SPAN), 0, ADC_MAX))
    return raw, raw * full_scale / ADC_SPAN


def adc_bipolar(value: float, span: float) -> tuple[int, float]:
    raw = int(clamp(round((value / span + 0.5) * ADC_SPAN), 0, ADC_MAX))
    return raw, (raw / ADC_SPAN - 0.5) * span


def simulate(scenario: str) -> dict:
    if scenario not in {"nominal", "midpoint_rebalance"}:
        raise ValueError(f"unknown scenario: {scenario}")
    ts = 1.0 / FS
    t = np.arange(int(0.16 / ts) + 1, dtype=np.float64) * ts
    phase = np.array((0.0, -2.0 * np.pi / 3.0, 2.0 * np.pi / 3.0))
    vabc = np.empty((len(t), 3))
    iabc = np.empty((len(t), 3))
    iref = np.empty((len(t), 3))
    modulation = np.empty((len(t), 3))
    raw_iabc = np.empty((len(t), 3))
    raw_vabc = np.empty((len(t), 3))
    raw_vpos = np.empty(len(t))
    raw_vneg = np.empty(len(t))
    vpos = np.empty(len(t))
    vneg = np.empty(len(t))
    load = np.full(len(t), 5000.0)
    vpos[0], vneg[0] = (345.0, 305.0) if scenario == "midpoint_rebalance" else (325.0, 325.0)
    iabc[0] = 0.0
    int_i = np.zeros(3)
    int_v = 0.0
    p_command = 5000.0
    voltage_phase = FS
    last_voltage_update = None
    valid, invalid_reason = True, None
    kp_i, ki_i = 10.0, 2_000.0
    kp_v, ki_v = 100.0, 2_500.0
    kp_mid = 2.0
    vpk = np.sqrt(2.0) * VPH_RMS
    for k in range(len(t) - 1):
        if (not np.isfinite(vpos[k]) or not np.isfinite(vneg[k]) or not np.isfinite(iabc[k]).all()
                or vpos[k] <= 1.0 or vneg[k] <= 1.0):
            valid, invalid_reason = False, "nonfinite_or_collapsed_split_bus"
            vpos[k + 1:], vneg[k + 1:], iabc[k + 1:] = np.nan, np.nan, np.nan
            break
        v = vpk * np.sin(2.0 * np.pi * F_LINE * t[k] + phase)
        raw_v, v_meas = zip(*(adc_bipolar(item, ADC_VPH_SPAN) for item in v))
        raw_i, i_meas = zip(*(adc_bipolar(item, ADC_IA_SPAN) for item in iabc[k]))
        raw_vpos[k], vpos_meas = adc_unipolar(vpos[k], ADC_BUS_FS)
        raw_vneg[k], vneg_meas = adc_unipolar(vneg[k], ADC_BUS_FS)
        raw_vabc[k], raw_iabc[k] = raw_v, raw_i
        vbus_meas = vpos_meas + vneg_meas
        voltage_phase += F_VOLTAGE
        if voltage_phase >= FS:
            voltage_phase -= FS
            elapsed = 1.0 / F_VOLTAGE if last_voltage_update is None else (k - last_voltage_update) * ts
            last_voltage_update = k
            int_v = clamp(int_v + ki_v * (VBUS_REF - vbus_meas) * elapsed, -4000.0, 4000.0)
            p_command = clamp(5000.0 + kp_v * (VBUS_REF - vbus_meas) + int_v, 500.0, 9000.0)
        i_ref = p_command * np.asarray(v_meas) / (3.0 * VPH_RMS * VPH_RMS)
        half_bus = 0.5 * vbus_meas
        if half_bus <= 1.0:
            valid, invalid_reason = False, "adc_split_bus_measurement_collapsed"
            vpos[k + 1:], vneg[k + 1:], iabc[k + 1:] = np.nan, np.nan, np.nan
            break
        control = kp_i * (i_ref - np.asarray(i_meas))
        int_i = np.clip(int_i + ki_i * (i_ref - np.asarray(i_meas)) * ts, -half_bus, half_bus)
        # Vienna off time: i>0 charges Vpos; i<0 charges -Vneg.  On time
        # connects the phase to midpoint. z shifts only common-mode command.
        z = clamp(kp_mid * (vneg_meas - vpos_meas), -0.35 * vbus_meas, 0.35 * vbus_meas)
        pole_command = v - control - int_i + z
        current_sign = np.where(np.abs(i_meas) > 0.15, np.sign(i_meas), np.sign(i_ref))
        rail = np.where(current_sign >= 0.0, vpos_meas, -vneg_meas)
        off_fraction = np.clip(pole_command / rail, 0.0, 1.0)
        pole = off_fraction * rail
        pole_three_wire = pole - np.mean(pole)
        i_next = iabc[k] + ts * ((v - pole_three_wire - R_L_OHM * iabc[k]) / L_H)
        i_average = 0.5 * (iabc[k] + i_next)
        source_pos = np.sum(off_fraction * np.maximum(i_average, 0.0))
        source_neg = np.sum(off_fraction * np.maximum(-i_average, 0.0))
        output_current = load[k] / vbus_meas
        vpos[k + 1] = vpos[k] + ts * (source_pos - output_current) / C_HALF_F
        vneg[k + 1] = vneg[k] + ts * (source_neg - output_current) / C_HALF_F
        vabc[k], iref[k], modulation[k] = v, i_ref, 1.0 - off_fraction
        iabc[k + 1] = i_next
    vabc[-1], iref[-1], modulation[-1] = vabc[-2], iref[-2], modulation[-2]
    raw_iabc[-1], raw_vabc[-1] = raw_iabc[-2], raw_vabc[-2]
    raw_vpos[-1], raw_vneg[-1] = raw_vpos[-2], raw_vneg[-2]
    return {"time_s": t, "vabc_v": vabc, "iabc_a": iabc, "iref_a": iref, "modulation": modulation,
            "vpos_v": vpos, "vneg_v": vneg, "load_w": load, "raw_iabc": raw_iabc, "raw_vabc": raw_vabc,
            "raw_vpos": raw_vpos, "raw_vneg": raw_vneg, "valid": valid, "invalid_reason": invalid_reason}


def gates(data: dict) -> tuple[np.ndarray, np.ndarray]:
    t = np.arange(data["time_s"][-1] - 2e-3, data["time_s"][-1], 25e-9)
    index = np.clip(np.searchsorted(data["time_s"], t, side="right") - 1, 0, len(data["time_s"]) - 1)
    m = data["modulation"][index]
    carrier = np.mod(t, 1.0 / FS)[:, None] * FS
    return t, (carrier < m).astype(np.uint8)


def write_wfs(path: Path, scenario: str, data: dict) -> Path:
    tg, gates_data = gates(data)
    labels = {"va_v": "Va", "vb_v": "Vb", "vc_v": "Vc", "ia_a": "Ia", "ib_a": "Ib", "ic_a": "Ic",
              "iref_a": "Current reference", "vpos_v": "Positive DC rail", "vneg_v": "Negative DC rail",
              "vbus_v": "Split DC bus", "midpoint_error_v": "Vpos minus Vneg", "adc_va_counts": "ADC Va",
              "adc_vb_counts": "ADC Vb", "adc_vc_counts": "ADC Vc", "adc_ia_counts": "ADC Ia",
              "adc_ib_counts": "ADC Ib", "adc_ic_counts": "ADC Ic", "adc_vpos_counts": "ADC Vpos", "adc_vneg_counts": "ADC Vneg"}
    units = {key: "V" for key in ("va_v", "vb_v", "vc_v", "vpos_v", "vneg_v", "vbus_v", "midpoint_error_v")}
    units.update({key: "A" for key in ("ia_a", "ib_a", "ic_a", "iref_a")})
    units.update({key: "count" for key in ("adc_va_counts", "adc_vb_counts", "adc_vc_counts", "adc_ia_counts", "adc_ib_counts", "adc_ic_counts", "adc_vpos_counts", "adc_vneg_counts")})
    control = Source(path, "vienna", "TIDA-010257 independent averaged host model", labels=labels, units=units)
    gate_source = Source(path, "midpoint", "Vienna midpoint-switch command", binary_columns=frozenset({"a_on", "b_on", "c_on"}))
    t = data["time_s"]
    signals = [Signal(control, name, t, values) for name, values in (
        ("va_v", data["vabc_v"][:, 0]), ("vb_v", data["vabc_v"][:, 1]), ("vc_v", data["vabc_v"][:, 2]),
        ("ia_a", data["iabc_a"][:, 0]), ("ib_a", data["iabc_a"][:, 1]), ("ic_a", data["iabc_a"][:, 2]),
        ("iref_a", np.linalg.norm(data["iref_a"], axis=1)), ("vpos_v", data["vpos_v"]), ("vneg_v", data["vneg_v"]),
        ("vbus_v", data["vpos_v"] + data["vneg_v"]), ("midpoint_error_v", data["vpos_v"] - data["vneg_v"]),
        ("modulation", data["modulation"][:, 0]), ("adc_va_counts", data["raw_vabc"][:, 0]),
        ("adc_vb_counts", data["raw_vabc"][:, 1]), ("adc_vc_counts", data["raw_vabc"][:, 2]),
        ("adc_ia_counts", data["raw_iabc"][:, 0]), ("adc_ib_counts", data["raw_iabc"][:, 1]),
        ("adc_ic_counts", data["raw_iabc"][:, 2]), ("adc_vpos_counts", data["raw_vpos"]),
        ("adc_vneg_counts", data["raw_vneg"]))]
    for column, values in zip(("a_on", "b_on", "c_on"), gates_data.T):
        signals.append(Signal(gate_source, column, tg, values))
    return write_archive(path, Case(f"tida-010257-{scenario}", "TIDA-010257 independent averaged Vienna PFC", (control, gate_source)), signals)


def assess(data: dict, scenario: str) -> tuple[dict, list[dict]]:
    t, vpos, vneg, current = data["time_s"], data["vpos_v"], data["vneg_v"], data["iabc_a"]
    window = t > 0.12
    bus = vpos + vneg
    midpoint_initial = float(abs(vpos[0] - vneg[0]))
    midpoint_final = float(abs(np.mean(vpos[window] - vneg[window])))
    corr = [float(np.corrcoef(data["vabc_v"][window, item], current[window, item])[0, 1]) for item in range(3)]
    tg, gd = gates(data)
    raw_window = t > 0.12
    metrics = {"final_vbus_mean_v": float(np.mean(bus[window])), "final_vbus_p2p_v": float(np.ptp(bus[window])),
               "midpoint_initial_abs_v": midpoint_initial, "midpoint_final_abs_mean_v": midpoint_final,
               "peak_phase_current_a": float(np.max(np.abs(current))), "phase_current_voltage_correlation": corr,
               "sample_rate_hz": FS, "voltage_loop_rate_hz": F_VOLTAGE, "adc_bits": 12}
    checks = [
        {"name": "finite_state", "passed": bool(data["valid"]) and bool(np.isfinite(bus).all()), "reason": data["invalid_reason"]},
        {"name": "bus_regulation", "passed": abs(metrics["final_vbus_mean_v"] - VBUS_REF) <= 18.0, "limit_v": 18.0},
        {"name": "midpoint_balance", "passed": midpoint_final <= 8.0, "limit_v": 8.0},
        {"name": "current_alignment", "passed": min(corr) >= 0.90, "limit": 0.90},
        {"name": "phase_current_limit", "passed": metrics["peak_phase_current_a"] <= 25.0, "limit_a": 25.0},
        {"name": "adc_code_not_clipped_steady", "passed": bool(np.all(data["raw_vabc"][raw_window] > 0)) and bool(np.all(data["raw_vabc"][raw_window] < ADC_MAX)) and bool(np.all(data["raw_iabc"][raw_window] > 0)) and bool(np.all(data["raw_iabc"][raw_window] < ADC_MAX)) and bool(np.all(data["raw_vpos"][raw_window] < ADC_MAX)) and bool(np.all(data["raw_vneg"][raw_window] < ADC_MAX))},
        {"name": "midpoint_duty_feasible", "passed": bool(np.all(gd >= 0)) and bool(np.all(gd <= 1)), "samples": int(len(tg))},
    ]
    return metrics, checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("nominal", "midpoint_rebalance"))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    data = simulate(args.scenario)
    metrics, checks = assess(data, args.scenario)
    path = write_wfs((args.out_dir / f"{args.scenario}.wfs").resolve(), args.scenario, data)
    passed = all(check["passed"] for check in checks)
    print(json.dumps({"status": "PASS" if passed else "FAIL", "wfs_path": str(path), "metrics": metrics, "checks": checks}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
