"""Grid-fault stress scenarios (PLLScenario) and worst-case engineering corner generators.

Distilled from LLC_TOOLS (`pfc_design/three_phase/pll.py` and `power_stage_design/corners.py`)
for native SIM_YS AC-DC and DC-DC regression sweeps.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np
from numpy.typing import NDArray


@dataclass(frozen=True)
class GridFaultScenario:
    """Configurable 1-phase / 3-phase grid disturbance waveform generator."""

    name: str = "nominal_50hz"
    v_rms_phase_v: float = 230.0
    freq_hz: float = 50.0
    event_t_s: float = 0.020
    duration_s: float = 0.040
    phase_jump_deg: float = 0.0
    freq_step_hz: float = 0.0
    sag_ratio: float = 1.0           # 0.7 = 30% LVRT voltage sag during event
    unbalance_neg_seq_frac: float = 0.0  # Negative-sequence amplitude fraction (3-phase)
    h5_frac: float = 0.0             # 5th harmonic amplitude fraction
    h7_frac: float = 0.0             # 7th harmonic amplitude fraction

    def _theta_and_amp(self, t: NDArray[np.float64]) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        active = (t >= self.event_t_s) & (t < self.event_t_s + self.duration_s)
        dt_ev = np.clip(t - self.event_t_s, 0.0, self.duration_s)
        theta = (
            2.0 * math.pi * self.freq_hz * t
            + 2.0 * math.pi * self.freq_step_hz * dt_ev
            + np.where(t >= self.event_t_s, math.radians(self.phase_jump_deg), 0.0)
        )
        v_pk = math.sqrt(2.0) * float(self.v_rms_phase_v)
        amp = np.where(active, v_pk * float(self.sag_ratio), v_pk)
        return theta, amp

    def eval_single_phase(self, t_s: NDArray[np.float64]) -> NDArray[np.float64]:
        t = np.asarray(t_s, dtype=float)
        theta, amp = self._theta_and_amp(t)
        return amp * (
            np.sin(theta)
            + self.h5_frac * np.sin(5.0 * theta)
            + self.h7_frac * np.sin(7.0 * theta)
        )

    def eval_three_phase(
        self, t_s: NDArray[np.float64]
    ) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
        t = np.asarray(t_s, dtype=float)
        theta, amp = self._theta_and_amp(t)
        active = (t >= self.event_t_s) & (t < self.event_t_s + self.duration_s)
        neg = np.where(active, self.unbalance_neg_seq_frac, 0.0)

        def phase_v(shift_rad: float) -> NDArray[np.float64]:
            # Positive sequence + negative sequence (opposite shift) + 5th (neg) + 7th (pos)
            return amp * (
                np.sin(theta - shift_rad)
                + neg * np.sin(theta + shift_rad)
                + self.h5_frac * np.sin(5.0 * theta + shift_rad)
                + self.h7_frac * np.sin(7.0 * theta - shift_rad)
            )

        s120 = 2.0 * math.pi / 3.0
        return phase_v(0.0), phase_v(s120), phase_v(2.0 * s120)


def standard_grid_fault_suite(v_rms_phase_v: float = 230.0, freq_hz: float = 50.0) -> list[GridFaultScenario]:
    """Return standard AC-DC/PLL qualification scenarios."""
    return [
        GridFaultScenario("nominal", v_rms_phase_v, freq_hz),
        GridFaultScenario("phase_jump_30deg", v_rms_phase_v, freq_hz, phase_jump_deg=30.0),
        GridFaultScenario("freq_step_plus_2hz", v_rms_phase_v, freq_hz, freq_step_hz=2.0),
        GridFaultScenario("lvrt_sag_30pct", v_rms_phase_v, freq_hz, sag_ratio=0.70),
        GridFaultScenario("unbalance_10pct_harmonics", v_rms_phase_v, freq_hz,
                          unbalance_neg_seq_frac=0.10, h5_frac=0.05, h7_frac=0.03),
    ]


@dataclass(frozen=True)
class CornerPoint:
    label: str
    vin_v: float
    load_frac: float
    l_scale: float
    c_scale: float
    esr_scale: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "vin_v": self.vin_v,
            "load_frac": self.load_frac,
            "l_scale": self.l_scale,
            "c_scale": self.c_scale,
            "esr_scale": self.esr_scale,
        }


def generate_worst_case_corners(
    *,
    vin_min_v: float,
    vin_nom_v: float,
    vin_max_v: float,
    load_min_frac: float = 0.10,
    load_max_frac: float = 1.00,
    l_tol_frac: float = 0.10,
    c_tol_frac: float = 0.20,
    esr_max_scale: float = 1.50,
) -> list[CornerPoint]:
    """Generate targeted engineering extreme corners (avoiding blind Cartesian explosion).

    Covers:
      - Nominal baseline
      - 4 line/load boundary corners (Vin_min/max x Load_min/max)
      - Fastest LC resonance corner (L_min, C_min, Vin_max, Load_max) — worst phase margin
      - Slowest LC / max ripple corner (L_max, C_max, Vin_min, Load_max) — worst bandwidth
      - Aged cold-temp ESR corner (C_min, ESR_max, Vin_max, Load_max) — worst ripple/damping
    """
    return [
        CornerPoint("nominal", vin_nom_v, load_max_frac, 1.0, 1.0, 1.0),
        CornerPoint("vin_min_full_load", vin_min_v, load_max_frac, 1.0, 1.0, 1.0),
        CornerPoint("vin_max_full_load", vin_max_v, load_max_frac, 1.0, 1.0, 1.0),
        CornerPoint("vin_min_light_load", vin_min_v, load_min_frac, 1.0, 1.0, 1.0),
        CornerPoint("vin_max_light_load", vin_max_v, load_min_frac, 1.0, 1.0, 1.0),
        CornerPoint("worst_high_bw_lmin_cmin", vin_max_v, load_max_frac,
                    1.0 - l_tol_frac, 1.0 - c_tol_frac, 1.0),
        CornerPoint("worst_low_bw_lmax_cmax", vin_min_v, load_max_frac,
                    1.0 + l_tol_frac, 1.0 + c_tol_frac, 1.0),
        CornerPoint("worst_aged_esr", vin_max_v, load_max_frac,
                    1.0 - l_tol_frac, 1.0 - c_tol_frac, esr_max_scale),
    ]
