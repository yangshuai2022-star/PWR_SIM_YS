#!/usr/bin/env python3
"""Independent averaged three-level T-type NPC active-front-end starter model."""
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

FS = 50_000.0
F_VOLTAGE = 10_000.0
F_LINE = 50.0
VLL_RMS = 400.0
VPH_RMS = VLL_RMS / np.sqrt(3.0)
VBUS_REF = 800.0
L_H = 1.0e-3
R_L_OHM = 0.08
C_HALF_F = 2.2e-3
ADC_SPAN = 4096
ADC_MAX = ADC_SPAN - 1
ADC_VPH_SPAN = 800.0
ADC_IA_SPAN = 50.0
ADC_BUS_FS = 1000.0


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def adc_bipolar(value: float, span: float) -> tuple[int, float]:
    raw = int(clamp(round((value / span + 0.5) * ADC_SPAN), 0, ADC_MAX))
    return raw, (raw / ADC_SPAN - 0.5) * span


def adc_unipolar(value: float, full_scale: float) -> tuple[int, float]:
    raw = int(clamp(round(value / full_scale * ADC_SPAN), 0, ADC_MAX))
    return raw, raw * full_scale / ADC_SPAN


def simulate(scenario: str) -> dict:
    if scenario not in {"nominal", "midpoint_rebalance"}:
        raise ValueError(f"unknown scenario: {scenario}")
    ts = 1.0 / FS
    t = np.arange(int(0.16 / ts) + 1, dtype=np.float64) * ts
    angle = np.array((0.0, -2.0 * np.pi / 3.0, 2.0 * np.pi / 3.0))
    vabc, iabc, iref = (np.empty((len(t), 3)) for _ in range(3))
    dplus, dzero, dminus = (np.empty((len(t), 3)) for _ in range(3))
    raw_vabc, raw_iabc = (np.empty((len(t), 3)) for _ in range(2))
    raw_vpos, raw_vneg = np.empty(len(t)), np.empty(len(t))
    vpos, vneg = np.empty(len(t)), np.empty(len(t))
    vpos[0], vneg[0] = (430.0, 370.0) if scenario == "midpoint_rebalance" else (400.0, 400.0)
    iabc[0] = 0.0
    load_w = np.full(len(t), 5000.0)
    int_i, int_v, p_command = np.zeros(3), 0.0, 5000.0
    voltage_phase, last_voltage_update = FS, None
    kp_i, ki_i, kp_v, ki_v, kp_mid = 12.0, 2200.0, 100.0, 2500.0, 2.0
    valid, invalid_reason = True, None
    vpk = np.sqrt(2.0) * VPH_RMS
    for k in range(len(t) - 1):
        if (not np.isfinite(vpos[k]) or not np.isfinite(vneg[k]) or not np.isfinite(iabc[k]).all()
                or vpos[k] <= 1.0 or vneg[k] <= 1.0):
            valid, invalid_reason = False, "nonfinite_or_collapsed_split_bus"
            vpos[k + 1:], vneg[k + 1:], iabc[k + 1:] = np.nan, np.nan, np.nan
            break
        v = vpk * np.sin(2.0 * np.pi * F_LINE * t[k] + angle)
        rv, vm = zip(*(adc_bipolar(x, ADC_VPH_SPAN) for x in v))
        ri, im = zip(*(adc_bipolar(x, ADC_IA_SPAN) for x in iabc[k]))
        raw_vabc[k], raw_iabc[k] = rv, ri
        raw_vpos[k], vp = adc_unipolar(vpos[k], ADC_BUS_FS)
        raw_vneg[k], vn = adc_unipolar(vneg[k], ADC_BUS_FS)
        vbus = vp + vn
        voltage_phase += F_VOLTAGE
        if voltage_phase >= FS:
            voltage_phase -= FS
            elapsed = 1.0 / F_VOLTAGE if last_voltage_update is None else (k - last_voltage_update) * ts
            last_voltage_update = k
            int_v = clamp(int_v + ki_v * (VBUS_REF - vbus) * elapsed, -4500.0, 4500.0)
            p_command = clamp(5000.0 + kp_v * (VBUS_REF - vbus) + int_v, 500.0, 9000.0)
        i_target = p_command * np.asarray(vm) / (3.0 * VPH_RMS * VPH_RMS)
        if vp <= 1.0 or vn <= 1.0:
            valid, invalid_reason = False, "adc_split_bus_measurement_collapsed"
            vpos[k + 1:], vneg[k + 1:], iabc[k + 1:] = np.nan, np.nan, np.nan
            break
        error = i_target - np.asarray(im)
        int_i = np.clip(int_i + ki_i * error * ts, -0.45 * vbus, 0.45 * vbus)
        z = clamp(kp_mid * (vn - vp), -0.35 * vbus, 0.35 * vbus)
        desired_pole = v - kp_i * error - int_i + z
        # Duty-bound three level modulation, unlike Vienna's diode-selected off path.
        positive = np.clip(desired_pole / vp, 0.0, 1.0)
        negative = np.clip(-desired_pole / vn, 0.0, 1.0)
        zero = 1.0 - positive - negative
        # ADC values are controller inputs only; the plant uses actual rail states.
        pole = positive * vpos[k] - negative * vneg[k]
        pole_three_wire = pole - np.mean(pole)
        i_next = iabc[k] + ts * ((v - pole_three_wire - R_L_OHM * iabc[k]) / L_H)
        i_average = 0.5 * (iabc[k] + i_next)
        # + level couples the phase current to Vpos; - level couples -current to Vneg.
        source_pos = np.sum(positive * i_average)
        source_neg = np.sum(-negative * i_average)
        load_current = load_w[k] / (vpos[k] + vneg[k])
        vpos[k + 1] = vpos[k] + ts * (source_pos - load_current) / C_HALF_F
        vneg[k + 1] = vneg[k] + ts * (source_neg - load_current) / C_HALF_F
        vabc[k], iref[k] = v, i_target
        dplus[k], dzero[k], dminus[k] = positive, zero, negative
        iabc[k + 1] = i_next
    for arr in (vabc, iref, dplus, dzero, dminus, raw_vabc, raw_iabc):
        arr[-1] = arr[-2]
    raw_vpos[-1], raw_vneg[-1] = raw_vpos[-2], raw_vneg[-2]
    line_power = np.sum(vabc * iabc, axis=1)
    r_loss = R_L_OHM * np.sum(iabc * iabc, axis=1)
    stored_energy = 0.5 * L_H * np.sum(iabc * iabc, axis=1) + 0.5 * C_HALF_F * (vpos * vpos + vneg * vneg)
    return {"time_s": t, "vabc_v": vabc, "iabc_a": iabc, "iref_a": iref, "dplus": dplus, "dzero": dzero,
            "dminus": dminus, "vpos_v": vpos, "vneg_v": vneg, "load_w": load_w, "raw_vabc": raw_vabc,
            "raw_iabc": raw_iabc, "raw_vpos": raw_vpos, "raw_vneg": raw_vneg, "line_power_w": line_power,
            "r_loss_w": r_loss, "stored_energy_j": stored_energy, "valid": valid, "invalid_reason": invalid_reason}


def level_commands(data: dict) -> tuple[np.ndarray, np.ndarray]:
    """Reconstruct a full final mains period, not merely a PWM fragment."""
    t = np.arange(data["time_s"][-1] - 1.0 / F_LINE, data["time_s"][-1], 20e-9)
    index = np.clip(np.searchsorted(data["time_s"], t, side="right") - 1, 0, len(data["time_s"]) - 1)
    carrier = np.mod(t, 1.0 / FS)[:, None] * FS
    dp, dm = data["dplus"][index], data["dminus"][index]
    return t, np.where(carrier < dp, 1, np.where(carrier < dp + dm, -1, 0)).astype(np.int8)


def write_wfs(path: Path, scenario: str, data: dict) -> Path:
    tl, levels = level_commands(data)
    labels = {"va_v": "Va", "vb_v": "Vb", "vc_v": "Vc", "ia_a": "Ia", "ib_a": "Ib", "ic_a": "Ic",
              "vpos_v": "Positive DC rail", "vneg_v": "Negative DC rail", "vbus_v": "Split DC bus", "midpoint_error_v": "Vpos minus Vneg",
              "adc_va_counts": "ADC Va", "adc_vb_counts": "ADC Vb", "adc_vc_counts": "ADC Vc", "adc_ia_counts": "ADC Ia", "adc_ib_counts": "ADC Ib", "adc_ic_counts": "ADC Ic", "adc_vpos_counts": "ADC Vpos", "adc_vneg_counts": "ADC Vneg", "dplus_a": "Phase-A positive duty", "dzero_a": "Phase-A zero duty", "dminus_a": "Phase-A negative duty", "line_power_w": "Three-phase line power", "r_loss_w": "Inductor copper loss", "stored_energy_j": "Stored L and DC-cap energy"}
    units = {key: "V" for key in ("va_v", "vb_v", "vc_v", "vpos_v", "vneg_v", "vbus_v", "midpoint_error_v")}
    units.update({key: "A" for key in ("ia_a", "ib_a", "ic_a")})
    units.update({key: "W" for key in ("line_power_w", "r_loss_w")})
    units["stored_energy_j"] = "J"
    units.update({key: "count" for key in ("adc_va_counts", "adc_vb_counts", "adc_vc_counts", "adc_ia_counts", "adc_ib_counts", "adc_ic_counts", "adc_vpos_counts", "adc_vneg_counts")})
    control = Source(path, "tnpc", "TIDA-01606 independent averaged T-type NPC host model", labels=labels, units=units)
    commands = Source(path, "level", "T-type commanded phase level", binary_columns=frozenset())
    t = data["time_s"]
    signals = [Signal(control, key, t, value) for key, value in (
        ("va_v", data["vabc_v"][:, 0]), ("vb_v", data["vabc_v"][:, 1]), ("vc_v", data["vabc_v"][:, 2]),
        ("ia_a", data["iabc_a"][:, 0]), ("ib_a", data["iabc_a"][:, 1]), ("ic_a", data["iabc_a"][:, 2]),
        ("vpos_v", data["vpos_v"]), ("vneg_v", data["vneg_v"]), ("vbus_v", data["vpos_v"] + data["vneg_v"]),
        ("midpoint_error_v", data["vpos_v"] - data["vneg_v"]), ("adc_va_counts", data["raw_vabc"][:, 0]), ("adc_vb_counts", data["raw_vabc"][:, 1]),
        ("adc_vc_counts", data["raw_vabc"][:, 2]), ("adc_ia_counts", data["raw_iabc"][:, 0]), ("adc_ib_counts", data["raw_iabc"][:, 1]),
        ("adc_ic_counts", data["raw_iabc"][:, 2]), ("adc_vpos_counts", data["raw_vpos"]), ("adc_vneg_counts", data["raw_vneg"]),
        ("dplus_a", data["dplus"][:, 0]), ("dzero_a", data["dzero"][:, 0]), ("dminus_a", data["dminus"][:, 0]),
        ("line_power_w", data["line_power_w"]), ("r_loss_w", data["r_loss_w"]), ("stored_energy_j", data["stored_energy_j"]))]
    for key, value in zip(("a_level", "b_level", "c_level"), levels.T):
        signals.append(Signal(commands, key, tl, value))
    return write_archive(path, Case(f"tida-01606-{scenario}", "TIDA-01606 independent averaged TNPC AFE", (control, commands)), signals)


def assess(data: dict) -> tuple[dict, list[dict]]:
    t, vpos, vneg, iabc = data["time_s"], data["vpos_v"], data["vneg_v"], data["iabc_a"]
    steady = t > 0.12
    bus = vpos + vneg
    power = data["line_power_w"]
    corr = [float(np.corrcoef(data["vabc_v"][steady, n], iabc[steady, n])[0, 1]) for n in range(3)]
    tl, levels = level_commands(data)
    energy = data["stored_energy_j"]
    duration = float(t[steady][-1] - t[steady][0])
    net_input_w = float(np.mean(power[steady] - data["load_w"][steady] - data["r_loss_w"][steady]))
    storage_rate_w = float((energy[steady][-1] - energy[steady][0]) / duration)
    energy_residual_w = net_input_w - storage_rate_w
    energy_normalized = abs(energy_residual_w) / max(1.0, float(np.mean(np.abs(power[steady]))))
    level_coverage = [set(np.unique(levels[:, phase]).tolist()) == {-1, 0, 1} for phase in range(3)]
    metrics = {"final_vbus_mean_v": float(np.mean(bus[steady])), "final_vbus_p2p_v": float(np.ptp(bus[steady])),
               "midpoint_initial_abs_v": float(abs(vpos[0] - vneg[0])), "midpoint_final_abs_mean_v": float(abs(np.mean(vpos[steady] - vneg[steady]))),
               "input_power_mean_w": float(np.mean(power[steady])), "peak_phase_current_a": float(np.max(np.abs(iabc))),
               "energy_net_input_w": net_input_w, "energy_storage_rate_w": storage_rate_w,
               "energy_residual_w": energy_residual_w, "energy_residual_normalized": energy_normalized,
               "phase_current_voltage_correlation": corr, "sample_rate_hz": FS, "voltage_loop_rate_hz": F_VOLTAGE, "adc_bits": 12}
    checks = [
        {"name": "finite_state", "passed": bool(data["valid"]) and bool(np.isfinite(bus).all()), "reason": data["invalid_reason"]},
        {"name": "bus_regulation", "passed": abs(metrics["final_vbus_mean_v"] - VBUS_REF) <= 20.0, "limit_v": 20.0},
        {"name": "midpoint_balance", "passed": metrics["midpoint_final_abs_mean_v"] <= 10.0, "limit_v": 10.0},
        {"name": "input_power", "passed": 4000.0 <= metrics["input_power_mean_w"] <= 6000.0, "range_w": [4000.0, 6000.0]},
        {"name": "current_alignment", "passed": min(corr) >= 0.90, "limit": 0.90},
        {"name": "adc_code_not_clipped_steady", "passed": bool(np.all(data["raw_vabc"][steady] > 0)) and bool(np.all(data["raw_vabc"][steady] < ADC_MAX)) and bool(np.all(data["raw_iabc"][steady] > 0)) and bool(np.all(data["raw_iabc"][steady] < ADC_MAX))},
        {"name": "energy_closure", "passed": energy_normalized <= 0.01, "limit_normalized": 0.01},
        {"name": "three_level_duty_partition", "passed": bool(np.allclose(data["dplus"] + data["dzero"] + data["dminus"], 1.0)) and bool(np.all(data["dplus"] >= 0)) and bool(np.all(data["dminus"] >= 0)), "samples": int(len(tl))},
        {"name": "full_line_cycle_level_coverage", "passed": all(level_coverage), "per_phase": level_coverage, "samples": int(len(tl))},
    ]
    return metrics, checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("nominal", "midpoint_rebalance"))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    data = simulate(args.scenario)
    metrics, checks = assess(data)
    path = write_wfs((args.out_dir / f"{args.scenario}.wfs").resolve(), args.scenario, data)
    passed = all(item["passed"] for item in checks)
    print(json.dumps({"status": "PASS" if passed else "FAIL", "wfs_path": str(path), "metrics": metrics, "checks": checks}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
