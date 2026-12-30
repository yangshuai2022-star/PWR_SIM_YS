"""Power-electronics waveform analysis engines (pure NumPy, zero Qt dependency).

Provides:
- ``compute_xy_trajectory``: X-Y switching / B-H / SOA trajectory with exact
  power/energy/loop-area integration and SOA violation detection.
- ``compute_cycle_overlay``: Trigger-aligned cycle overlay / persistence matrix
  and min/median/max envelopes across all cycles in the selected window.
- ``compute_cycle_trends``: Vectorized per-cycle peak/valley/mean/rms/p2p/duty/
  frequency trends with odd/even sub-harmonic oscillation detection.
- ``make_trend_signal``: Wraps a computed trend series as a virtual ``Signal``.
"""

from __future__ import annotations

import numpy as np

from .power_measurements import _crossing_times, _level, _series
from .scope_data import Signal, Source


def _apply_holdoff(edges: np.ndarray, min_holdoff_s: float) -> np.ndarray:
    """Filter trigger edges so consecutive accepted edges are >= min_holdoff_s apart."""
    if edges.size <= 1 or min_holdoff_s <= 0.0:
        return edges
    kept = [float(edges[0])]
    last = float(edges[0])
    for t in edges[1:]:
        tf = float(t)
        if tf - last >= min_holdoff_s:
            kept.append(tf)
            last = tf
    return np.asarray(kept, dtype=np.float64)


def _trigger_edges(
    t_trig: np.ndarray,
    y_trig: np.ndarray,
    t_start: float,
    t_stop: float,
    *,
    edge: str = "rising",
    threshold: float | None = None,
    is_step_trig: bool = True,
    min_holdoff_s: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Return ``(selected_edges, opposite_edges, used_threshold)`` in ``[t_start, t_stop]``."""
    tt, yy = _series(t_trig, y_trig)
    if not np.isfinite([t_start, t_stop]).all() or t_start >= t_stop:
        raise ValueError("Measurement requires an increasing finite time window")
    if min_holdoff_s < 0.0 or not np.isfinite(min_holdoff_s):
        raise ValueError("Holdoff must be finite and non-negative")
    start = max(0, int(tt.searchsorted(t_start)) - 1)
    stop = min(len(tt), int(tt.searchsorted(t_stop, side="right")) + 1)
    sub_t, sub_y = tt[start:stop], yy[start:stop]
    if len(sub_t) < 2:
        raise ValueError("触发信号在当前区间内样本不足")
    level = _level(sub_y, threshold)
    rise, fall = _crossing_times(sub_t, sub_y, level, is_step_trig)
    rise = rise[(rise >= t_start) & (rise <= t_stop)]
    fall = fall[(fall >= t_start) & (fall <= t_stop)]
    edge_norm = str(edge).lower()
    if edge_norm == "rising":
        primary, opposite = rise, fall
    elif edge_norm == "falling":
        primary, opposite = fall, rise
    else:
        raise ValueError(f"Unsupported trigger edge: {edge!r}")
    primary = _apply_holdoff(primary, float(min_holdoff_s))
    return primary, opposite, float(level)


def _common_grid(
    t_x: np.ndarray, x: np.ndarray, t_y: np.ndarray, y: np.ndarray, lo: float, hi: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Align X and Y onto a common strictly increasing grid inside ``[lo, hi]``."""
    same_axis = t_x is t_y or (len(t_x) == len(t_y) and np.array_equal(t_x, t_y))
    if same_axis:
        i0 = int(t_x.searchsorted(lo, side="left"))
        i1 = int(t_x.searchsorted(hi, side="right"))
        t = np.asarray(t_x[i0:i1], dtype=np.float64)
        xv = np.asarray(x[i0:i1], dtype=np.float64)
        yv = np.asarray(y[i0:i1], dtype=np.float64)
        if t.size == 0 or t[0] > lo or t[-1] < hi:
            pts = np.unique(np.r_[lo, t, hi])
            xv = np.interp(pts, t_x, x, left=np.nan, right=np.nan)
            yv = np.interp(pts, t_y, y, left=np.nan, right=np.nan)
            return pts, xv, yv
        return t, xv, yv
    xm = (t_x >= lo) & (t_x <= hi)
    ym = (t_y >= lo) & (t_y <= hi)
    pts = np.unique(np.r_[lo, t_x[xm], t_y[ym], hi])
    xv = np.interp(pts, t_x, x, left=np.nan, right=np.nan)
    yv = np.interp(pts, t_y, y, left=np.nan, right=np.nan)
    return pts, xv, yv


def compute_xy_trajectory(
    t_x,
    x,
    t_y,
    y,
    t_start: float,
    t_stop: float,
    *,
    max_points: int = 100_000,
    soa_x_max: float | None = None,
    soa_y_max: float | None = None,
    soa_p_max: float | None = None,
) -> dict:
    """Compute X-Y trajectory metrics, loop area, and optional SOA violations."""
    tx, vx = _series(t_x, x)
    ty, vy = _series(t_y, y)
    lo = max(float(t_start), float(tx[0]), float(ty[0]))
    hi = min(float(t_stop), float(tx[-1]), float(ty[-1]))
    if not np.isfinite([lo, hi]).all() or lo >= hi:
        raise ValueError("测量区间超出 X/Y 信号公共范围")

    for name, limit in (("soa_x_max", soa_x_max), ("soa_y_max", soa_y_max), ("soa_p_max", soa_p_max)):
        if limit is not None and (not np.isfinite(limit) or limit <= 0.0):
            raise ValueError(f"{name} 必须为正有限数")

    times, xs, ys = _common_grid(tx, vx, ty, vy, lo, hi)
    if len(times) < 2:
        raise ValueError("X/Y 信号在测量区间内样本不足")

    valid = np.isfinite(xs) & np.isfinite(ys)
    if not np.any(valid):
        raise ValueError("X/Y 信号在测量区间内无有限公共样本")

    dt_all = np.diff(times)
    seg_valid = valid[:-1] & valid[1:] & (dt_all > 0.0)
    duration = float(dt_all[seg_valid].sum())
    if duration <= 0.0:
        raise ValueError("X/Y 信号在测量区间内无有效时间跨度")

    xv_fin = xs[valid]
    yv_fin = ys[valid]
    prod_fin = xv_fin * yv_fin

    prod = xs * ys
    p0, p1 = prod[:-1][seg_valid], prod[1:][seg_valid]
    dt = dt_all[seg_valid]
    energy_j = float(np.sum(0.5 * (p0 + p1) * dt))
    p_mean = energy_j / duration

    # Signed area integral: sum 0.5 * (y_k + y_{k+1}) * (x_{k+1} - x_k)
    y0, y1 = ys[:-1][seg_valid], ys[1:][seg_valid]
    x0, x1 = xs[:-1][seg_valid], xs[1:][seg_valid]
    loop_area = float(np.sum(0.5 * (y0 + y1) * (x1 - x0)))

    violation = np.zeros(len(times), dtype=bool)
    if soa_x_max is not None:
        violation |= valid & (np.abs(xs) > float(soa_x_max))
    if soa_y_max is not None:
        violation |= valid & (np.abs(ys) > float(soa_y_max))
    if soa_p_max is not None:
        violation |= valid & (np.abs(prod) > float(soa_p_max))

    soa_violations = int(np.count_nonzero(violation))
    valid_count = int(np.count_nonzero(valid))
    soa_violation_frac = float(soa_violations / valid_count) if valid_count else 0.0

    total_samples = int(len(times))
    if total_samples > max_points and max_points >= 4:
        stride = max(1, total_samples // int(max_points))
        base_idx = np.arange(0, total_samples, stride, dtype=np.int64)
        viol_idx = np.flatnonzero(violation)
        if viol_idx.size > max_points // 2:
            v_stride = max(1, viol_idx.size // (max_points // 2))
            viol_idx = viol_idx[::v_stride]
        keep = np.unique(np.r_[0, base_idx, viol_idx, total_samples - 1])
    else:
        keep = np.arange(total_samples, dtype=np.int64)

    return {
        "x_min": float(xv_fin.min()),
        "x_max": float(xv_fin.max()),
        "x_abs_max": float(np.abs(xv_fin).max()),
        "y_min": float(yv_fin.min()),
        "y_max": float(yv_fin.max()),
        "y_abs_max": float(np.abs(yv_fin).max()),
        "p_min": float(prod_fin.min()),
        "p_max": float(prod_fin.max()),
        "p_abs_max": float(np.abs(prod_fin).max()),
        "p_mean": float(p_mean),
        "energy_j": float(energy_j),
        "loop_area": float(loop_area),
        "duration_s": float(duration),
        "total_samples": total_samples,
        "soa_violations": soa_violations,
        "soa_violation_frac": soa_violation_frac,
        "plot_t": times[keep],
        "plot_x": xs[keep],
        "plot_y": ys[keep],
        "plot_violation": violation[keep],
    }


def compute_cycle_overlay(
    t_sig,
    y_sig,
    t_trig,
    y_trig,
    t_start: float,
    t_stop: float,
    *,
    edge: str = "rising",
    threshold: float | None = None,
    is_step_trig: bool = True,
    pre_frac: float = 0.05,
    post_frac: float = 1.05,
    grid_points: int = 512,
    max_cycles: int = 200,
    min_holdoff_s: float = 0.0,
) -> dict:
    """Align signal cycles to trigger edges and compute persistence envelopes."""
    ts, ys = _series(t_sig, y_sig)
    edges, _opp, level = _trigger_edges(
        t_trig,
        y_trig,
        float(t_start),
        float(t_stop),
        edge=edge,
        threshold=threshold,
        is_step_trig=is_step_trig,
        min_holdoff_s=min_holdoff_s,
    )
    if edges.size < 2:
        raise ValueError("当前区间内触发边沿不足 2 个，无法叠加周期")

    periods = np.diff(edges)
    period_s = float(np.median(periods))
    if not np.isfinite(period_s) or period_s <= 0.0:
        raise ValueError("检测到的周期无效")

    n_cycles = int(edges.size - 1)
    grid_points = max(16, int(grid_points))
    t_rel = np.linspace(-float(pre_frac) * period_s, float(post_frac) * period_s, grid_points)

    query_t = edges[:-1, None] + t_rel[None, :]
    matrix = np.interp(query_t.ravel(), ts, ys, left=np.nan, right=np.nan).reshape(n_cycles, grid_points)

    valid_col = np.isfinite(matrix).any(axis=0)
    env_min = np.full(grid_points, np.nan, dtype=np.float64)
    env_med = np.full(grid_points, np.nan, dtype=np.float64)
    env_max = np.full(grid_points, np.nan, dtype=np.float64)
    if valid_col.any():
        cols = matrix[:, valid_col]
        env_min[valid_col] = np.nanmin(cols, axis=0)
        env_med[valid_col] = np.nanmedian(cols, axis=0)
        env_max[valid_col] = np.nanmax(cols, axis=0)
        spread_max = float(np.nanmax(env_max[valid_col] - env_min[valid_col]))
    else:
        spread_max = float("nan")

    max_cycles = max(1, int(max_cycles))
    if n_cycles > max_cycles:
        sel = np.unique(np.linspace(0, n_cycles - 1, max_cycles).round().astype(np.int64))
    else:
        sel = np.arange(n_cycles, dtype=np.int64)

    jitter_s = float(periods.max() - periods.min())
    jitter_pct = float(100.0 * jitter_s / float(periods.mean())) if periods.mean() > 0 else 0.0

    return {
        "n_cycles": n_cycles,
        "threshold": level,
        "period_s": period_s,
        "freq_hz": 1.0 / period_s,
        "period_jitter_s": jitter_s,
        "period_jitter_pct": jitter_pct,
        "t_rel_s": t_rel,
        "env_min": env_min,
        "env_median": env_med,
        "env_max": env_max,
        "spread_max": spread_max,
        "display_traces": matrix[sel],
        "display_cycle_starts_s": edges[sel],
    }


def _cumulative_integrals(
    t: np.ndarray, y: np.ndarray, is_step: bool
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Prefix sums of valid duration, integral(y dt), and integral(y^2 dt) on intervals."""
    dt = np.diff(t)
    y0 = y[:-1]
    y1 = y[1:]
    if is_step:
        valid = np.isfinite(y0) & (dt > 0.0)
        d_dur = np.where(valid, dt, 0.0)
        d_i1 = np.where(valid, y0 * dt, 0.0)
        d_i2 = np.where(valid, y0 * y0 * dt, 0.0)
    else:
        valid = np.isfinite(y0) & np.isfinite(y1) & (dt > 0.0)
        d_dur = np.where(valid, dt, 0.0)
        d_i1 = np.where(valid, 0.5 * (y0 + y1) * dt, 0.0)
        d_i2 = np.where(valid, (dt / 3.0) * (y0 * y0 + y0 * y1 + y1 * y1), 0.0)
    c_dur = np.r_[0.0, np.cumsum(d_dur)]
    c_i1 = np.r_[0.0, np.cumsum(d_i1)]
    c_i2 = np.r_[0.0, np.cumsum(d_i2)]
    return c_dur, c_i1, c_i2, valid


def _eval_cum(
    t: np.ndarray,
    y: np.ndarray,
    c_dur: np.ndarray,
    c_i1: np.ndarray,
    c_i2: np.ndarray,
    valid: np.ndarray,
    tq: np.ndarray,
    is_step: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate exact cumulative duration, I1, and I2 at arbitrary timestamps ``tq``."""
    n = len(t)
    idx = np.clip(t.searchsorted(tq, side="right") - 1, 0, n - 2)
    t0 = t[idx]
    t1 = t[idx + 1]
    span = t1 - t0
    frac_dt = np.clip(tq - t0, 0.0, span)
    seg_ok = valid[idx] & (span > 0.0) & (frac_dt > 0.0)
    safe_span = np.where(span > 0.0, span, 1.0)
    y0 = y[idx]
    if is_step:
        add_dur = np.where(seg_ok, frac_dt, 0.0)
        add_i1 = np.where(seg_ok, y0 * frac_dt, 0.0)
        add_i2 = np.where(seg_ok, y0 * y0 * frac_dt, 0.0)
    else:
        y1 = y[idx + 1]
        yq = y0 + (y1 - y0) * (frac_dt / safe_span)
        add_dur = np.where(seg_ok, frac_dt, 0.0)
        add_i1 = np.where(seg_ok, 0.5 * (y0 + yq) * frac_dt, 0.0)
        add_i2 = np.where(seg_ok, (frac_dt / 3.0) * (y0 * y0 + y0 * yq + yq * yq), 0.0)
    return c_dur[idx] + add_dur, c_i1[idx] + add_i1, c_i2[idx] + add_i2


def compute_cycle_trends(
    t_sig,
    y_sig,
    t_trig,
    y_trig,
    t_start: float,
    t_stop: float,
    *,
    edge: str = "rising",
    threshold: float | None = None,
    is_step_trig: bool = True,
    is_step_sig: bool = False,
    min_holdoff_s: float = 0.0,
) -> dict:
    """Compute vectorized per-cycle metrics and sub-harmonic oscillation indicators."""
    ts, ys = _series(t_sig, y_sig)
    edges, opp_edges, level = _trigger_edges(
        t_trig,
        y_trig,
        float(t_start),
        float(t_stop),
        edge=edge,
        threshold=threshold,
        is_step_trig=is_step_trig,
        min_holdoff_s=min_holdoff_s,
    )
    if edges.size < 2:
        raise ValueError("当前区间内触发边沿不足 2 个，无法提取逐周期趋势")

    periods = np.diff(edges)
    m = int(periods.size)
    cycle_t = 0.5 * (edges[:-1] + edges[1:])
    freq_hz = np.where(periods > 0.0, 1.0 / periods, np.nan)

    # Exact prefix-sum integration for per-cycle mean and RMS.
    c_dur, c_i1, c_i2, seg_valid = _cumulative_integrals(ts, ys, is_step_sig)
    d_at, i1_at, i2_at = _eval_cum(ts, ys, c_dur, c_i1, c_i2, seg_valid, edges, is_step_sig)
    dur_c = d_at[1:] - d_at[:-1]
    i1_c = i1_at[1:] - i1_at[:-1]
    i2_c = i2_at[1:] - i2_at[:-1]
    ok_c = dur_c > 0.0
    mean_c = np.where(ok_c, i1_c / np.where(ok_c, dur_c, 1.0), np.nan)
    rms_arg = np.where(ok_c, i2_c / np.where(ok_c, dur_c, 1.0), np.nan)
    rms_c = np.sqrt(np.maximum(rms_arg, 0.0))
    rms_c = np.where(ok_c, rms_c, np.nan)

    # Vectorized boundary values for exact cycle extrema.
    if is_step_sig:
        b_idx = np.clip(ts.searchsorted(edges, side="right") - 1, 0, len(ts) - 1)
        y_edge = ys[b_idx]
    else:
        y_edge = np.interp(edges, ts, ys, left=np.nan, right=np.nan)

    # Compute per-cycle peak/valley using interior samples + cycle endpoints.
    lo_idx = ts.searchsorted(edges[:-1], side="left")
    hi_idx = ts.searchsorted(edges[1:], side="right")
    peak_c = np.full(m, np.nan, dtype=np.float64)
    valley_c = np.full(m, np.nan, dtype=np.float64)
    for k in range(m):
        vals_lo = y_edge[k]
        vals_hi = y_edge[k + 1]
        a, b = int(lo_idx[k]), int(hi_idx[k])
        if b > a:
            seg = ys[a:b]
            fin = seg[np.isfinite(seg)]
            p = float(fin.max()) if fin.size else -np.inf
            v = float(fin.min()) if fin.size else np.inf
        else:
            p = -np.inf
            v = np.inf
        if np.isfinite(vals_lo):
            if vals_lo > p:
                p = float(vals_lo)
            if vals_lo < v:
                v = float(vals_lo)
        if np.isfinite(vals_hi):
            if vals_hi > p:
                p = float(vals_hi)
            if vals_hi < v:
                v = float(vals_hi)
        if np.isfinite(p) and np.isfinite(v):
            peak_c[k] = p
            valley_c[k] = v
    p2p_c = peak_c - valley_c

    # Vectorized trigger duty cycle: locate first opposite crossing in each (e_k, e_{k+1}).
    duty_c = np.full(m, np.nan, dtype=np.float64)
    if opp_edges.size:
        pos = opp_edges.searchsorted(edges[:-1], side="right")
        valid_pos = pos < opp_edges.size
        safe_pos = np.clip(pos, 0, opp_edges.size - 1)
        t_opp = opp_edges[safe_pos]
        in_cycle = valid_pos & (t_opp > edges[:-1]) & (t_opp < edges[1:]) & (periods > 0.0)
        duty_c = np.where(in_cycle, (t_opp - edges[:-1]) / np.where(periods > 0.0, periods, 1.0), np.nan)

    # Sub-harmonic (period-doubling) indicator using odd/even peak delta.
    odd_even_delta = None
    subharmonic_ratio = None
    fin_peaks = np.isfinite(peak_c)
    if m >= 4 and fin_peaks.all():
        n_pairs = m // 2
        pair_diff = np.abs(peak_c[1 : 2 * n_pairs : 2] - peak_c[0 : 2 * n_pairs : 2])
        odd_even_delta = float(np.median(pair_diff))
        med_p2p = float(np.nanmedian(p2p_c))
        denom = max(med_p2p, 1e-12) if np.isfinite(med_p2p) else 1.0
        subharmonic_ratio = float(odd_even_delta / denom)

    summary = {
        "n_cycles": m,
        "threshold": level,
        "freq_median_hz": float(np.nanmedian(freq_hz)) if np.isfinite(freq_hz).any() else None,
        "period_median_s": float(np.nanmedian(periods)) if np.isfinite(periods).any() else None,
        "peak_max": float(np.nanmax(peak_c)) if np.isfinite(peak_c).any() else None,
        "valley_min": float(np.nanmin(valley_c)) if np.isfinite(valley_c).any() else None,
        "mean_avg": float(np.nanmean(mean_c)) if np.isfinite(mean_c).any() else None,
        "p2p_max": float(np.nanmax(p2p_c)) if np.isfinite(p2p_c).any() else None,
        "duty_mean": float(np.nanmean(duty_c)) if np.isfinite(duty_c).any() else None,
        "odd_even_peak_delta": odd_even_delta,
        "subharmonic_ratio": subharmonic_ratio,
    }

    return {
        "cycle_t": cycle_t,
        "edges_s": edges,
        "metrics": {
            "peak": peak_c,
            "valley": valley_c,
            "mean": mean_c,
            "rms": rms_c,
            "p2p": p2p_c,
            "duty": duty_c,
            "freq_hz": freq_hz,
        },
        "summary": summary,
    }


def make_trend_signal(
    base_signal: Signal,
    metric_key: str,
    cycle_t: np.ndarray,
    values: np.ndarray,
    *,
    unit: str = "",
    label: str | None = None,
) -> Signal:
    """Create a virtual ``Signal`` representing a cycle-by-cycle trend series."""
    t_arr = np.asarray(cycle_t, dtype=np.float64)
    v_arr = np.asarray(values, dtype=np.float64)
    base_col = base_signal.column.rsplit(".", 1)[-1]
    col = f"{base_col}_{metric_key}"
    base_label = base_signal.describe().get("label", base_col)
    display_label = label or f"{base_label} [{metric_key}]"
    source = Source(
        path=base_signal.source.path,
        key="trend",
        group="逐周期趋势",
        step=False,
        labels={col: display_label},
        units={col: unit},
    )
    return Signal(source=source, column=col, _time=t_arr, _value=v_arr)
