"""DC-DC & AC-DC physical waveform audits distilled from LLC_TOOLS for SIM_YS.

Covers:
  1. DC-DC ZVS & inductive/capacitive commutation audit (LLC / DAB / PSFB / Sync Buck);
  2. AC-DC line-cycle audit: PF, DPF, iTHD, 3/5/7/9th harmonics, 2*f_line bus ripple,
     and Vienna 3-level neutral-point imbalance;
  3. Bus capacitor low-frequency (100/120 Hz) vs high-frequency (switching) RMS
     ripple decomposition and thermal loss estimation.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np
from numpy.typing import NDArray


def _resample_uniform(
    t: NDArray[np.float64],
    y: NDArray[np.float64],
    t_start: float,
    t_stop: float,
    n_pts: int,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    grid = np.linspace(t_start, t_stop, n_pts, endpoint=False)
    vals = np.interp(grid, t, y)
    return grid, vals


@dataclass(frozen=True)
class ZvsAuditResult:
    edges_analyzed: int
    zvs_achieved_edges: int
    zvs_achieved_ratio: float
    inductive_edges: int
    capacitive_edges: int
    regime: str  # "ZVS_INDUCTIVE" | "PARTIAL_ZVS" | "HARD_SWITCHING" | "CAPACITIVE_RISK" | "NO_EDGES"
    v_ds_turn_on_mean_v: float
    v_ds_turn_on_max_v: float
    i_comm_mean_a: float
    deadtime_mean_ns: float | None
    q_required_nc: float | None
    q_available_nc: float | None
    zvs_charge_margin_pct: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "edges_analyzed": self.edges_analyzed,
            "zvs_achieved_edges": self.zvs_achieved_edges,
            "zvs_achieved_ratio": self.zvs_achieved_ratio,
            "inductive_edges": self.inductive_edges,
            "capacitive_edges": self.capacitive_edges,
            "regime": self.regime,
            "v_ds_turn_on_mean_v": self.v_ds_turn_on_mean_v,
            "v_ds_turn_on_max_v": self.v_ds_turn_on_max_v,
            "i_comm_mean_a": self.i_comm_mean_a,
            "deadtime_mean_ns": self.deadtime_mean_ns,
            "q_required_nc": self.q_required_nc,
            "q_available_nc": self.q_available_nc,
            "zvs_charge_margin_pct": self.zvs_charge_margin_pct,
        }


def audit_zvs_switching(
    t_s: NDArray[np.float64],
    pwm_h: NDArray[np.float64],
    v_sw: NDArray[np.float64],
    i_sw: NDArray[np.float64],
    *,
    v_bus_v: float,
    pwm_l: NDArray[np.float64] | None = None,
    coss_eff_f: float | None = None,
    zvs_v_thresh_frac: float = 0.05,
    zvs_current_sign: int = -1,
    gate_thresh: float = 0.5,
) -> ZvsAuditResult:
    """Audit high-side MOSFET ZVS achievement and inductive/capacitive commutation.

    Convention (half-bridge high-side turn-on):
      - High-side Vds before turn-on is `v_bus_v - v_sw`.
      - When `zvs_current_sign == -1` (standard half-bridge where positive `i_sw`
        leaves the switch node into the inductor/tank), negative `i_sw` during
        deadtime charges `v_sw` up toward `v_bus_v` (Inductive / ZVS). Positive
        `i_sw` fights commutation (Hard-Switching / Capacitive risk).
    """
    t = np.asarray(t_s, dtype=float)
    gh = np.asarray(pwm_h, dtype=float) > gate_thresh
    vsw = np.asarray(v_sw, dtype=float)
    isw = np.asarray(i_sw, dtype=float)
    gl = (np.asarray(pwm_l, dtype=float) > gate_thresh) if pwm_l is not None else None

    rise_idx = np.where((~gh[:-1]) & gh[1:])[0] + 1
    if len(rise_idx) == 0:
        return ZvsAuditResult(
            edges_analyzed=0,
            zvs_achieved_edges=0,
            zvs_achieved_ratio=0.0,
            inductive_edges=0,
            capacitive_edges=0,
            regime="NO_EDGES",
            v_ds_turn_on_mean_v=float("nan"),
            v_ds_turn_on_max_v=float("nan"),
            i_comm_mean_a=float("nan"),
            deadtime_mean_ns=None,
            q_required_nc=None,
            q_available_nc=None,
            zvs_charge_margin_pct=None,
        )

    v_thresh = abs(float(v_bus_v)) * float(zvs_v_thresh_frac)
    vds_list: list[float] = []
    icomm_list: list[float] = []
    tdead_list: list[float] = []
    zvs_cnt = 0
    ind_cnt = 0
    cap_cnt = 0

    fall_l_idx = (np.where(gl[:-1] & (~gl[1:]))[0] + 1) if gl is not None else np.array([], dtype=int)

    for idx in rise_idx:
        # Sample just before turn-on (idx - 1) so gate step hasn't clamped v_sw yet
        pre = max(0, int(idx) - 1)
        vds_on = max(0.0, float(v_bus_v) - float(vsw[pre]))
        i_comm = float(isw[pre])
        vds_list.append(vds_on)
        icomm_list.append(i_comm)

        if vds_on <= v_thresh:
            zvs_cnt += 1
        if (i_comm * zvs_current_sign) > 0.0:
            ind_cnt += 1
        else:
            cap_cnt += 1

        if len(fall_l_idx) > 0:
            pos = int(np.searchsorted(fall_l_idx, idx) - 1)
            if pos >= 0:
                dt = float(t[idx] - t[fall_l_idx[pos]])
                if 0.0 < dt < 5e-6:
                    tdead_list.append(dt)

    n = len(rise_idx)
    ratio = zvs_cnt / n
    vds_mean = float(np.mean(vds_list))
    vds_max = float(np.max(vds_list))
    icomm_mean = float(np.mean(icomm_list))
    tdead_mean_s = float(np.mean(tdead_list)) if tdead_list else None

    q_req_nc: float | None = None
    q_avail_nc: float | None = None
    margin_pct: float | None = None
    if coss_eff_f is not None and coss_eff_f > 0.0 and v_bus_v > 0.0:
        q_req_c = 2.0 * float(coss_eff_f) * float(v_bus_v)
        q_req_nc = q_req_c * 1e9
        if tdead_mean_s is not None:
            i_eff = max(0.0, icomm_mean * zvs_current_sign)
            q_avail_c = i_eff * tdead_mean_s
            q_avail_nc = q_avail_c * 1e9
            margin_pct = ((q_avail_c / q_req_c) - 1.0) * 100.0

    if cap_cnt == n:
        regime = "CAPACITIVE_RISK"
    elif ratio >= 0.99:
        regime = "ZVS_INDUCTIVE"
    elif ratio > 0.0:
        regime = "PARTIAL_ZVS"
    else:
        regime = "HARD_SWITCHING"

    return ZvsAuditResult(
        edges_analyzed=n,
        zvs_achieved_edges=zvs_cnt,
        zvs_achieved_ratio=ratio,
        inductive_edges=ind_cnt,
        capacitive_edges=cap_cnt,
        regime=regime,
        v_ds_turn_on_mean_v=vds_mean,
        v_ds_turn_on_max_v=vds_max,
        i_comm_mean_a=icomm_mean,
        deadtime_mean_ns=(tdead_mean_s * 1e9) if tdead_mean_s is not None else None,
        q_required_nc=q_req_nc,
        q_available_nc=q_avail_nc,
        zvs_charge_margin_pct=margin_pct,
    )


@dataclass(frozen=True)
class AcDcLineAuditResult:
    line_freq_hz: float
    cycles_analyzed: int
    v_rms_v: float
    i_rms_a: float
    real_power_w: float
    apparent_power_va: float
    power_factor: float
    displacement_pf: float
    i_thd_pct: float
    harmonics_pct: dict[str, float]
    bus_ripple_2f_p2p_v: float | None = None
    vienna_neutral_imbalance_max_v: float | None = None
    vienna_neutral_imbalance_mean_v: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "line_freq_hz": self.line_freq_hz,
            "cycles_analyzed": self.cycles_analyzed,
            "v_rms_v": self.v_rms_v,
            "i_rms_a": self.i_rms_a,
            "real_power_w": self.real_power_w,
            "apparent_power_va": self.apparent_power_va,
            "power_factor": self.power_factor,
            "displacement_pf": self.displacement_pf,
            "i_thd_pct": self.i_thd_pct,
            "harmonics_pct": dict(self.harmonics_pct),
            "bus_ripple_2f_p2p_v": self.bus_ripple_2f_p2p_v,
            "vienna_neutral_imbalance_max_v": self.vienna_neutral_imbalance_max_v,
            "vienna_neutral_imbalance_mean_v": self.vienna_neutral_imbalance_mean_v,
        }


def audit_acdc_line_cycle(
    t_s: NDArray[np.float64],
    v_ac: NDArray[np.float64],
    i_ac: NDArray[np.float64],
    *,
    line_freq_hz: float = 50.0,
    max_harmonic: int = 40,
    v_bus: NDArray[np.float64] | None = None,
    v_bus_pos: NDArray[np.float64] | None = None,
    v_bus_neg: NDArray[np.float64] | None = None,
    samples_per_cycle: int = 2048,
) -> AcDcLineAuditResult:
    """Line-cycle AC-DC audit (PF, DPF, iTHD, 3/5/7/9th harmonics, 2*f_line bus ripple, Vienna NP)."""
    t = np.asarray(t_s, dtype=float)
    vac = np.asarray(v_ac, dtype=float)
    iac = np.asarray(i_ac, dtype=float)

    t_period = 1.0 / float(line_freq_hz)
    span = float(t[-1] - t[0])
    n_cycles = int(math.floor(span / t_period + 1e-9))
    if n_cycles < 1:
        raise ValueError(f"Waveform span {span:.6g} s is shorter than 1 line cycle ({t_period:.6g} s)")

    t_stop = float(t[-1])
    t_start = t_stop - n_cycles * t_period
    n_pts = n_cycles * int(samples_per_cycle)

    _, v_u = _resample_uniform(t, vac, t_start, t_stop, n_pts)
    _, i_u = _resample_uniform(t, iac, t_start, t_stop, n_pts)

    v_rms = float(np.sqrt(np.mean(v_u ** 2)))
    i_rms = float(np.sqrt(np.mean(i_u ** 2)))
    p_real = float(np.mean(v_u * i_u))
    s_app = v_rms * i_rms
    pf = (p_real / s_app) if s_app > 0.0 else 0.0

    # Exact FFT bins: bin k = h * n_cycles corresponds to harmonic h of line_freq_hz
    V_fft = np.fft.rfft(v_u) / (n_pts / 2.0)
    I_fft = np.fft.rfft(i_u) / (n_pts / 2.0)

    k1 = n_cycles
    v1 = V_fft[k1]
    i1 = I_fft[k1]
    i1_mag = abs(i1)
    phi_v1 = math.atan2(v1.imag, v1.real)
    phi_i1 = math.atan2(i1.imag, i1.real)
    dpf = math.cos(phi_v1 - phi_i1)

    h_max = min(int(max_harmonic), (len(I_fft) - 1) // n_cycles)
    harm_sq = 0.0
    for h in range(2, h_max + 1):
        mag = abs(I_fft[h * n_cycles])
        harm_sq += mag * mag
    i_thd_pct = (100.0 * math.sqrt(harm_sq) / i1_mag) if i1_mag > 1e-12 else 0.0

    harm_pct: dict[str, float] = {}
    for h in (3, 5, 7, 9):
        if h <= h_max and i1_mag > 1e-12:
            harm_pct[f"h{h}_pct"] = float(100.0 * abs(I_fft[h * n_cycles]) / i1_mag)

    bus_2f_pp: float | None = None
    if v_bus is not None:
        _, vb_u = _resample_uniform(t, np.asarray(v_bus, dtype=float), t_start, t_stop, n_pts)
        Vb_fft = np.fft.rfft(vb_u) / (n_pts / 2.0)
        k2 = 2 * n_cycles
        if k2 < len(Vb_fft):
            # Peak-to-peak of the 2*f_line component is 2 * amplitude
            bus_2f_pp = float(2.0 * abs(Vb_fft[k2]))

    np_max: float | None = None
    np_mean: float | None = None
    if v_bus_pos is not None and v_bus_neg is not None:
        _, vp_u = _resample_uniform(t, np.asarray(v_bus_pos, dtype=float), t_start, t_stop, n_pts)
        _, vn_u = _resample_uniform(t, np.asarray(v_bus_neg, dtype=float), t_start, t_stop, n_pts)
        diff = vp_u - vn_u
        np_max = float(np.max(np.abs(diff)))
        np_mean = float(np.mean(diff))

    return AcDcLineAuditResult(
        line_freq_hz=float(line_freq_hz),
        cycles_analyzed=n_cycles,
        v_rms_v=v_rms,
        i_rms_a=i_rms,
        real_power_w=p_real,
        apparent_power_va=s_app,
        power_factor=pf,
        displacement_pf=dpf,
        i_thd_pct=i_thd_pct,
        harmonics_pct=harm_pct,
        bus_ripple_2f_p2p_v=bus_2f_pp,
        vienna_neutral_imbalance_max_v=np_max,
        vienna_neutral_imbalance_mean_v=np_mean,
    )


@dataclass(frozen=True)
class BusCapacitorAuditResult:
    f_split_hz: float
    i_total_rms_a: float
    i_lf_rms_a: float
    i_hf_rms_a: float
    loss_lf_w: float
    loss_hf_w: float
    total_loss_w: float
    delta_t_c: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "f_split_hz": self.f_split_hz,
            "i_total_rms_a": self.i_total_rms_a,
            "i_lf_rms_a": self.i_lf_rms_a,
            "i_hf_rms_a": self.i_hf_rms_a,
            "loss_lf_w": self.loss_lf_w,
            "loss_hf_w": self.loss_hf_w,
            "total_loss_w": self.total_loss_w,
            "delta_t_c": self.delta_t_c,
        }


def audit_bus_capacitor_ripple(
    t_s: NDArray[np.float64],
    i_cap: NDArray[np.float64],
    *,
    f_split_hz: float = 2000.0,
    esr_lf_ohm: float = 0.08,
    esr_hf_ohm: float = 0.04,
    r_th_c_per_w: float | None = None,
    min_fs_hz: float = 2_000_000.0,
) -> BusCapacitorAuditResult:
    """Decompose bus capacitor RMS ripple current into LF (100/120 Hz) and HF (switching) bands."""
    t = np.asarray(t_s, dtype=float)
    ic = np.asarray(i_cap, dtype=float)
    span = float(t[-1] - t[0])
    if span <= 0.0:
        raise ValueError("Waveform time span must be positive")

    n_pts = max(4096, int(math.ceil(span * min_fs_hz)))
    # Cap memory for very long runs while keeping Nyquist well above switching harmonics
    n_pts = min(n_pts, 262_144)
    _, i_u = _resample_uniform(t, ic, float(t[0]), float(t[-1]), n_pts)
    i_ac = i_u - float(np.mean(i_u))

    dt = span / n_pts
    freqs = np.fft.rfftfreq(n_pts, d=dt)
    spec = np.fft.rfft(i_ac)

    # Parseval weights for rfft: DC and Nyquist (if even) have weight 1, interior bins weight 2
    weights = np.full(len(spec), 2.0, dtype=float)
    weights[0] = 1.0
    if n_pts % 2 == 0:
        weights[-1] = 1.0
    power_bins = weights * (np.abs(spec) ** 2) / (float(n_pts) ** 2)

    lf_mask = (freqs > 0.0) & (freqs < float(f_split_hz))
    hf_mask = freqs >= float(f_split_hz)

    i_lf_rms = float(math.sqrt(max(0.0, float(np.sum(power_bins[lf_mask])))))
    i_hf_rms = float(math.sqrt(max(0.0, float(np.sum(power_bins[hf_mask])))))
    i_tot_rms = float(math.sqrt(i_lf_rms * i_lf_rms + i_hf_rms * i_hf_rms))

    loss_lf = (i_lf_rms ** 2) * float(esr_lf_ohm)
    loss_hf = (i_hf_rms ** 2) * float(esr_hf_ohm)
    tot_loss = loss_lf + loss_hf
    dt_c = (tot_loss * float(r_th_c_per_w)) if r_th_c_per_w is not None else None

    return BusCapacitorAuditResult(
        f_split_hz=float(f_split_hz),
        i_total_rms_a=i_tot_rms,
        i_lf_rms_a=i_lf_rms,
        i_hf_rms_a=i_hf_rms,
        loss_lf_w=loss_lf,
        loss_hf_w=loss_hf,
        total_loss_w=tot_loss,
        delta_t_c=dt_c,
    )
