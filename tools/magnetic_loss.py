"""Multi-method magnetic core loss comparison engine (SE, iGSE, 3D-Voxel SE, 3D-Voxel iGSE).

Consumes real SIM_YS WFS non-sinusoidal current waveforms, 3-D voxel B fields,
and read-only PyOpenMagnetics Steinmetz coefficients (with verified fallbacks).
Zero-DC-bias core loss baseline; DC bias magnitude and voxel step are reported explicitly.
"""
from __future__ import annotations

import numpy as np


# Verified fallback Steinmetz parameters (SI: Hz, T, W/m^3, degC) matching PyOpenMagnetics @ 100 kHz.
STEINMETZ_FALLBACKS = {
    "3C95": dict(k=1.935966749676429, alpha=1.477098155192831, beta=2.8590390773462127,
                 ct0=1.2604232644662028, ct1=0.012140641983212254, ct2=6.894845618256567e-05,
                 min_freq_hz=25000.0, max_freq_hz=150000.0),
    "N87": dict(k=3.033588306643161, alpha=1.5224303492213431, beta=2.887871015513804,
                ct0=1.4927840709486713, ct1=0.022452893513793756, ct2=0.000109661227033876,
                min_freq_hz=25000.0, max_freq_hz=150000.0),
    "3C90": dict(k=2.477867040797446, alpha=1.5343563750420057, beta=3.0339473319233363,
                 ct0=1.4882304825617887, ct1=0.022430345630599726, ct2=0.00011604505312512719,
                 min_freq_hz=50020.0, max_freq_hz=150000.0),
    "PC95": dict(k=0.10271501632567674, alpha=1.6970602395058458, beta=2.6254792572479793,
                 ct0=1.36149429301468, ct1=0.016667756987092948, ct2=8.831941066022958e-05,
                 min_freq_hz=50000.0, max_freq_hz=300000.0),
    "Ferrite-500": dict(k=1.936, alpha=1.477, beta=2.859, ct0=1.26, ct1=0.0121, ct2=6.89e-5,
                        min_freq_hz=25000.0, max_freq_hz=150000.0),
    "Powder-60": dict(k=12.0, alpha=1.35, beta=2.15, ct0=1.0, ct1=0.0, ct2=0.0,
                      min_freq_hz=10000.0, max_freq_hz=200000.0),
}


def resolve_steinmetz(material_name, frequency_hz, *, temperature_c=100.0, engine=None):
    """Resolve Steinmetz coefficients from PyOpenMagnetics first, falling back to verified presets."""
    freq = max(float(frequency_hz), 1.0)
    temp = float(temperature_c)
    name = (material_name or "3C95").strip()
    try:
        from tools.magnetic_catalog import steinmetz_coefficients
        return steinmetz_coefficients(name, freq, temperature_c=temp, engine=engine)
    except Exception:
        pass
    fb_key = name if name in STEINMETZ_FALLBACKS else "3C95"
    fb = STEINMETZ_FALLBACKS[fb_key]
    tf = max(0.05, fb["ct0"] - fb["ct1"] * temp + fb["ct2"] * temp * temp)
    return {
        "name": fb_key,
        "k": float(fb["k"]),
        "alpha": float(fb["alpha"]),
        "beta": float(fb["beta"]),
        "ct0": float(fb["ct0"]),
        "ct1": float(fb["ct1"]),
        "ct2": float(fb["ct2"]),
        "temperature_c": temp,
        "temp_factor": tf,
        "k_eff": float(fb["k"]) * tf,
        "min_freq_hz": float(fb["min_freq_hz"]),
        "max_freq_hz": float(fb["max_freq_hz"]),
        "in_range": float(fb["min_freq_hz"]) <= freq <= float(fb["max_freq_hz"]),
        "source": "built-in fallback" if name == fb_key else f"fallback ({fb_key})",
        "package_version": None,
    }


def igse_ki(k_eff, alpha, beta, n_quad=2048):
    """Exact Venkatachalam-Sullivan iGSE constant k_i matching Steinmetz on a pure sine wave."""
    theta = np.linspace(0.0, 2.0 * np.pi, int(n_quad), endpoint=False)
    dtheta = 2.0 * np.pi / len(theta)
    integral = float(np.sum(np.abs(np.cos(theta)) ** float(alpha)) * dtheta)
    denom = ((2.0 * np.pi) ** (float(alpha) - 1.0)) * (2.0 ** (float(beta) - float(alpha))) * integral
    return float(k_eff) / max(denom, 1e-30)


def _sample_trace_uniform(time_s, current_a, t0, t1, n_samples):
    t_grid = np.linspace(float(t0), float(t1), int(n_samples))
    # Right-continuous piecewise-linear evaluation preserving duplicate event timestamps.
    idx = np.clip(np.searchsorted(time_s, t_grid, side="right") - 1, 0, len(time_s) - 1)
    y = current_a[idx].astype(float, copy=True)
    nxt = np.minimum(idx + 1, len(time_s) - 1)
    dt = time_s[nxt] - time_s[idx]
    interp_mask = (dt > 0.0) & (t_grid > time_s[idx])
    y[interp_mask] += (
        (current_a[nxt[interp_mask]] - current_a[idx[interp_mask]])
        * (t_grid[interp_mask] - time_s[idx[interp_mask]])
        / dt[interp_mask]
    )
    return t_grid, y


def extract_steady_cycle(time_s, current_a, *, t_hint_s=None, n_samples=512):
    """Auto-extract one clean switching cycle [t_start_s, t_stop_s] from a WFS current trace.

    Uses autocorrelation around t_hint_s (or the steady-state portion of the capture)
    and aligns phase 0 deg to the cycle valley (start of current rise) for readability.
    """
    t = np.asarray(time_s, dtype=float)
    y = np.asarray(current_a, dtype=float)
    if len(t) < 2 or t[-1] <= t[0]:
        raise ValueError("current trace too short for cycle extraction")
    t_lo, t_hi = float(t[0]), float(t[-1])
    # Auto-detect multi-rate high-resolution zoom windows (e.g., PFC AC-crest 50ns capture inside 10us overview).
    if t_hint_s is None and len(t) >= 400:
        dt_all = np.diff(t)
        pos_dt = dt_all[dt_all > 0.0]
        if len(pos_dt) >= 200:
            dt_lo = float(np.percentile(pos_dt, 2.0))
            dt_hi = float(np.percentile(pos_dt, 95.0))
            if dt_lo > 0.0 and dt_hi > 5.0 * dt_lo:
                fine_idx = np.flatnonzero((dt_all > 0.0) & (dt_all <= 2.5 * dt_lo))
                if len(fine_idx) >= 150:
                    breaks = np.where(np.diff(fine_idx) > 10)[0]
                    starts = np.r_[fine_idx[0], fine_idx[breaks + 1]]
                    ends = np.r_[fine_idx[breaks], fine_idx[-1]]
                    best_seg = None
                    for s_i, e_i in zip(starts, ends):
                        if (e_i - s_i) >= 150:
                            seg_pk = float(np.max(np.abs(y[s_i:e_i + 1])))
                            score = (seg_pk, float(t[e_i]))
                            if best_seg is None or score > best_seg[0]:
                                best_seg = (score, float(t[s_i]), float(t[e_i]))
                    if best_seg is not None and best_seg[2] > best_seg[1]:
                        t_lo, t_hi = best_seg[1], best_seg[2]

    avail_span = float(t_hi - t_lo)
    center = (
        float(t_hint_s)
        if (t_hint_s is not None and t_lo <= t_hint_s <= t_hi)
        else float(t_lo + 0.55 * avail_span)
    )

    # Probe local window (up to 40 cycles or full span if short) using uniform resampling + ACF.
    est_period = None
    for win_span in (min(avail_span, 200e-6), min(avail_span, 2e-3), avail_span):
        if win_span <= 0:
            continue
        w0 = max(t_lo, center - 0.5 * win_span)
        w1 = min(t_hi, w0 + win_span)
        w0 = max(t_lo, w1 - win_span)
        n_probe = 1024
        tp, yp = _sample_trace_uniform(t, y, w0, w1, n_probe)
        ac = yp - np.mean(yp)
        if np.ptp(ac) <= 1e-9:
            break
        acf = np.correlate(ac, ac, mode="full")[n_probe - 1:]
        if acf[0] <= 0:
            continue
        # Unbiased ACF avoids triangular window bias pulling the detected period short.
        counts = np.arange(n_probe, 0, -1, dtype=float)
        acf = (acf / counts) / (acf[0] / n_probe)
        min_lag = max(4, n_probe // 80)
        max_lag = int(n_probe * 0.65)
        below = np.flatnonzero(acf[min_lag:max_lag] < 0.25)
        if len(below) == 0:
            continue
        start_search = min_lag + int(below[0])
        if start_search + 3 >= max_lag:
            continue
        seg = acf[start_search:max_lag]
        peaks = [
            start_search + 1 + i
            for i in range(len(seg) - 2)
            if seg[i + 1] >= seg[i] and seg[i + 1] > seg[i + 2] and seg[i + 1] > 0.55
        ]
        if peaks:
            lag = float(peaks[0])
            idx_p = int(peaks[0])
            if 1 <= idx_p < n_probe - 1:
                y0, y1, y2 = acf[idx_p - 1], acf[idx_p], acf[idx_p + 1]
                denom_p = y0 - 2.0 * y1 + y2
                if abs(denom_p) > 1e-12:
                    lag += float(np.clip(0.5 * (y0 - y2) / denom_p, -0.5, 0.5))
            dt_p = (w1 - w0) / (n_probe - 1)
            est_period = lag * dt_p
            if est_period <= 0.6 * win_span:
                break
    if est_period is None or not np.isfinite(est_period) or est_period <= 0.0:
        # Fallback: treat full capture (or modest slice) as one cycle.
        t_start = float(t[0])
        t_stop = float(t[-1])
        est_period = t_stop - t_start
    else:
        # Align 0 deg to a clean valley near `center` so phase 0 -> peak -> 360 matches switching rise/fall.
        s0 = max(float(t[0]), center - 0.8 * est_period)
        s1 = min(float(t[-1]), s0 + 1.6 * est_period)
        if s1 - s0 > est_period:
            ts, ys = _sample_trace_uniform(t, y, s0, min(s1, float(t[-1]) - est_period), 256)
            if len(ts) > 1:
                t_start = float(ts[int(np.argmin(ys))])
            else:
                t_start = s0
        else:
            t_start = max(float(t[0]), min(center - 0.5 * est_period, float(t[-1]) - est_period))
        t_stop = min(float(t[-1]), t_start + est_period)
        t_start = max(float(t[0]), t_stop - est_period)

    t_cyc, i_cyc = _sample_trace_uniform(t, y, t_start, t_stop, n_samples)
    period_s = float(t_stop - t_start)
    freq_hz = 1.0 / max(period_s, 1e-12)
    i_min = float(i_cyc.min())
    i_max = float(i_cyc.max())
    i_dc = float(np.mean(i_cyc))
    i_pp = float(i_max - i_min)
    t_peak_s = float(t_cyc[int(np.argmax(np.abs(i_cyc)))])
    t_valley_s = float(t_cyc[int(np.argmin(i_cyc))])
    return {
        "t_start_s": t_start,
        "t_stop_s": t_stop,
        "period_s": period_s,
        "freq_hz": freq_hz,
        "t_cycle_s": t_cyc,
        "i_cycle_a": i_cyc,
        "i_min_a": i_min,
        "i_max_a": i_max,
        "i_dc_a": i_dc,
        "i_pp_a": i_pp,
        "is_ac": i_pp > 1e-9,
        "t_peak_s": t_peak_s,
        "t_valley_s": t_valley_s,
    }


def _igse_unit_integral(t_cyc, ni_cyc, k_eff, alpha, beta):
    """Exact iGSE temporal factor for unit flux-per-ampere-turn (returns W/m^3 per (T/A-turn)^beta)."""
    delta_ni = float(np.max(ni_cyc) - np.min(ni_cyc))
    period_s = float(t_cyc[-1] - t_cyc[0])
    if delta_ni <= 1e-12 or period_s <= 0.0:
        return 0.0
    ki = igse_ki(k_eff, alpha, beta)
    dt = np.diff(t_cyc)
    dni = np.diff(ni_cyc)
    valid = dt > 0.0
    slope = np.abs(dni[valid] / dt[valid])
    integrand = ki * (slope ** float(alpha)) * (delta_ni ** (float(beta) - float(alpha)))
    return float(np.sum(integrand * dt[valid]) / period_s)


def detect_ac_line_envelope(time_s, current_a, *, t_center_s=None):
    """Detect 50/60 Hz rectified AC line-cycle envelope (100/120 Hz) in a PFC WFS current trace.

    Returns None for constant-envelope DC-DC converters (Buck/LLC/DAB). For AC-line-modulated
    PFC inductors, extracts one clean rectified half-cycle [t_start_s, t_stop_s] bracketing
    t_center_s and computes the exact trapezoidal full-line-cycle RMS current.
    """
    t = np.asarray(time_s, dtype=float)
    y = np.asarray(current_a, dtype=float)
    if len(t) < 200 or (t[-1] - t[0]) < 0.025:
        return None
    center = float(t_center_s) if (t_center_s is not None and t[0] <= t_center_s <= t[-1]) else float(t[0] + 0.75 * (t[-1] - t[0]))
    w0 = max(float(t[0]), center - 0.025)
    w1 = min(float(t[-1]), center + 0.025)
    if (w1 - w0) < 0.024:
        w0 = max(float(t[0]), float(t[-1]) - 0.045)
        w1 = float(t[-1])
    if (w1 - w0) < 0.024:
        return None

    # Anti-aliased bin averaging at 0.4 ms resolution removes switching ripple while preserving 100/120 Hz envelope.
    bin_dt = 4e-4
    n_bins = int(round((w1 - w0) / bin_dt))
    if n_bins < 50:
        return None
    sel = (t >= w0) & (t <= w1)
    tw, yw = t[sel], np.abs(y[sel])
    if len(tw) < 100:
        return None
    bin_idx = np.clip(((tw - w0) / (w1 - w0) * n_bins).astype(int), 0, n_bins - 1)
    counts = np.bincount(bin_idx, minlength=n_bins).astype(float)
    sums = np.bincount(bin_idx, weights=yw, minlength=n_bins)
    valid_bins = counts > 0
    if int(valid_bins.sum()) < 40:
        return None
    bin_t = w0 + (np.arange(n_bins) + 0.5) * ((w1 - w0) / n_bins)
    env = np.interp(bin_t, bin_t[valid_bins], sums[valid_bins] / counts[valid_bins])
    env_max = float(np.max(env))
    env_min = float(np.min(env))
    if env_max < 0.5 or env_min > 0.35 * env_max:
        return None

    # Autocorrelate envelope over [6.8 ms, 12.2 ms] -> 41..73 Hz AC mains (50 Hz = 10 ms, 60 Hz = 8.33 ms).
    ac = env - float(np.mean(env))
    if np.ptp(ac) <= 1e-6:
        return None
    acf_raw = np.correlate(ac, ac, mode="full")[n_bins - 1:]
    if acf_raw[0] <= 0.0:
        return None
    acf = (acf_raw / np.arange(n_bins, 0, -1, dtype=float)) / (acf_raw[0] / n_bins)
    dt_b = (w1 - w0) / n_bins
    lag_lo = max(3, int(round(0.0068 / dt_b)))
    lag_hi = min(n_bins - 3, int(round(0.0122 / dt_b)))
    if lag_hi <= lag_lo + 2:
        return None
    seg = acf[lag_lo:lag_hi + 1]
    best_rel = int(np.argmax(seg))
    if float(seg[best_rel]) < 0.55:
        return None
    lag = float(lag_lo + best_rel)
    idx_p = lag_lo + best_rel
    if 1 <= idx_p < n_bins - 1:
        y0, y1, y2 = acf[idx_p - 1], acf[idx_p], acf[idx_p + 1]
        denom_p = y0 - 2.0 * y1 + y2
        if abs(denom_p) > 1e-12:
            lag += float(np.clip(0.5 * (y0 - y2) / denom_p, -0.5, 0.5))
    t_half = lag * dt_b
    f_line = 0.5 / max(t_half, 1e-6)
    if not (42.0 <= f_line <= 72.0):
        return None

    # Locate clean valley-to-valley rectified half-cycle bracketing `center`.
    # Search for local minimum before `center` within [center - 0.85*t_half, center - 0.1*t_half].
    left_mask = (bin_t >= center - 0.9 * t_half) & (bin_t <= center - 0.05 * t_half)
    if np.any(left_mask):
        l_idx = np.flatnonzero(left_mask)
        t_start = float(bin_t[l_idx[int(np.argmin(env[l_idx]))]])
    else:
        t_start = max(float(t[0]), center - 0.5 * t_half)
    t_stop = min(float(t[-1]), t_start + t_half)
    t_start = max(float(t[0]), t_stop - t_half)

    # Exact trapezoidal RMS current over all WFS samples inside [t_start, t_stop].
    hsel = (t >= t_start) & (t <= t_stop)
    th, yh = t[hsel], y[hsel]
    if len(th) >= 4 and th[-1] > th[0]:
        dt_h = np.diff(th)
        i2_avg = float(np.sum(0.5 * (yh[:-1] ** 2 + yh[1:] ** 2) * dt_h) / (th[-1] - th[0]))
        i_rms_line = float(np.sqrt(max(i2_avg, 0.0)))
        i_env_pk = float(np.max(env[(bin_t >= t_start) & (bin_t <= t_stop)])) if np.any((bin_t >= t_start) & (bin_t <= t_stop)) else env_max
    else:
        i_rms_line = float(env_max / np.sqrt(2.0))
        i_env_pk = env_max

    return {
        "f_line_hz": f_line,
        "f_env_hz": 2.0 * f_line,
        "t_half_s": t_half,
        "t_start_s": t_start,
        "t_stop_s": t_stop,
        "i_rms_line_a": i_rms_line,
        "i_env_peak_a": i_env_pk,
        "acf_peak": float(seg[best_rel]),
    }

def compute_core_losses(basis, time_s, current_a, ampere_turns_per_a, *,
                        material_name="3C95", temperature_c=100.0,
                        t_hint_s=None, steinmetz=None, engine=None):
    """Compute 4-method per-region core loss comparison + 3D Pv (kW/m^3) and dB (mT) fields.

    Methods:
      - L1 SE: 1D Steinmetz on each region's volume-averaged B_ac_pk
      - L2 iGSE: Improved GSE on each region's volume-averaged non-sinusoidal WFS waveform
      - L3 3D-SE: Voxel-by-voxel 3D Steinmetz integration (captures corner crowding)
      - ★ 3D-iGSE: Voxel-by-voxel 3D spatial distribution × exact WFS iGSE waveform integral
    """
    cycle = extract_steady_cycle(time_s, current_a, t_hint_s=t_hint_s)
    st = steinmetz if steinmetz is not None else resolve_steinmetz(
        material_name, cycle["freq_hz"], temperature_c=temperature_c, engine=engine
    )
    k_eff = float(st["k_eff"])
    alpha = float(st["alpha"])
    beta = float(st["beta"])
    f_sw = float(cycle["freq_hz"])

    ni_cyc = cycle["i_cycle_a"] * float(ampere_turns_per_a)
    ni_pp = float(np.max(ni_cyc) - np.min(ni_cyc))
    ni_ac_pk = 0.5 * ni_pp
    ni_dc = float(np.mean(ni_cyc))
    ni_abs_pk = float(np.max(np.abs(ni_cyc)))

    h = float(basis.axis[1] - basis.axis[0])
    dv_m3 = h ** 3
    core_mask = basis.region == 1
    b_unit = np.linalg.norm(basis.B, axis=-1)  # T per A-turn

    # Temporal factors (W/m^3 per (T/A-turn)^beta)
    se_factor = k_eff * (f_sw ** alpha) * (ni_ac_pk ** beta) if ni_ac_pk > 0.0 else 0.0
    igse_factor = _igse_unit_integral(cycle["t_cycle_s"], ni_cyc, k_eff, alpha, beta)

    # Full 3D cycle fields (zero outside core)
    pv_3d_w_m3 = np.where(core_mask, (b_unit ** beta) * igse_factor, 0.0)
    pv_3d_se_w_m3 = np.where(core_mask, (b_unit ** beta) * se_factor, 0.0)
    db_3d_mT = np.where(core_mask, b_unit * ni_pp * 1000.0, 0.0)
    pv_3d_kw_m3 = pv_3d_w_m3 / 1000.0

    # Resolve semantic part partitions
    if basis.part_ids is not None and np.any(basis.part_ids > 0):
        part_ids = basis.part_ids
        part_names = basis.part_names or {}
        part_groups = basis.part_groups or {}
    else:
        part_ids = core_mask.astype(np.uint8)
        part_names = {1: basis.geometry_label or "磁芯整体"}
        part_groups = {1: "column"}

    rows = []
    unique_ids = sorted(int(pid) for pid in np.unique(part_ids) if pid > 0)
    for pid in unique_ids:
        pmask = core_mask & (part_ids == pid)
        count = int(pmask.sum())
        if count == 0:
            continue
        vol_m3 = count * dv_m3
        b_u = b_unit[pmask]
        b_u_mean = float(b_u.mean())
        b_u_max = float(b_u.max())

        b_dc_mT = b_u_mean * abs(ni_dc) * 1000.0
        b_ac_pk_mT = b_u_mean * ni_ac_pk * 1000.0
        db_mean_mT = b_u_mean * ni_pp * 1000.0
        b_local_pk_mT = b_u_max * ni_abs_pk * 1000.0

        loss_se_w = (b_u_mean ** beta) * se_factor * vol_m3
        loss_igse_w = (b_u_mean ** beta) * igse_factor * vol_m3
        loss_vse_w = float(np.sum(pv_3d_se_w_m3[pmask]) * dv_m3)
        loss_vigse_w = float(np.sum(pv_3d_w_m3[pmask]) * dv_m3)

        rows.append({
            "part_id": pid,
            "name": part_names.get(pid, f"分区 {pid}"),
            "group": part_groups.get(pid, "column"),
            "voxels": count,
            "volume_mm3": vol_m3 * 1e9,
            "B_dc_mT": b_dc_mT,
            "B_ac_pk_mT": b_ac_pk_mT,
            "dB_mT": db_mean_mT,
            "B_local_peak_mT": b_local_pk_mT,
            "loss_se_W": float(loss_se_w),
            "loss_igse_W": float(loss_igse_w),
            "loss_voxel_se_W": float(loss_vse_w),
            "loss_voxel_igse_W": float(loss_vigse_w),
        })

    tot_vol_mm3 = sum(r["volume_mm3"] for r in rows)
    tot_se = sum(r["loss_se_W"] for r in rows)
    tot_igse = sum(r["loss_igse_W"] for r in rows)
    tot_vse = sum(r["loss_voxel_se_W"] for r in rows)
    tot_vigse = sum(r["loss_voxel_igse_W"] for r in rows)
    max_dc_mT = max((r["B_dc_mT"] for r in rows), default=0.0)
    max_local_mT = max((r["B_local_peak_mT"] for r in rows), default=0.0)

    igse_vs_se_pct = ((tot_igse / tot_se - 1.0) * 100.0) if tot_se > 1e-12 else 0.0
    vigse_vs_se_pct = ((tot_vigse / tot_se - 1.0) * 100.0) if tot_se > 1e-12 else 0.0
    crowding_pct = ((tot_vse / tot_se - 1.0) * 100.0) if tot_se > 1e-12 else 0.0

    # Optional full 50/60 Hz AC line-cycle integration when PFC envelope modulation is detected.
    pfc_line = None
    pfc_env = detect_ac_line_envelope(time_s, current_a, t_center_s=0.5 * (cycle["t_start_s"] + cycle["t_stop_s"]))
    if pfc_env is not None and ni_pp > 1e-9:
        # Extract crest duty ratio D_crest = rising-current fraction of switching cycle -> M = Vpk/Vout = 1 - D_crest.
        t_c = cycle["t_cycle_s"]
        i_c = cycle["i_cycle_a"]
        rise_mask = np.diff(i_c) > 0.0
        dt_c = np.diff(t_c)
        d_crest = float(np.clip(np.sum(dt_c[rise_mask]) / max(float(t_c[-1] - t_c[0]), 1e-12), 0.10, 0.90))
        m_ratio = float(np.clip(1.0 - d_crest, 0.05, 0.90))
        ki = igse_ki(k_eff, alpha, beta)
        thetas = np.linspace(0.0, np.pi, 37)
        thetas_mid = 0.5 * (thetas[:-1] + thetas[1:])
        g_hf_vals = []
        for th in thetas_mid:
            s_th = float(np.sin(th))
            d_th = float(np.clip(1.0 - m_ratio * s_th, 0.05, 0.98))
            dni_th = ni_pp * (s_th * d_th) / max(1.0 - m_ratio, 0.05)
            duty_term = (d_th ** (1.0 - alpha)) + ((1.0 - d_th) ** (1.0 - alpha))
            g_hf_vals.append(ki * (f_sw ** alpha) * (dni_th ** beta) * duty_term)
        g_hf_line = float(np.mean(g_hf_vals))
        # Low-frequency (100/120 Hz) major-loop core loss contribution from 0 <-> I_env_peak envelope swing.
        ni_env_pk = float(pfc_env["i_env_peak_a"]) * abs(float(ampere_turns_per_a))
        f_env = float(pfc_env["f_env_hz"])
        g_lf_line = k_eff * (f_env ** alpha) * ((0.5 * ni_env_pk) ** beta)
        b_beta_sum = float(np.sum((b_unit[core_mask]) ** beta) * dv_m3)
        loss_hf_line_w = b_beta_sum * g_hf_line
        loss_lf_line_w = b_beta_sum * g_lf_line
        loss_line_total_w = loss_hf_line_w + loss_lf_line_w
        pfc_line = {
            **pfc_env,
            "d_crest": d_crest,
            "m_vpk_over_vout": m_ratio,
            "ni_pp_crest": ni_pp,
            "loss_hf_3d_igse_W": float(loss_hf_line_w),
            "loss_lf_env_W": float(loss_lf_line_w),
            "loss_total_3d_W": float(loss_line_total_w),
            "line_to_crest_ratio": float(loss_line_total_w / max(tot_vigse, 1e-12)),
        }

    freq_warn = "" if st["in_range"] else f" [注: f_sw 超出标称拟合区间 {st['min_freq_hz']/1e3:.0f}–{st['max_freq_hz']/1e3:.0f} kHz]"
    dc_warn = f" · 存在直流偏置 B_dc≈{max_dc_mT:.1f} mT（SE/iGSE 为零偏置基准，强偏置下实际铁损可能偏高）" if max_dc_mT > 15.0 else ""
    pfc_note = (
        f" · 检出 {pfc_line['f_line_hz']:.1f}Hz 工频包络：整工频周期3D-iGSE铁损={pfc_line['loss_total_3d_W']:.3f}W"
        f"(高频纹波{pfc_line['loss_hf_3d_igse_W']:.3f}W + {pfc_line['f_env_hz']:.0f}Hz包络{pfc_line['loss_lf_env_W']:.4f}W)"
        if pfc_line is not None else ""
    )
    audit_note = (
        f"口径说明：材料 {st['name']} ({st['source']} @ {st['temperature_c']:.0f}°C: "
        f"k_eff={k_eff:.3g}, α={alpha:.3f}, β={beta:.3f}){freq_warn}；"
        f"单周期 f_sw={f_sw/1e3:.2f} kHz (T={cycle['period_s']*1e6:.2f} μs)；"
        f"L3/★ 积分使用未截断真实 3D 体素场 (h={h*1000:.2f} mm)，与 3D 表面平滑显示解耦；"
        f"波形修正 iGSE/SE={igse_vs_se_pct:+.1f}%，空间拐角集中 3D/1D={crowding_pct:+.1f}%{dc_warn}{pfc_note}；不含绕组交流铜损。"
    )

    return {
        "cycle": cycle,
        "steinmetz": st,
        "parts": rows,
        "totals": {
            "volume_mm3": tot_vol_mm3,
            "B_dc_max_mT": max_dc_mT,
            "B_local_peak_mT": max_local_mT,
            "loss_se_W": tot_se,
            "loss_igse_W": tot_igse,
            "loss_voxel_se_W": tot_vse,
            "loss_voxel_igse_W": tot_vigse,
            "igse_vs_se_pct": igse_vs_se_pct,
            "crowding_pct": crowding_pct,
            "voxel_igse_vs_se_pct": vigse_vs_se_pct,
        },
        "pfc_line": pfc_line,
        "Pv_kW_m3": pv_3d_kw_m3,
        "dB_mT": db_3d_mT,
        "audit_note": audit_note,
    }


def compute_transformer_core_losses(basis, time_s, i_pri_a, turns_p, i_sec_a, turns_s, *,
                                    material_name="3C95", temperature_c=100.0,
                                    t_hint_s=None, steinmetz=None, engine=None):
    """Compute 2-winding transformer core loss driven by exact magnetizing MMF Np*Ip - Ns*Is."""
    t = np.asarray(time_s, dtype=float)
    ip = np.asarray(i_pri_a, dtype=float)
    isec = np.asarray(i_sec_a, dtype=float)
    np_val = max(1, int(turns_p))
    ns_val = max(1, int(turns_s))
    if len(t) < 2 or len(ip) != len(t) or len(isec) != len(t):
        raise ValueError("transformer primary and secondary traces must share the same time grid length")
    i_m_eq = ip - (float(ns_val) / float(np_val)) * isec
    report = compute_core_losses(
        basis, t, i_m_eq, float(np_val),
        material_name=material_name, temperature_c=temperature_c,
        t_hint_s=t_hint_s, steinmetz=steinmetz, engine=engine,
    )
    t_cyc = report["cycle"]["t_cycle_s"]
    _, ip_cyc = _sample_trace_uniform(t, ip, t_cyc[0], t_cyc[-1], len(t_cyc))
    _, is_cyc = _sample_trace_uniform(t, isec, t_cyc[0], t_cyc[-1], len(t_cyc))
    im_cyc = report["cycle"]["i_cycle_a"]

    core_mask = basis.region == 1
    b_coupled_pk_mT = report["totals"]["B_local_peak_mT"]
    if getattr(basis, "B_sec", None) is not None and np.any(core_mask):
        bp_core = basis.B[core_mask]
        bs_core = basis.B_sec[core_mask]
        b_pk_val = 0.0
        step = max(1, len(t_cyc) // 64)
        for idx in range(0, len(t_cyc), step):
            b_vec = (float(np_val) * float(ip_cyc[idx])) * bp_core - (float(ns_val) * float(is_cyc[idx])) * bs_core
            b_mag = float(np.max(np.linalg.norm(b_vec, axis=-1)))
            if b_mag > b_pk_val:
                b_pk_val = b_mag
        b_coupled_pk_mT = b_pk_val * 1000.0

    report["transformer_excitation"] = {
        "turns_p": np_val,
        "turns_s": ns_val,
        "t_cycle_s": t_cyc,
        "i_pri_cycle_a": ip_cyc,
        "i_sec_cycle_a": is_cyc,
        "i_m_cycle_a": im_cyc,
        "i_pri_rms_a": float(np.sqrt(np.mean(ip_cyc ** 2))),
        "i_sec_rms_a": float(np.sqrt(np.mean(is_cyc ** 2))),
        "i_m_rms_a": float(np.sqrt(np.mean(im_cyc ** 2))),
        "i_m_peak_a": float(np.max(np.abs(im_cyc))),
        "B_coupled_core_peak_mT": float(b_coupled_pk_mT),
    }
    return report
