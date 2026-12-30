#!/usr/bin/env python3
"""End-to-End Closed-Loop Auto-Tuning Orchestrator for SIM_YS.

Pipeline (Phase 1):
  1. Load switching-level plant frequency response (Virtual FRA CSV / POP-AC / array).
  2. Synthesize digital compensator (PI / PIF / 2P2Z / 3P3Z) via `auto_design_controller`.
  3. Run engineering loop audits (phase/delay budget, sampling ratio, ADC headroom,
     optional analytic-vs-switching plant correlation).
  4. Verify C99 float32 filter accuracy & compile a standalone C99 `SimControllerVTable`
     SIL plugin (`--ctrl-plugin`).
  5. Feed the compiled plugin back into `SIM_YS` (`mna_netlist_runner`) to execute a
     full switching-level MNA + load-step simulation.
  6. Analyze the resulting `.wfs` waveform (`analyze_wfs.py`) and emit a PASS/FAIL
     verification report (`autotune_report.json`).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Any

import numpy as np

SIM_YS_ROOT = Path(__file__).resolve().parent.parent
if str(SIM_YS_ROOT) not in sys.path:
    sys.path.insert(0, str(SIM_YS_ROOT))

from power_control_tools import (
    ADCMagnitudeCheck,
    ControllerKind,
    DigitalTransferFunction,
    DiscretizationMethod,
    FRAMeasurementKind,
    FRASourceFormat,
    PlantCorrelationResult,
    TimingBudget,
    analyze_loop_response,
    assess_adc_magnitude,
    assess_sampling_ratio,
    auto_design_controller,
    compile_sil_plugin,
    compute_phase_budget,
    correlate_plant_responses,
    deembed_controller,
    digital_frequency_response,
    export_c99_filter,
    fit_rational_frequency_response,
    link_plant_model_with_controller,
    load_fra_file,
    magnitude_phase,
    verify_c99_filter,
)
from tools.analyze_wfs import analyze_wfs


@dataclass(frozen=True)
class AutotuneResult:
    passed: bool
    achieved_crossover_hz: float | None
    achieved_phase_margin_deg: float | None
    gain_margin_db: float | None
    plugin_c_path: Path
    plugin_lib_path: Path
    wfs_path: Path | None
    report_path: Path
    report: dict[str, Any]


def _serialize_complex_list(arr: np.ndarray) -> list[dict[str, float]]:
    out = []
    for v in np.asarray(arr, dtype=complex).reshape(-1):
        out.append({"real": float(v.real), "imag": float(v.imag), "freq_hz": float(abs(v) / (2.0 * math.pi))})
    return out


def run_fra_redesign_pipeline(
    *,
    frequency_hz: np.ndarray,
    fra_response: np.ndarray,
    out_dir: Path,
    measurement_kind: FRAMeasurementKind | str = FRAMeasurementKind.PLANT,
    old_controller: DigitalTransferFunction | None = None,
    sample_rate_hz: float | None = None,
    netlist_path: Path | None = None,
    controller_kinds: tuple[ControllerKind | str, ...] = (ControllerKind.TWO_P_TWO_Z, ControllerKind.THREE_P_THREE_Z),
    target_crossover_hz: float = 5000.0,
    target_phase_margin_deg: float = 55.0,
    min_gain_margin_db: float = 6.0,
    max_ms: float = 2.0,
    fit_max_poles: int = 3,
    fit_delay: bool = True,
    plugin_name: str = "redesigned_ctrl",
    timing: TimingBudget | None = None,
    u_min: float = 0.02,
    u_max: float = 0.90,
    ref_v: float = 12.0,
    adc_full_scale_v: float = 24.0,
    softstart_s: float = 0.002,
    t_stop_s: float | None = None,
    vout_channel: str = "vout_v",
    gate_pair: tuple[str, str] = ("pwm_h", "pwm_l"),
    use_float32: bool = True,
) -> AutotuneResult:
    """Full 6-stage FRA-to-Firmware Closed-Loop Redesign Pipeline:

    1. Optional De-embed (`complete_loop` FRA + `old_controller` -> equivalent plant `Gp(jw)`),
       recording baseline old-loop PM/GM/fc;
    2. Rational Plant Identification `Gp(s) = N(s)/D(s) * exp(-s*tau)` from FRA points;
    3. Multi-structure Auto-Design (2P2Z / 3P3Z / PIF / PI) selecting best accepted candidate;
    4. Loop-Link & Step Prediction on identified `Gp(s) x C_new(z)` (predicted PM/GM/overshoot/settle);
    5. C99 float32 verification + `SimControllerVTable` plugin codegen & compilation;
    6. Optional SIM_YS MNA switching closed-loop cross-verification (`mna_netlist_runner --ctrl-plugin`).
    """
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    kind_enum = FRAMeasurementKind(measurement_kind)

    # Extract defaults from netlist if provided
    run_t_stop = t_stop_s
    if netlist_path is not None:
        netlist_path = Path(netlist_path).resolve()
        nl = json.loads(netlist_path.read_text(encoding="utf-8"))
        dsp = nl.get("dsp_bindings", {})
        ctrl_cfg = nl.get("control", {})
        sim_cfg = nl.get("simulation", {})
        clk_hz = float(dsp.get("clock_hz", 200e6))
        mod0 = (dsp.get("modulators") or [{}])[0]
        max_cnt = float(mod0.get("max_pwm_count", 1000))
        cmode = str(mod0.get("count_mode", "up_down"))
        if sample_rate_hz is None:
            sample_rate_hz = clk_hz / (2.0 * max_cnt if cmode == "up_down" else max_cnt)
        u_min = float(mod0.get("min_duty", u_min))
        u_max = float(mod0.get("max_duty", u_max))
        adc0 = (dsp.get("adc") or [{}])[0]
        adc_full_scale_v = float(adc0.get("phys_span", adc_full_scale_v))
        ref_v = float(ctrl_cfg.get("ref_v", ref_v))
        softstart_s = float(ctrl_cfg.get("softstart_s", softstart_s))
        if run_t_stop is None:
            run_t_stop = float(sim_cfg.get("t_stop_s", 0.010))
        if timing is None:
            timing = TimingBudget(
                sample_rate_hz=float(sample_rate_hz),
                adc_acq_s=float(adc0.get("acq_time_s", 1e-7)),
                adc_conv_s=float(adc0.get("conv_delay_s", 3e-7)),
                isr_exec_delay_s=float(ctrl_cfg.get("exec_delay_s", 5e-6)),
                pwm_zero_wait_s=0.5 / float(sample_rate_hz),
                include_zoh=True,
            )

    if sample_rate_hz is None:
        if old_controller is not None:
            sample_rate_hz = float(old_controller.sample_rate_hz)
        else:
            sample_rate_hz = 100_000.0
    if timing is None:
        timing = TimingBudget(
            sample_rate_hz=float(sample_rate_hz),
            isr_exec_delay_s=5e-6,
            pwm_zero_wait_s=0.5 / float(sample_rate_hz),
            include_zoh=True,
        )

    freq = np.asarray(frequency_hz, dtype=float).reshape(-1)
    raw_resp = np.asarray(fra_response, dtype=complex).reshape(-1)

    # Stage 1: De-embed old controller if input is a complete closed-loop FRA
    old_loop_summary: dict[str, Any] | None = None
    if kind_enum == FRAMeasurementKind.COMPLETE_LOOP:
        if old_controller is None:
            raise ValueError("measurement_kind='complete_loop' requires old_controller for de-embedding")
        old_stab = analyze_loop_response(freq, raw_resp)
        c_old_fr = digital_frequency_response(old_controller, freq)
        de = deembed_controller(raw_resp, c_old_fr)
        plant_fr = np.asarray(de.equivalent_plant, dtype=complex).reshape(-1)
        old_loop_summary = {
            "old_controller_name": old_controller.name,
            "crossover_hz": old_stab.main_crossover_hz,
            "phase_margin_deg": old_stab.phase_margin_deg,
            "gain_margin_db": old_stab.gain_margin_db,
            "recomposition_max_mag_err_db": float(de.magnitude_error_db_max),
            "recomposition_max_phase_err_deg": float(de.phase_error_deg_max),
        }
    else:
        plant_fr = raw_resp

    # Stage 2: Rational Plant Identification Gp(s) = N(s)/D(s) * exp(-s*tau)
    fit_res = fit_rational_frequency_response(
        freq,
        plant_fr,
        max_poles=fit_max_poles,
        min_poles=1,
        focus_hz=target_crossover_hz,
        fit_delay=fit_delay,
        fit_target="Equivalent Plant",
    )
    fit_corr = correlate_plant_responses(
        freq,
        plant_fr,
        fit_res.fitted_response,
        f_min_hz=float(freq[0]),
        f_max_hz=min(float(freq[-1]), 0.25 * float(sample_rate_hz)),
    )
    plant_id_summary = {
        "selected_order": int(fit_res.selected_order),
        "delay_s": float(fit_res.model.delay_s),
        "real_poles_hz": [float(v) for v in fit_res.model.real_pole_hz],
        "complex_pole_pairs": [
            {"fn_hz": float(fn), "damping": float(zeta)}
            for fn, zeta in fit_res.model.complex_pole_pairs
        ],
        "poles": _serialize_complex_list(fit_res.model.poles_rad_s),
        "rms_mag_err_db": float(fit_res.metrics.magnitude_rms_db),
        "rms_phase_err_deg": float(fit_res.metrics.phase_rms_deg),
        "confidence": str(fit_res.metrics.confidence),
        "correlation_with_fra": fit_corr.as_dict(),
    }

    # Stage 3: Multi-structure Auto-Design (select best accepted candidate)
    design_attempts: list[dict[str, Any]] = []
    best_design = None
    for ck in controller_kinds:
        d_res = auto_design_controller(
            freq,
            plant_fr,
            controller_kind=ck,
            sample_rate_hz=float(sample_rate_hz),
            discretization_method=DiscretizationMethod.TUSTIN,
            target_crossover_hz=target_crossover_hz,
            target_phase_margin_deg=target_phase_margin_deg,
            min_gain_margin_db=min_gain_margin_db,
            max_ms=max_ms,
        )
        sel = d_res.selected
        design_attempts.append({
            "kind": ControllerKind(ck).value,
            "accepted": bool(sel.accepted) if sel else False,
            "achieved_crossover_hz": None if not sel else sel.achieved_crossover_hz,
            "achieved_phase_margin_deg": None if not sel else sel.achieved_phase_margin_deg,
            "gain_margin_db": None if not sel else sel.gain_margin_db,
            "score": None if not sel else sel.score,
        })
        if sel is not None:
            if best_design is None:
                best_design = d_res
            elif sel.accepted and not best_design.selected.accepted:
                best_design = d_res
            elif sel.accepted == best_design.selected.accepted and (
                (sel.achieved_crossover_hz or 0.0) > (best_design.selected.achieved_crossover_hz or 0.0)
            ):
                best_design = d_res

    if best_design is None or best_design.selected is None:
        raise RuntimeError("Auto-design failed across all requested controller structures")

    cand = best_design.selected
    digital = cand.controller
    fc_achieved = float(cand.achieved_crossover_hz or target_crossover_hz)

    # Stage 4: Link identified Gp(s) with new controller C_new(z) & predict closed-loop step
    link_res = link_plant_model_with_controller(
        fit_res.model,
        digital,
        f_min_hz=float(freq[0]),
        f_max_hz=min(float(freq[-1]), 0.45 * float(sample_rate_hz)),
        include_step=True,
        fit_confidence=str(fit_res.metrics.confidence),
    )
    step_pred_summary: dict[str, Any] = {
        "predicted_crossover_hz": link_res.metrics.main_crossover_hz,
        "predicted_phase_margin_deg": link_res.metrics.phase_margin_deg,
        "predicted_gain_margin_db": link_res.metrics.gain_margin_db,
        "step_status": link_res.step_status,
        "step_note": link_res.step_note,
    }
    if link_res.step is not None:
        step_pred_summary.update({
            "step_stable": bool(link_res.step.stable),
            "step_overshoot_pct": float(link_res.step.overshoot_percent),
            "step_rise_time_s": link_res.step.rise_time_s,
            "step_settling_time_s": link_res.step.settling_time_s,
            "step_final_value": float(link_res.step.final_value),
        })

    # Engineering audits
    plant_ph = _interp_phase_deg(freq, plant_fr, fc_achieved)
    ctrl_resp_fc = digital_frequency_response(digital, np.asarray([fc_achieved], dtype=float))[0]
    ctrl_ph = math.degrees(math.atan2(ctrl_resp_fc.imag, ctrl_resp_fc.real))
    phase_budget = compute_phase_budget(
        frequency_hz=fc_achieved,
        timing=timing,
        plant_phase_deg=plant_ph,
        controller_phase_deg=ctrl_ph,
    )
    sampling_ratio = assess_sampling_ratio(float(sample_rate_hz), fc_achieved)
    adc_check = assess_adc_magnitude(
        name="vout_adc",
        peak=ref_v * 1.15,
        raw_gain=1.0,
        vref_v=adc_full_scale_v,
        basis="1.15x_nominal_vref",
    )

    # Stage 5: C99 export, numerical verification & SimControllerVTable plugin compilation
    c99_exp = export_c99_filter(digital, out_dir, prefix=plugin_name.upper())
    c99_ver = verify_c99_filter(digital, c99_exp)
    plugin = compile_sil_plugin(
        digital,
        out_dir=out_dir,
        sim_ys_root=SIM_YS_ROOT,
        plugin_name=plugin_name,
        u_min=u_min,
        u_max=u_max,
        default_vref=ref_v,
        softstart_s=softstart_s,
        use_float32=use_float32,
    )

    # Stage 6: Optional SIM_YS MNA switching closed-loop cross-verification
    mna_summary: dict[str, Any] | None = None
    wfs_path: Path | None = None
    mna_passed = True
    if netlist_path is not None:
        runner_bin = SIM_YS_ROOT / "build_cmake" / "bin" / "mna_netlist_runner"
        if not runner_bin.exists():
            raise FileNotFoundError(f"mna_netlist_runner not found at {runner_bin}")
        wfs_path = out_dir / f"{plugin_name}_closed_loop.wfs"
        t_stop_val = float(run_t_stop if run_t_stop is not None else 0.010)
        steady_start = 0.70 * t_stop_val
        steady_stop = 0.98 * t_stop_val
        sim_res = subprocess.run(
            [
                str(runner_bin),
                "--netlist", str(netlist_path),
                "--ctrl-plugin", str(plugin.lib_path),
                "--t-stop", f"{t_stop_val:.6g}",
                "--steady-start", f"{steady_start:.6g}",
                "--steady-stop", f"{steady_stop:.6g}",
                "--wfs-out", str(wfs_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if sim_res.returncode != 0 or not wfs_path.exists():
            raise RuntimeError(f"MNA verification failed (rc={sim_res.returncode}):\n{sim_res.stderr}")
        wfs_report = analyze_wfs(wfs_path, t_start=steady_start, t_stop=steady_stop, gate_pairs=[gate_pair])
        gp = (wfs_report.get("gate_pairs") or [{}])[0]
        vout_stats = wfs_report.get("channels", {}).get(vout_channel, {})
        shoot_through = int(gp.get("shoot_through_samples", -1))
        vout_mean = float(vout_stats.get("window_mean", float("nan")))
        vout_pp = float(vout_stats.get("window_p2p", float("nan")))
        vout_err_pct = abs(vout_mean - ref_v) / max(abs(ref_v), 1e-9) * 100.0
        mna_passed = (
            (shoot_through == 0)
            and math.isfinite(vout_mean)
            and (vout_err_pct <= 2.0)
            and (vout_pp <= 0.05 * ref_v)
        )
        mna_summary = {
            "plugin_c": str(plugin.c_path),
            "plugin_lib": str(plugin.lib_path),
            "wfs_path": str(wfs_path),
            "vout_ref_v": ref_v,
            "vout_steady_mean_v": vout_mean,
            "vout_steady_err_pct": vout_err_pct,
            "vout_steady_p2p_v": vout_pp,
            "shoot_through_samples": shoot_through,
            "measured_fsw_hz": gp.get("switching_freq_hz"),
            "measured_duty_h": gp.get("duty_h_mean"),
        }

    step_ok = True if (link_res.step is None) else bool(link_res.step.stable)
    passed = (
        bool(cand.accepted)
        and bool(c99_ver.passed if c99_ver.available else True)
        and bool(adc_check.within_range)
        and (sampling_ratio.status != "FAIL")
        and step_ok
        and mna_passed
    )

    report: dict[str, Any] = {
        "schema": "sim_ys.fra_redesign_report.v1",
        "passed": passed,
        "measurement_kind": kind_enum.value,
        "sample_rate_hz": float(sample_rate_hz),
        "old_loop": old_loop_summary,
        "identified_plant": plant_id_summary,
        "design": {
            "selected_kind": cand.controller_kind.value,
            "attempts": design_attempts,
            "achieved_crossover_hz": cand.achieved_crossover_hz,
            "achieved_phase_margin_deg": cand.achieved_phase_margin_deg,
            "gain_margin_db": cand.gain_margin_db,
            "ms": cand.ms,
            "mt": cand.mt,
            "parameters": cand.parameters,
            "sos": np.asarray(digital.normalized().sos, dtype=float).tolist(),
        },
        "predicted_closed_loop": step_pred_summary,
        "audits": {
            "phase_budget": phase_budget.as_dict(),
            "sampling_ratio": sampling_ratio.as_dict(),
            "adc_headroom": adc_check.as_dict(),
            "c99_verification": {
                "status": c99_ver.status,
                "impulse_max_abs_error": c99_ver.impulse_max_abs_error,
                "step_max_abs_error": c99_ver.step_max_abs_error,
            },
        },
        "closed_loop_mna": mna_summary,
    }
    report_path = out_dir / f"{plugin_name}_redesign_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    return AutotuneResult(
        passed=passed,
        achieved_crossover_hz=cand.achieved_crossover_hz,
        achieved_phase_margin_deg=cand.achieved_phase_margin_deg,
        gain_margin_db=cand.gain_margin_db,
        plugin_c_path=plugin.c_path,
        plugin_lib_path=plugin.lib_path,
        wfs_path=wfs_path,
        report_path=report_path,
        report=report,
    )


def _interp_phase_deg(freq_hz: np.ndarray, resp: np.ndarray, fc_hz: float) -> float:
    _, ph = magnitude_phase(resp)
    idx = int(np.searchsorted(freq_hz, fc_hz) - 1)
    idx = max(0, min(idx, len(freq_hz) - 2))
    x0, x1 = math.log10(freq_hz[idx]), math.log10(freq_hz[idx + 1])
    t = 0.0 if x1 == x0 else (math.log10(fc_hz) - x0) / (x1 - x0)
    return float(ph[idx] + t * (ph[idx + 1] - ph[idx]))


def run_autotune_closed_loop(
    *,
    frequency_hz: np.ndarray,
    plant_response: np.ndarray,
    netlist_path: Path,
    out_dir: Path,
    controller_kind: ControllerKind | str = ControllerKind.TWO_P_TWO_Z,
    target_crossover_hz: float = 5000.0,
    target_phase_margin_deg: float = 55.0,
    min_gain_margin_db: float = 6.0,
    max_ms: float = 2.0,
    plugin_name: str = "autotuned_ctrl",
    analytic_plant: np.ndarray | None = None,
    t_stop_s: float | None = None,
    vout_channel: str = "vout_v",
    gate_pair: tuple[str, str] = ("pwm_h", "pwm_l"),
    use_float32: bool = True,
) -> AutotuneResult:
    """Execute full Virtual-FRA -> Auto-Design -> C99 SIL Plugin -> MNA Closed-Loop verification."""
    netlist_path = Path(netlist_path).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    netlist = json.loads(netlist_path.read_text(encoding="utf-8"))
    dsp = netlist.get("dsp_bindings", {})
    ctrl_cfg = netlist.get("control", {})
    sim_cfg = netlist.get("simulation", {})

    clk_hz = float(dsp.get("clock_hz", 200e6))
    mod0 = (dsp.get("modulators") or [{}])[0]
    max_cnt = float(mod0.get("max_pwm_count", 1000))
    count_mode = str(mod0.get("count_mode", "up_down"))
    f_sw_hz = clk_hz / (2.0 * max_cnt if count_mode == "up_down" else max_cnt)
    u_min = float(mod0.get("min_duty", 0.02))
    u_max = float(mod0.get("max_duty", 0.90))

    adc0 = (dsp.get("adc") or [{}])[0]
    adc_acq_s = float(adc0.get("acq_time_s", 1e-7))
    adc_conv_s = float(adc0.get("conv_delay_s", 3e-7))
    phys_span = float(adc0.get("phys_span", 24.0))

    ref_v = float(ctrl_cfg.get("ref_v", 12.0))
    softstart_s = float(ctrl_cfg.get("softstart_s", 0.002))
    exec_delay_s = float(ctrl_cfg.get("exec_delay_s", 5e-6))
    run_t_stop = float(t_stop_s if t_stop_s is not None else sim_cfg.get("t_stop_s", 0.010))

    # 1. Synthesize digital compensator from switching plant frequency response
    freq = np.asarray(frequency_hz, dtype=float).reshape(-1)
    plant = np.asarray(plant_response, dtype=complex).reshape(-1)
    design = auto_design_controller(
        freq,
        plant,
        controller_kind=controller_kind,
        sample_rate_hz=f_sw_hz,
        discretization_method=DiscretizationMethod.TUSTIN,
        target_crossover_hz=target_crossover_hz,
        target_phase_margin_deg=target_phase_margin_deg,
        min_gain_margin_db=min_gain_margin_db,
        max_ms=max_ms,
    )
    if design.selected is None:
        raise RuntimeError(f"Auto-design failed to synthesize controller: {design.message}")

    cand = design.selected
    digital = cand.controller
    fc_achieved = float(cand.achieved_crossover_hz or target_crossover_hz)

    # 2. Engineering Loop Audits (Phase budget, sampling ratio, ADC headroom, correlation)
    timing = TimingBudget(
        sample_rate_hz=f_sw_hz,
        adc_acq_s=adc_acq_s,
        adc_conv_s=adc_conv_s,
        isr_exec_delay_s=exec_delay_s,
        pwm_zero_wait_s=0.5 / f_sw_hz,
        include_zoh=True,
    )
    plant_ph = _interp_phase_deg(freq, plant, fc_achieved)
    ctrl_resp_fc = digital_frequency_response(digital, np.asarray([fc_achieved], dtype=float))[0]
    ctrl_ph = math.degrees(math.atan2(ctrl_resp_fc.imag, ctrl_resp_fc.real))
    phase_budget = compute_phase_budget(
        frequency_hz=fc_achieved,
        timing=timing,
        plant_phase_deg=plant_ph,
        controller_phase_deg=ctrl_ph,
    )
    sampling_ratio = assess_sampling_ratio(f_sw_hz, fc_achieved)
    adc_check: ADCMagnitudeCheck = assess_adc_magnitude(
        name="vout_adc",
        peak=ref_v * 1.15,  # allow 15% transient overshoot bound
        raw_gain=1.0,
        vref_v=phys_span,
        basis="1.15x_nominal_vref",
    )
    correlation: PlantCorrelationResult | None = None
    if analytic_plant is not None:
        correlation = correlate_plant_responses(
            freq, plant, np.asarray(analytic_plant, dtype=complex).reshape(-1),
            f_min_hz=float(freq[0]), f_max_hz=min(float(freq[-1]), 0.25 * f_sw_hz),
        )

    # 3. Export & verify C99 float32 filter fidelity, then compile SimControllerVTable plugin
    c99_exp = export_c99_filter(digital, out_dir, prefix=plugin_name.upper())
    c99_ver = verify_c99_filter(digital, c99_exp)
    plugin = compile_sil_plugin(
        digital,
        out_dir=out_dir,
        sim_ys_root=SIM_YS_ROOT,
        plugin_name=plugin_name,
        u_min=u_min,
        u_max=u_max,
        default_vref=ref_v,
        softstart_s=softstart_s,
        use_float32=use_float32,
    )

    # 4. Run SIM_YS MNA closed-loop simulation with the auto-generated C99 plugin
    runner_bin = SIM_YS_ROOT / "build_cmake" / "bin" / "mna_netlist_runner"
    if not runner_bin.exists():
        raise FileNotFoundError(f"mna_netlist_runner not found at {runner_bin}; build SIM_YS first")

    wfs_path = out_dir / f"{plugin_name}_closed_loop.wfs"
    steady_start = 0.70 * run_t_stop
    steady_stop = 0.98 * run_t_stop
    run_cmd = [
        str(runner_bin),
        "--netlist", str(netlist_path),
        "--ctrl-plugin", str(plugin.lib_path),
        "--t-stop", f"{run_t_stop:.6g}",
        "--steady-start", f"{steady_start:.6g}",
        "--steady-stop", f"{steady_stop:.6g}",
        "--wfs-out", str(wfs_path),
    ]
    sim_res = subprocess.run(run_cmd, capture_output=True, text=True, check=False)
    if sim_res.returncode != 0 or not wfs_path.exists():
        raise RuntimeError(
            f"MNA closed-loop verification failed (rc={sim_res.returncode}):\n"
            f"{sim_res.stdout}\n{sim_res.stderr}"
        )

    # 5. Headless WFS invariant analysis
    wfs_report = analyze_wfs(
        wfs_path,
        t_start=steady_start,
        t_stop=steady_stop,
        gate_pairs=[gate_pair],
    )
    gp = (wfs_report.get("gate_pairs") or [{}])[0]
    ch_map = wfs_report.get("channels", {})
    vout_stats = ch_map.get(vout_channel, {})

    shoot_through = int(gp.get("shoot_through_samples", -1))
    vout_mean = float(vout_stats.get("window_mean", float("nan")))
    vout_pp = float(vout_stats.get("window_p2p", float("nan")))
    vout_err_pct = abs(vout_mean - ref_v) / max(abs(ref_v), 1e-9) * 100.0

    passed = (
        bool(cand.accepted)
        and bool(c99_ver.passed if c99_ver.available else True)
        and bool(adc_check.within_range)
        and (sampling_ratio.status != "FAIL")
        and (shoot_through == 0)
        and math.isfinite(vout_mean)
        and (vout_err_pct <= 2.0)
        and (vout_pp <= 0.05 * ref_v)
    )

    report: dict[str, Any] = {
        "schema": "sim_ys.autotune_report.v1",
        "passed": passed,
        "netlist": str(netlist_path),
        "switching_freq_hz": f_sw_hz,
        "design": {
            "controller_kind": cand.controller_kind.value,
            "requested_crossover_hz": target_crossover_hz,
            "achieved_crossover_hz": cand.achieved_crossover_hz,
            "achieved_phase_margin_deg": cand.achieved_phase_margin_deg,
            "gain_margin_db": cand.gain_margin_db,
            "ms": cand.ms,
            "mt": cand.mt,
            "accepted": cand.accepted,
            "fallback_used": design.fallback_used,
            "parameters": cand.parameters,
            "sos": np.asarray(digital.normalized().sos, dtype=float).tolist(),
        },
        "audits": {
            "phase_budget": phase_budget.as_dict(),
            "sampling_ratio": sampling_ratio.as_dict(),
            "adc_headroom": adc_check.as_dict(),
            "plant_correlation": None if correlation is None else correlation.as_dict(),
            "c99_verification": {
                "status": c99_ver.status,
                "impulse_max_abs_error": c99_ver.impulse_max_abs_error,
                "step_max_abs_error": c99_ver.step_max_abs_error,
            },
        },
        "closed_loop_mna": {
            "plugin_c": str(plugin.c_path),
            "plugin_lib": str(plugin.lib_path),
            "wfs_path": str(wfs_path),
            "stdout": sim_res.stdout.strip(),
            "vout_ref_v": ref_v,
            "vout_steady_mean_v": vout_mean,
            "vout_steady_err_pct": vout_err_pct,
            "vout_steady_p2p_v": vout_pp,
            "shoot_through_samples": shoot_through,
            "measured_fsw_hz": gp.get("switching_freq_hz"),
            "measured_duty_h": gp.get("duty_h_mean"),
        },
    }

    report_path = out_dir / f"{plugin_name}_autotune_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    return AutotuneResult(
        passed=passed,
        achieved_crossover_hz=cand.achieved_crossover_hz,
        achieved_phase_margin_deg=cand.achieved_phase_margin_deg,
        gain_margin_db=cand.gain_margin_db,
        plugin_c_path=plugin.c_path,
        plugin_lib_path=plugin.lib_path,
        wfs_path=wfs_path,
        report_path=report_path,
        report=report,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS Virtual FRA -> Auto-Design -> C99 SIL MNA Verifier")
    parser.add_argument("--fra", required=True, help="Path to plant FRA CSV/Bode file")
    parser.add_argument("--fra-format", default="generic", choices=["generic", "bode100", "simplis"])
    parser.add_argument("--netlist", required=True, help="Path to MNA netlist JSON")
    parser.add_argument("--out-dir", required=True, help="Output directory for generated plugin, WFS, and report")
    parser.add_argument("--kind", default="2p2z", choices=["pi", "pif", "2p2z", "3p3z"])
    parser.add_argument("--fc", type=float, default=5000.0, help="Target crossover frequency (Hz)")
    parser.add_argument("--pm", type=float, default=55.0, help="Target phase margin (deg)")
    parser.add_argument("--gm", type=float, default=6.0, help="Minimum gain margin (dB)")
    parser.add_argument("--name", default="autotuned_ctrl", help="Generated plugin base name")
    parser.add_argument("--t-stop", type=float, default=None, help="Override simulation stop time (s)")
    args = parser.parse_args(argv)

    fra = load_fra_file(args.fra, FRASourceFormat(args.fra_format))
    resp = fra.complex_response() if callable(fra.complex_response) else fra.complex_response
    res = run_autotune_closed_loop(
        frequency_hz=fra.frequency_hz,
        plant_response=resp,
        netlist_path=Path(args.netlist),
        out_dir=Path(args.out_dir),
        controller_kind=args.kind,
        target_crossover_hz=args.fc,
        target_phase_margin_deg=args.pm,
        min_gain_margin_db=args.gm,
        plugin_name=args.name,
        t_stop_s=args.t_stop,
    )
    cl = res.report["closed_loop_mna"]
    pb = res.report["audits"]["phase_budget"]
    print(f"=== SIM_YS Auto-Tune Closed-Loop Verdict: {'PASS' if res.passed else 'FAIL'} ===")
    print(f"Synthesized {args.kind.upper()} : fc={res.achieved_crossover_hz:.1f} Hz, "
          f"PM={res.achieved_phase_margin_deg:.2f} deg, GM={res.gain_margin_db:.2f} dB")
    print(f"Phase Delay Budget : total={pb['total_delay_lag_deg']:.2f} deg "
          f"(dominant={pb['dominant_delay_source']})")
    print(f"MNA Closed-Loop    : Vout={cl['vout_steady_mean_v']:.4f} V (err={cl['vout_steady_err_pct']:.3f}%), "
          f"p2p={cl['vout_steady_p2p_v']:.4f} V, shoot_through={cl['shoot_through_samples']}")
    print(f"Report             : {res.report_path}")
    return 0 if res.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
