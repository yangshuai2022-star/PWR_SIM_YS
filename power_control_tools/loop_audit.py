"""Loop engineering audits distilled from LLC_TOOLS for SIM_YS closed-loop verification.

Provides:
  - Phase & delay budget attribution across ADC, ISR compute, PWM update, and ZOH;
  - Magnitude-only ADC headroom & saturation checks;
  - Sampling-ratio (fs / fc) and actuator headroom checks;
  - Switching-FRA vs analytic small-signal plant correlation metrics.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np
from numpy.typing import NDArray

from power_control_tools.fra.analysis import magnitude_phase


@dataclass(frozen=True)
class TimingBudget:
    """Explicit delay ownership across a digital-power control chain."""

    sample_rate_hz: float
    adc_acq_s: float = 0.0
    adc_conv_s: float = 0.0
    isr_exec_delay_s: float = 0.0
    pwm_zero_wait_s: float = 0.0
    include_zoh: bool = True

    @property
    def sample_period_s(self) -> float:
        return 1.0 / max(float(self.sample_rate_hz), 1.0)

    @property
    def zoh_half_sample_s(self) -> float:
        return 0.5 * self.sample_period_s if self.include_zoh else 0.0

    @property
    def pure_delay_s(self) -> float:
        return (
            float(self.adc_acq_s)
            + float(self.adc_conv_s)
            + float(self.isr_exec_delay_s)
            + float(self.pwm_zero_wait_s)
        )

    @property
    def total_effective_delay_s(self) -> float:
        return self.pure_delay_s + self.zoh_half_sample_s


@dataclass(frozen=True)
class PhaseBudgetEntry:
    name: str
    delay_s: float | None
    phase_deg: float
    share_of_delay_lag_pct: float | None = None


@dataclass(frozen=True)
class PhaseBudgetResult:
    frequency_hz: float
    entries: tuple[PhaseBudgetEntry, ...]
    total_delay_lag_deg: float
    dominant_delay_source: str
    estimated_phase_margin_deg: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "frequency_hz": self.frequency_hz,
            "total_delay_lag_deg": self.total_delay_lag_deg,
            "dominant_delay_source": self.dominant_delay_source,
            "estimated_phase_margin_deg": self.estimated_phase_margin_deg,
            "entries": [
                {
                    "name": e.name,
                    "delay_s": e.delay_s,
                    "phase_deg": e.phase_deg,
                    "share_of_delay_lag_pct": e.share_of_delay_lag_pct,
                }
                for e in self.entries
            ],
        }


def compute_phase_budget(
    *,
    frequency_hz: float,
    timing: TimingBudget,
    plant_phase_deg: float | None = None,
    controller_phase_deg: float | None = None,
) -> PhaseBudgetResult:
    """Attribute digital-loop phase lag at `frequency_hz` across each delay owner."""
    if not math.isfinite(frequency_hz) or frequency_hz <= 0.0:
        raise ValueError("frequency_hz must be finite and positive")

    delay_items = [
        ("adc_acq", float(timing.adc_acq_s)),
        ("adc_conv", float(timing.adc_conv_s)),
        ("isr_exec_delay", float(timing.isr_exec_delay_s)),
        ("pwm_zero_wait", float(timing.pwm_zero_wait_s)),
        ("zoh_half_sample", float(timing.zoh_half_sample_s)),
    ]
    total_delay_s = sum(d for _, d in delay_items)
    total_lag_deg = -360.0 * frequency_hz * total_delay_s

    entries: list[PhaseBudgetEntry] = []
    if plant_phase_deg is not None:
        entries.append(PhaseBudgetEntry("plant", None, float(plant_phase_deg), None))
    if controller_phase_deg is not None:
        entries.append(PhaseBudgetEntry("controller", None, float(controller_phase_deg), None))

    dominant_name = "none"
    dominant_delay = -1.0
    for name, d_s in delay_items:
        lag_deg = -360.0 * frequency_hz * d_s
        share = (100.0 * d_s / total_delay_s) if total_delay_s > 0.0 else 0.0
        entries.append(PhaseBudgetEntry(name, d_s, lag_deg, share))
        if d_s > dominant_delay:
            dominant_delay = d_s
            dominant_name = name

    est_pm: float | None = None
    if plant_phase_deg is not None and controller_phase_deg is not None:
        est_pm = 180.0 + float(plant_phase_deg) + float(controller_phase_deg) + total_lag_deg

    return PhaseBudgetResult(
        frequency_hz=float(frequency_hz),
        entries=tuple(entries),
        total_delay_lag_deg=total_lag_deg,
        dominant_delay_source=dominant_name,
        estimated_phase_margin_deg=est_pm,
    )


@dataclass(frozen=True)
class ADCMagnitudeCheck:
    name: str
    expected_peak: float
    input_voltage_v: float
    reference_voltage_v: float
    engineering_full_scale: float
    utilization_pct: float
    within_range: bool
    basis: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "expected_peak": self.expected_peak,
            "input_voltage_v": self.input_voltage_v,
            "reference_voltage_v": self.reference_voltage_v,
            "engineering_full_scale": self.engineering_full_scale,
            "utilization_pct": self.utilization_pct,
            "within_range": self.within_range,
            "basis": self.basis,
        }


def assess_adc_magnitude(
    name: str,
    peak: float,
    raw_gain: float,
    vref_v: float,
    basis: str = "operating_peak",
    *,
    max_utilization: float = 0.95,
) -> ADCMagnitudeCheck:
    """Magnitude-only ADC headroom check for operating peak vs ADC full-scale."""
    if not all(math.isfinite(v) for v in (peak, raw_gain, vref_v)):
        raise ValueError("ADC range inputs must be finite")
    if peak < 0.0 or raw_gain <= 0.0 or vref_v <= 0.0:
        raise ValueError("ADC range requires nonnegative peak and positive gain/reference")
    voltage = peak * raw_gain
    full_scale = vref_v / raw_gain
    util = voltage / vref_v
    return ADCMagnitudeCheck(
        name=name,
        expected_peak=float(peak),
        input_voltage_v=float(voltage),
        reference_voltage_v=float(vref_v),
        engineering_full_scale=float(full_scale),
        utilization_pct=float(100.0 * util),
        within_range=bool(util < max_utilization),
        basis=basis,
    )


def boost_input_current_peak_bound(
    *,
    output_power_w: float,
    efficiency: float,
    minimum_vin_rms_v: float,
    bus_voltage_v: float,
    inductance_h: float,
    switching_frequency_hz: float,
) -> float:
    """Conservative CCM boost/PFC sine peak + half worst-case switching ripple."""
    return (
        math.sqrt(2.0) * output_power_w / (efficiency * minimum_vin_rms_v)
        + bus_voltage_v / (8.0 * inductance_h * switching_frequency_hz)
    )


@dataclass(frozen=True)
class SamplingRatioResult:
    sample_rate_hz: float
    crossover_hz: float
    ratio: float
    min_recommended_ratio: float
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "sample_rate_hz": self.sample_rate_hz,
            "crossover_hz": self.crossover_hz,
            "ratio": self.ratio,
            "min_recommended_ratio": self.min_recommended_ratio,
            "status": self.status,
        }


def assess_sampling_ratio(
    sample_rate_hz: float,
    crossover_hz: float,
    *,
    min_recommended_ratio: float = 10.0,
) -> SamplingRatioResult:
    if sample_rate_hz <= 0.0 or crossover_hz <= 0.0:
        raise ValueError("sample_rate_hz and crossover_hz must be positive")
    ratio = float(sample_rate_hz) / float(crossover_hz)
    if ratio >= min_recommended_ratio:
        status = "PASS"
    elif ratio >= 6.0:
        status = "WARN"
    else:
        status = "FAIL"
    return SamplingRatioResult(
        sample_rate_hz=float(sample_rate_hz),
        crossover_hz=float(crossover_hz),
        ratio=ratio,
        min_recommended_ratio=float(min_recommended_ratio),
        status=status,
    )


@dataclass(frozen=True)
class PlantCorrelationResult:
    points_compared: int
    f_min_hz: float
    f_max_hz: float
    max_mag_err_db: float
    rms_mag_err_db: float
    max_phase_err_deg: float
    rms_phase_err_deg: float
    correlated: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "points_compared": self.points_compared,
            "f_min_hz": self.f_min_hz,
            "f_max_hz": self.f_max_hz,
            "max_mag_err_db": self.max_mag_err_db,
            "rms_mag_err_db": self.rms_mag_err_db,
            "max_phase_err_deg": self.max_phase_err_deg,
            "rms_phase_err_deg": self.rms_phase_err_deg,
            "correlated": self.correlated,
        }


def correlate_plant_responses(
    frequency_hz: NDArray[np.float64] | np.ndarray,
    h_switching: NDArray[np.complex128] | np.ndarray,
    h_analytic: NDArray[np.complex128] | np.ndarray,
    *,
    f_min_hz: float | None = None,
    f_max_hz: float | None = None,
    max_mag_tol_db: float = 2.5,
    max_phase_tol_deg: float = 15.0,
) -> PlantCorrelationResult:
    """Quantify agreement between switching Virtual FRA / POP-AC and analytic small-signal plant."""
    f = np.asarray(frequency_hz, dtype=float).reshape(-1)
    hs = np.asarray(h_switching, dtype=complex).reshape(-1)
    ha = np.asarray(h_analytic, dtype=complex).reshape(-1)
    if not (len(f) == len(hs) == len(ha)) or len(f) == 0:
        raise ValueError("frequency_hz, h_switching, and h_analytic must have equal non-zero length")

    mask = np.isfinite(f) & np.isfinite(hs.real) & np.isfinite(hs.imag) & np.isfinite(ha.real) & np.isfinite(ha.imag)
    if f_min_hz is not None:
        mask &= f >= float(f_min_hz)
    if f_max_hz is not None:
        mask &= f <= float(f_max_hz)
    if not np.any(mask):
        raise ValueError("No valid frequency points in requested correlation band")

    f_sel = f[mask]
    mag_s, ph_s = magnitude_phase(hs[mask])
    mag_a, ph_a = magnitude_phase(ha[mask])

    mag_err = np.abs(mag_s - mag_a)
    # Minimal wrapped angular error in [-180, 180]
    ph_diff = (ph_s - ph_a + 180.0) % 360.0 - 180.0
    ph_err = np.abs(ph_diff)

    max_mag = float(np.max(mag_err))
    rms_mag = float(np.sqrt(np.mean(mag_err ** 2)))
    max_ph = float(np.max(ph_err))
    rms_ph = float(np.sqrt(np.mean(ph_err ** 2)))

    return PlantCorrelationResult(
        points_compared=int(len(f_sel)),
        f_min_hz=float(np.min(f_sel)),
        f_max_hz=float(np.max(f_sel)),
        max_mag_err_db=max_mag,
        rms_mag_err_db=rms_mag,
        max_phase_err_deg=max_ph,
        rms_phase_err_deg=rms_ph,
        correlated=bool(max_mag <= max_mag_tol_db and max_ph <= max_phase_tol_deg),
    )
