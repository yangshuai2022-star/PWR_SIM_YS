"""Time-domain measurements for recorded, piecewise-linear simulation data."""

import numpy as np


def conduction_analysis(t, il, window):
    """Heuristic near-zero dwell classification; never substitute another window.

    The percentage measures elapsed time, not sample density. The existing
    threshold policy is retained; it is not a topology-independent proof of
    conduction mode. A trace entirely inside the near-zero band is UNKNOWN.
    """
    t, il = np.asarray(t, dtype=float), np.asarray(il, dtype=float)
    lo, hi = window
    if (t.ndim != 1 or t.shape != il.shape or t.size < 4
            or not np.isfinite([lo, hi]).all() or lo >= hi
            or not np.isfinite(t).all() or not np.isfinite(il).all()
            or np.any(t[1:] < t[:-1]) or t[0] > lo or t[-1] < hi):
        return "UNKNOWN", 0.0
    left = np.maximum(t[:-1], lo)
    right = np.minimum(t[1:], hi)
    use = right > left
    if np.count_nonzero(use) < 3:
        return "UNKNOWN", 0.0
    dt = t[1:][use] - t[:-1][use]
    width = right[use] - left[use]
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        a0, b0 = il[:-1][use], il[1:][use]
        slope = b0 - a0
        a = a0 + slope * ((left[use] - t[:-1][use]) / dt)
        b = a0 + slope * ((right[use] - t[:-1][use]) / dt)
        if not np.isfinite(a).all() or not np.isfinite(b).all():
            return "UNKNOWN", 0.0
        peak = float(max(np.max(np.abs(a)), np.max(np.abs(b))))
        band = max(0.02 * peak, 0.05)
        if peak <= band:
            return "UNKNOWN", 100.0
        delta = b - a
        fraction = (np.abs(a) <= band).astype(float)
        moving = delta != 0.0
        u = (-band - a[moving]) / delta[moving]
        v = (band - a[moving]) / delta[moving]
        fraction[moving] = np.clip(np.maximum(u, v), 0.0, 1.0) - np.clip(np.minimum(u, v), 0.0, 1.0)
        pct = float(100.0 * np.dot(width, fraction) / (hi - lo))
    if not np.isfinite(pct):
        return "UNKNOWN", 0.0
    pct = min(100.0, max(0.0, pct))
    mode = "DCM" if pct >= 5.0 else "BCM" if pct >= 0.5 else "CCM"
    return mode, round(pct, 2)
