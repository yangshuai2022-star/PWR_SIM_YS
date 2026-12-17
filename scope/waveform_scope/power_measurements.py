"""Measurements on recorded waveform samples, with time expressed in seconds."""

import numpy as np


def _series(t, y):
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    if t.ndim != 1 or t.shape != y.shape or len(t) < 2:
        raise ValueError("Expected at least two paired time and signal samples")
    if not np.isfinite(t).all() or np.any(t[1:] < t[:-1]) or t[0] == t[-1]:
        raise ValueError("Time must be finite, nondecreasing, and span a positive interval")
    return t, y


def cursor_metrics(t, y, t_a, t_b):
    """Return signed B−A differences and the reciprocal of the absolute spacing."""
    t, y = _series(t, y)
    if not np.isfinite([t_a, t_b]).all():
        raise ValueError("Cursor times must be finite")
    ya, yb = np.interp([t_a, t_b], t, y, left=np.nan, right=np.nan)
    dt = float(t_b - t_a)
    return {"dt_s": dt, "freq_hz": 1.0 / abs(dt) if dt else None,
            "ya": float(ya), "yb": float(yb), "dy": float(yb - ya)}


def window_power_stats(t, y, t_start, t_stop, is_step=False):
    """Integrate linear segments or right-continuous holds over the recorded window.

    Gaps with nonfinite values contribute no duration. Duty uses the midpoint of
    the window extrema, with a defined result for constant 0/1 captures.
    """
    t, y = _series(t, y)
    if not np.isfinite([t_start, t_stop]).all() or t_start >= t_stop:
        raise ValueError("Measurement requires an increasing finite time window")
    lo = np.maximum(t[:-1], t_start)
    hi = np.minimum(t[1:], t_stop)
    valid = (hi > lo) & np.isfinite(y[:-1])
    if not is_step:
        valid &= np.isfinite(y[1:])
    width = hi[valid] - lo[valid]
    duration = width.sum()
    if not duration:
        raise ValueError("No finite signal intervals in the measurement window")
    left = y[:-1][valid]
    right = left
    if not is_step:
        slope = (y[1:][valid] - left) / (t[1:][valid] - t[:-1][valid])
        right = left + slope * (hi[valid] - t[:-1][valid])
        left = left + slope * (lo[valid] - t[:-1][valid])

    samples = y[(t >= t_start) & (t <= t_stop) & np.isfinite(y)]
    minimum = min(left.min(), right.min(), samples.min(initial=np.inf))
    maximum = max(left.max(), right.max(), samples.max(initial=-np.inf))
    avg = np.dot(width, 0.5 * (left + right)) / duration
    rms = np.sqrt(np.dot(width, (left * left + left * right + right * right) / 3) / duration)

    duty = None
    if maximum > minimum:
        threshold = 0.5 * (minimum + maximum)
        low, high = np.minimum(left, right), np.maximum(left, right)
        fraction = (low >= threshold).astype(float)
        crosses = (low < threshold) & (threshold < high)
        fraction[crosses] = (high[crosses] - threshold) / (high[crosses] - low[crosses])
        duty = float(np.dot(width, fraction) / duration)
    elif minimum in (0, 1):
        duty = float(minimum)
    return {"avg": float(avg), "rms": float(rms), "min": float(minimum), "max": float(maximum),
            "p2p": float(maximum - minimum), "duty_high_frac": duty}


def _uniform_values(t, y, start, period, size, is_step):
    query = start + np.arange(size) * (period / size)
    if is_step:
        return y[t.searchsorted(query, side="right") - 1]
    return np.interp(query, t, y)


def _fundamental(spectrum, duration):
    peak = int(np.argmax(spectrum[1:])) + 1
    if peak >= spectrum.size - 1:
        return peak / duration
    left, center, right = np.log(np.maximum(spectrum[peak - 1:peak + 2], np.finfo(float).tiny))
    curvature = left - 2 * center + right
    offset = 0.5 * (left - right) / curvature if curvature < 0 else 0.0
    return (peak + offset) / duration


def _refine_short_window(values, cycles, max_harmonics):
    if len(values) < 32 or not 0.75 <= cycles < 6:
        return cycles

    # With few cycles the two sides of the Hann spectrum can overlap near DC.
    # Fit a local frequency with DC, sine and cosine terms to reduce that bias.
    stride = max(1, len(values) // 512)
    phase = 2 * np.pi * np.arange(0, len(values), stride) / len(values)
    lower, upper = cycles - 0.4, cycles + 0.4
    last = min(3, max_harmonics, (phase.size - 1) // (2 * int(np.ceil(upper))))
    orders = np.arange(1, last + 1)
    angles = phase[:, None] * orders
    samples = values[::stride]

    def error(trial):
        model = np.column_stack((np.ones(phase.size), np.sin(angles * trial), np.cos(angles * trial)))
        fit = np.linalg.lstsq(model, samples, rcond=None)[0]
        return np.linalg.norm(samples - model @ fit)

    step = 0.1
    best = min((error(trial), trial) for trial in np.linspace(lower, upper, 9))
    while step >= 1e-6:
        neighbor = min((error(trial), trial) for trial in np.clip([best[1] - step, best[1] + step], lower, upper))
        if neighbor < best:
            best = neighbor
        else:
            step *= 0.5
    return best[1]


def compute_fft_thd(t, y, f_fund_hz=None, max_harmonics=10, *, is_step=False):
    """Return a one-sided Hann amplitude spectrum in dB re 1 and THD in percent.

    The inferred fundamental is the strongest AC component. THD uses integer
    fundamental cycles and only harmonics below the resampled Nyquist frequency.
    If the window cannot resolve a fundamental or its second harmonic, THD is None.
    """
    t, y = _series(t, y)
    if not np.isfinite(y).all():
        raise ValueError("FFT requires finite signal samples throughout the window")
    if not isinstance(max_harmonics, (int, np.integer)) or max_harmonics < 2:
        raise ValueError("max_harmonics must be an integer of at least 2")
    if f_fund_hz is not None and (not np.isfinite(f_fund_hz) or f_fund_hz <= 0):
        raise ValueError("Fundamental frequency must be positive and finite")
    samples = int(np.count_nonzero(t[1:] > t[:-1])) + 1
    if samples < (2 if is_step else 8):
        raise ValueError("Too few distinct samples for FFT")
    size = min(131072, max(256, 16 * samples) if is_step else samples - 1)
    duration = t[-1] - t[0]
    values = _uniform_values(t, y, t[0], duration, size, is_step)
    window = np.hanning(size + 1)[:-1]
    dc = np.dot(values, window) / window.sum()
    # Zero padding improves peak location without changing the spectral resolution.
    padded_size = 4 * size
    spectrum = np.abs(np.fft.rfft((values - dc) * window, n=padded_size)) * (2 / window.sum())
    freqs = np.fft.rfftfreq(padded_size, duration / size)
    if f_fund_hz is None and np.ptp(values) > 0:
        peak = _fundamental(spectrum, 4 * duration)
        f_fund_hz = _refine_short_window(values, peak * duration, max_harmonics) / duration
    spectrum[0] = abs(dc)
    spectrum[-1] *= 0.5
    mag_db = 20 * np.log10(np.maximum(spectrum, np.finfo(float).tiny))

    thd = None
    if f_fund_hz is not None and 2 * f_fund_hz < freqs[-1]:
        cycles = int(np.floor(duration * f_fund_hz + 1e-3))
        if cycles >= 1 and np.ptp(values) > 0:
            # Keep a near-integer window intact when its frequency was peak-estimated.
            period = min(duration, cycles / f_fund_hz)
            count = max(2, round(size * period / duration))
            grid = _uniform_values(t, y, t[0] + (duration - period) / 2, period, count, is_step)
            harmonic_spectrum = np.abs(np.fft.rfft(grid - grid.mean()))
            last = min(max_harmonics, (count - 1) // (2 * cycles))
            fundamental = harmonic_spectrum[cycles]
            if last >= 2 and fundamental > np.finfo(float).eps * count * np.max(np.abs(grid)):
                harmonics = harmonic_spectrum[2 * cycles:(last + 1) * cycles:cycles]
                thd = float(100 * np.linalg.norm(harmonics) / fundamental)
    return freqs, mag_db, None if f_fund_hz is None else float(f_fund_hz), thd


def harmonic_components(t, y, f_fund_hz, max_harmonics=10, *, is_step=False):
    """Return integer-cycle harmonic amplitudes as a percentage of the fundamental."""
    t, y = _series(t, y)
    if not np.isfinite(y).all():
        raise ValueError("FFT requires finite signal samples throughout the window")
    if not np.isfinite(f_fund_hz) or f_fund_hz <= 0:
        raise ValueError("Fundamental frequency must be positive and finite")
    if not isinstance(max_harmonics, (int, np.integer)) or max_harmonics < 2:
        raise ValueError("max_harmonics must be an integer of at least 2")
    duration = t[-1] - t[0]
    cycles = int(np.floor(duration * f_fund_hz + 1e-3))
    if cycles < 1:
        raise ValueError("窗口不足一个基波周期")
    samples = int(np.count_nonzero(t[1:] > t[:-1])) + 1
    size = min(131072, max(256, 16 * samples) if is_step else samples - 1)
    period = min(duration, cycles / f_fund_hz)
    count = max(2, round(size * period / duration))
    grid = _uniform_values(t, y, t[0] + (duration - period) / 2, period, count, is_step)
    spectrum = np.abs(np.fft.rfft(grid - grid.mean()))
    last = min(max_harmonics, (count - 1) // (2 * cycles))
    fundamental = spectrum[cycles]
    if last < 1 or fundamental <= np.finfo(float).eps * count * np.max(np.abs(grid)):
        raise ValueError("无法从该窗口解析基波")
    rows = []
    for order in range(1, last + 1):
        component = spectrum[order * cycles]
        rows.append({
            "order": order,
            "frequency_hz": float(f_fund_hz * order),
            "amplitude": float(2.0 * component / count),
            "percent_of_fundamental": float(100.0 * component / fundamental),
        })
    return rows


def _level(y, threshold=None):
    if threshold is not None:
        return float(threshold)
    finite = y[np.isfinite(y)]
    if not finite.size:
        return 0.5
    low, high = float(finite.min()), float(finite.max())
    if high > low:
        return 0.5 * (low + high)
    return 0.5 if low in (0.0, 1.0) else low


def _crossing_times(t, y, threshold, is_step):
    t, y = _series(t, y)
    valid = np.isfinite(y[:-1]) & np.isfinite(y[1:])
    y0, y1 = y[:-1], y[1:]
    rising = valid & (y0 <= threshold) & (y1 > threshold)
    falling = valid & (y0 > threshold) & (y1 <= threshold)
    t0, t1 = t[:-1], t[1:]
    if is_step:
        rise_t = t1[rising]
        fall_t = t1[falling]
    else:
        delta = y1 - y0
        safe = np.where(delta != 0.0, delta, 1.0)
        frac = (threshold - y0) / safe
        rise_t = t0[rising] + frac[rising] * (t1[rising] - t0[rising])
        fall_t = t0[falling] + frac[falling] * (t1[falling] - t0[falling])
    return rise_t, fall_t


def switching_metrics(t, y, t_start=None, t_stop=None, *, is_step=False, threshold=None):
    """Switching frequency/duty/edge counts for a periodic step or analog signal."""
    t, y = _series(t, y)
    lower = float(t[0] if t_start is None else t_start)
    upper = float(t[-1] if t_stop is None else t_stop)
    if not np.isfinite([lower, upper]).all() or lower >= upper:
        raise ValueError("Measurement requires an increasing finite time window")
    start = max(0, int(t.searchsorted(lower)) - 1)
    stop = min(len(t), int(t.searchsorted(upper, side="right")) + 1)
    tt, yy = t[start:stop], y[start:stop]
    level = _level(yy, threshold)
    rise, fall = _crossing_times(tt, yy, level, is_step)
    rise = rise[(rise >= lower) & (rise <= upper)]
    fall = fall[(fall >= lower) & (fall <= upper)]
    stats = window_power_stats(tt, yy, lower, upper, is_step)
    periods = np.diff(rise)
    frequency = float(1.0 / np.median(periods)) if periods.size else None
    pulse_widths = []
    duties = []
    for up_time in rise:
        later = fall[fall > up_time]
        if later.size:
            pulse_widths.append(float(later[0] - up_time))
    for index in range(max(0, len(rise) - 1)):
        up_time, next_up = rise[index], rise[index + 1]
        later = fall[(fall > up_time) & (fall < next_up)]
        if later.size:
            duties.append(float((later[0] - up_time) / (next_up - up_time)))
    result = dict(stats)
    result.update({
        "threshold": level, "rising_edges": int(rise.size), "falling_edges": int(fall.size),
        "period_s": float(np.median(periods)) if periods.size else None,
        "frequency_hz": frequency,
        "frequency_mean_hz": float(1.0 / periods.mean()) if periods.size else None,
        "min_period_s": float(periods.min()) if periods.size else None,
        "max_period_s": float(periods.max()) if periods.size else None,
        "period_jitter_s": float(periods.max() - periods.min()) if periods.size else None,
        "period_jitter_pct": float(100.0 * (periods.max() - periods.min()) / periods.mean())
        if periods.size else None,
        "min_pulse_s": min(pulse_widths) if pulse_widths else None,
        "max_pulse_s": max(pulse_widths) if pulse_widths else None,
        "duty_min": min(duties) if duties else None,
        "duty_max": max(duties) if duties else None,
        "duty_mean": float(np.mean(duties)) if duties else None,
        "rising_times_s": rise, "falling_times_s": fall,
    })
    return result


def _state_at(t, y, threshold, time_s):
    index = int(t.searchsorted(time_s, side="right")) - 1
    if index < 0:
        index = 0
    value = y[index]
    return bool(np.isfinite(value) and value > threshold)


def gate_pair_metrics(t_high, y_high, t_low, y_low, t_start, t_stop):
    """Dead-time and overlap of a complementary/high-low gate pair."""
    th_t, th_y = _series(t_high, y_high)
    tl_t, tl_y = _series(t_low, y_low)
    lower, upper = float(t_start), float(t_stop)
    if not np.isfinite([lower, upper]).all() or lower >= upper:
        raise ValueError("Measurement requires an increasing finite time window")
    high_level = _level(th_y)
    low_level = _level(tl_y)
    events = []
    for which, (t, y, level) in enumerate(((th_t, th_y, high_level), (tl_t, tl_y, low_level))):
        start = max(0, int(t.searchsorted(lower)) - 1)
        stop = min(len(t), int(t.searchsorted(upper, side="right")) + 1)
        tt, yy = t[start:stop], y[start:stop]
        rise, fall = _crossing_times(tt, yy, level, True)
        events.extend((float(item), which, 1) for item in rise if lower < item <= upper)
        events.extend((float(item), which, 0) for item in fall if lower < item <= upper)
    events.sort(key=lambda item: (item[0], item[1]))
    high_state = _state_at(th_t, th_y, high_level, lower)
    low_state = _state_at(tl_t, tl_y, low_level, lower)
    overlap = 0.0
    both_low = 0.0
    deadtime = []
    overlaps = []
    last = lower
    for time_s, which, state in events:
        if time_s > last:
            delta = time_s - last
            if high_state and low_state:
                overlap += delta
                overlaps.append(delta)
            elif not high_state and not low_state:
                both_low += delta
                deadtime.append(delta)
            last = time_s
        if which == 0:
            high_state = bool(state)
        else:
            low_state = bool(state)
    if upper > last:
        delta = upper - last
        if high_state and low_state:
            overlap += delta
            overlaps.append(delta)
        elif not high_state and not low_state:
            both_low += delta
            deadtime.append(delta)
    return {
        "high_level": high_level, "low_level": low_level,
        "deadtime_min_s": min(deadtime) if deadtime else None,
        "deadtime_mean_s": float(np.mean(deadtime)) if deadtime else None,
        "deadtime_max_s": max(deadtime) if deadtime else None,
        "deadtime_intervals": len(deadtime),
        "both_low_s": both_low,
        "overlap_s": overlap,
        "overlap_intervals": len(overlaps),
    }


def pair_power_metrics(t_voltage, v_voltage, t_current, i_current, t_start, t_stop):
    """Integrate instantaneous v*i over a window and return energy/mean power."""
    tv, vv = _series(t_voltage, v_voltage)
    ti, ii = _series(t_current, i_current)
    lower = max(float(t_start), float(tv[0]), float(ti[0]))
    upper = min(float(t_stop), float(tv[-1]), float(ti[-1]))
    if not np.isfinite([lower, upper]).all() or lower >= upper:
        raise ValueError("测量区间超出电压/电流信号公共范围")
    vm = (tv >= lower) & (tv <= upper)
    im = (ti >= lower) & (ti <= upper)
    times = np.unique(np.r_[tv[vm], ti[im]])
    if len(times) < 2:
        raise ValueError("电压/电流信号在测量区间内样本不足")
    v = np.interp(times, tv, vv, left=np.nan, right=np.nan)
    i = np.interp(times, ti, ii, left=np.nan, right=np.nan)
    power = v * i
    interval = np.isfinite(power[:-1]) & np.isfinite(power[1:])
    dt = np.diff(times)[interval]
    duration = float(dt.sum())
    if duration <= 0.0:
        raise ValueError("电压/电流信号在测量区间内没有有效重叠样本")
    p0, p1 = power[:-1][interval], power[1:][interval]
    energy = float(np.sum(0.5 * (p0 + p1) * dt))
    v0, v1 = v[:-1][interval], v[1:][interval]
    i0, i1 = i[:-1][interval], i[1:][interval]
    rms_v = float(np.sqrt(np.sum(0.5 * (v0 * v0 + v1 * v1) * dt) / duration))
    rms_i = float(np.sqrt(np.sum(0.5 * (i0 * i0 + i1 * i1) * dt) / duration))
    return {
        "avg_power_w": energy / duration,
        "energy_j": energy,
        "duration_s": duration,
        "rms_v": rms_v,
        "rms_i": rms_i,
    }


def _fundamental_estimate(t, y, lower, upper, is_step=False):
    start = max(0, int(t.searchsorted(lower)) - 1)
    stop = min(len(t), int(t.searchsorted(upper, side="right")) + 1)
    if stop - start < 2:
        return None
    try:
        _freqs, _mag, fundamental, _thd = compute_fft_thd(
            t[start:stop], y[start:stop], None, 10, is_step=is_step)
    except ValueError:
        return None
    return fundamental


def phase_power_metrics(t_voltage, v_voltage, t_current, i_current, t_start, t_stop,
                        f_fund_hz=None, *, is_step_voltage=False, is_step_current=False):
    """Active/apparent power, power factor and fundamental V-I phase difference."""
    tv, vv = _series(t_voltage, v_voltage)
    ti, ii = _series(t_current, i_current)
    pair = pair_power_metrics(tv, vv, ti, ii, t_start, t_stop)
    lower = max(float(t_start), float(tv[0]), float(ti[0]))
    upper = min(float(t_stop), float(tv[-1]), float(ti[-1]))
    fundamental = f_fund_hz
    if fundamental is None:
        candidates = [
            _fundamental_estimate(ti, ii, lower, upper, is_step_current),
            _fundamental_estimate(tv, vv, lower, upper, is_step_voltage),
        ]
        fundamental = next((item for item in candidates if item is not None), None)
    apparent = pair["rms_v"] * pair["rms_i"]
    result = dict(pair)
    result.update({
        "fundamental_hz": None if fundamental is None else float(fundamental),
        "apparent_va": float(apparent),
        "power_factor": float(pair["avg_power_w"] / apparent) if apparent > 1e-15 else None,
        "phase_v_deg": None, "phase_i_deg": None, "phase_diff_deg": None,
        "fundamental_amplitude_v": None, "fundamental_amplitude_i": None,
    })
    if fundamental is None or fundamental <= 0 or upper <= lower:
        return result
    count = 4096
    duration = upper - lower
    times = lower + np.arange(count) * (duration / count)
    v_grid = _uniform_values(tv, vv, lower, duration, count, is_step_voltage)
    i_grid = _uniform_values(ti, ii, lower, duration, count, is_step_current)
    angle = 2.0 * np.pi * fundamental * (times - lower)
    design = np.column_stack((np.ones(count), np.sin(angle), np.cos(angle)))
    coef_v = np.linalg.lstsq(design, v_grid, rcond=None)[0]
    coef_i = np.linalg.lstsq(design, i_grid, rcond=None)[0]
    phase_v = float(np.arctan2(coef_v[2], coef_v[1]))
    phase_i = float(np.arctan2(coef_i[2], coef_i[1]))
    difference = np.arctan2(np.sin(phase_v - phase_i), np.cos(phase_v - phase_i))
    result.update({
        "phase_v_deg": float(np.degrees(phase_v)),
        "phase_i_deg": float(np.degrees(phase_i)),
        "phase_diff_deg": float(np.degrees(difference)),
        "fundamental_amplitude_v": float(np.hypot(coef_v[1], coef_v[2])),
        "fundamental_amplitude_i": float(np.hypot(coef_i[1], coef_i[2])),
    })
    return result


def switching_loss_metrics(t_voltage, v_voltage, t_current, i_current,
                           t_gate, gate, t_start, t_stop, edge_window_s):
    """Approximate V*I energy split into on/off edge windows and conduction."""
    tv, vv = _series(t_voltage, v_voltage)
    ti, ii = _series(t_current, i_current)
    tg, gg = _series(t_gate, gate)
    lower = max(float(t_start), float(tv[0]), float(ti[0]), float(tg[0]))
    upper = min(float(t_stop), float(tv[-1]), float(ti[-1]), float(tg[-1]))
    if not np.isfinite([lower, upper, edge_window_s]).all() or lower >= upper:
        raise ValueError("测量区间或边沿窗口无效")
    if edge_window_s <= 0:
        raise ValueError("边沿窗口必须为正")
    vm = (tv >= lower) & (tv <= upper)
    im = (ti >= lower) & (ti <= upper)
    gm = (tg >= lower) & (tg <= upper)
    times = np.unique(np.r_[tv[vm], ti[im], tg[gm]])
    if len(times) < 2:
        raise ValueError("电压/电流/门极信号公共样本不足")
    voltage = np.interp(times, tv, vv, left=np.nan, right=np.nan)
    current = np.interp(times, ti, ii, left=np.nan, right=np.nan)
    gate_index = np.clip(tg.searchsorted(times, side="right") - 1, 0, len(tg) - 1)
    level = _level(gg)
    state = gg[gate_index] > level
    start = max(0, int(tg.searchsorted(lower)) - 1)
    stop = min(len(tg), int(tg.searchsorted(upper, side="right")) + 1)
    rise, fall = _crossing_times(tg[start:stop], gg[start:stop], level, True)
    rise = rise[(rise >= lower) & (rise <= upper)]
    fall = fall[(fall >= lower) & (fall <= upper)]
    edges = np.r_[rise, fall]
    kinds = np.r_[np.ones(rise.size, dtype=int), np.zeros(fall.size, dtype=int)]
    order = np.argsort(edges)
    edges, kinds = edges[order], kinds[order]
    middle = 0.5 * (times[:-1] + times[1:])
    category = np.where(state[:-1], 1, 0)
    if edges.size:
        left = np.clip(np.searchsorted(edges, middle, side="right") - 1, 0, edges.size - 1)
        right = np.clip(left + 1, 0, edges.size - 1)
        left_distance = np.abs(middle - edges[left])
        right_distance = np.abs(middle - edges[right])
        nearest = np.where(left_distance <= right_distance, left, right)
        near = np.minimum(left_distance, right_distance) <= edge_window_s
        category[near] = np.where(kinds[nearest[near]] == 1, 2, 3)
    power = voltage * current
    interval = np.isfinite(power[:-1]) & np.isfinite(power[1:])
    dt = np.diff(times)
    duration = float(dt[interval].sum())
    if duration <= 0:
        raise ValueError("测量区间内没有有效的 V×I 重叠样本")
    p0, p1 = power[:-1], power[1:]
    energy = {}
    for code, name in ((0, "offstate"), (1, "cond"), (2, "on_edge"), (3, "off_edge")):
        mask = interval & (category == code)
        energy[name] = float(np.sum(0.5 * (p0[mask] + p1[mask]) * dt[mask]))
    total = float(sum(energy.values()))
    cycles = int(rise.size)
    result = {
        "energy_j": total,
        "avg_power_w": total / duration,
        "duration_s": duration,
        "cycles": cycles,
        "edge_window_s": float(edge_window_s),
        "on_edge_energy_j": energy["on_edge"],
        "off_edge_energy_j": energy["off_edge"],
        "cond_energy_j": energy["cond"],
        "offstate_energy_j": energy["offstate"],
        "eon_j": energy["on_edge"] / cycles if cycles else None,
        "eoff_j": energy["off_edge"] / cycles if cycles else None,
        "econd_j": energy["cond"] / cycles if cycles else None,
        "eoffstate_j": energy["offstate"] / cycles if cycles else None,
    }
    return result
