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
