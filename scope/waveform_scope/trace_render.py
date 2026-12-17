"""Display-side waveform reconstruction for the waveform scope.

This mirrors how a digital oscilloscope turns acquired samples into a display
trace:

* **peak detect / min-max envelope**: when more samples are visible than the
  screen can resolve, keep both the minimum and the maximum of each time bucket
  (handled by :mod:`waveform_scope.scope_data`);
* **sin(x)/x interpolation**: when an analog trace is zoomed enough that the
  samples are visibly separated, reconstruct the band-limited curve with a
  Blackman-windowed sinc rather than a polyline;
* **linear fallback for edges**: a pulse/square transition is not band-limited;
  sinc reconstruction rings near it, so a segment with a hard edge is drawn
  linearly (the same choice digital scopes offer as ``linear`` interpolation);
* **raw sample markers**: the acquired samples are preserved as dots so the
  user can always tell measured points from interpolated display points;
* **step/binary signals** are never sinc-interpolated; the caller keeps the
  zero-order-hold/step drawing.

The returned geometry is only for display. Measurements, cursor values and
exports continue to use the acquired samples and documented linear/step
conventions.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# A 17-tap Blackman-windowed sinc measured ~1e-4 peak error on a 100 kHz sine
# sampled at 5..50 samples/cycle (well inside the Nyquist region), versus
# ~0.18..0.002 peak error for linear interpolation.  See
# benchmarks/test_scope_interpolation.py for the regression.
SINC_HALF_WIDTH = 8
MIN_SINC_PIXELS = 0.75
MAX_SINC_POINTS = 4096


@dataclass(frozen=True)
class DisplayTrace:
    """Rendered trace geometry and how it was produced."""

    x: np.ndarray
    y: np.ndarray
    connect: np.ndarray
    method: str
    used_sinc: bool
    edge_fallback: bool
    segments: int


def blackman_sinc(u: np.ndarray, half_width: int = SINC_HALF_WIDTH) -> np.ndarray:
    """Windowed sinc kernel: ``sinc(u) * Blackman(u / half_width)``."""
    values = np.asarray(u, dtype=float)
    u_clipped = np.clip(values / float(half_width), -1.0, 1.0)
    window = (0.42 + 0.5 * np.cos(np.pi * u_clipped)
              + 0.08 * np.cos(2.0 * np.pi * u_clipped))
    kernel = np.sinc(values) * window
    return np.where(np.abs(values) <= half_width, kernel, 0.0)


def _median_spacing(x: np.ndarray) -> float:
    if len(x) < 2:
        return 0.0
    differences = np.diff(x)
    finite = differences[np.isfinite(differences) & (differences > 0.0)]
    return float(np.median(finite)) if finite.size else 0.0


def _is_uniform_grid(x: np.ndarray, max_ratio: float = 1.5) -> bool:
    """True when sample spacings are nearly uniform (valid for uniform sinc)."""
    if len(x) < 4:
        return False
    differences = np.diff(x)
    finite = differences[np.isfinite(differences) & (differences > 0.0)]
    if finite.size < 3:
        return False
    min_dx = float(finite.min())
    max_dx = float(finite.max())
    return min_dx > 0.0 and (max_dx / min_dx) <= max_ratio


def has_hard_edge(y: np.ndarray) -> bool:
    """True when a segment looks like a pulse/square/multi-level step transition.

    A sine sampled at a few points per cycle has smoothly varying adjacent
    differences; a real edge has one jump much larger than its neighbours.
    Sparse square waves (where every transition looks equally steep) are also
    detected by the median-jump heuristic.
    """
    values = np.asarray(y, dtype=float)
    finite = values[np.isfinite(values)]
    if finite.size < 4:
        return False
    span = float(finite.max() - finite.min())
    if not np.isfinite(span) or span <= 0.0:
        return False
    jump = np.abs(np.diff(values))
    finite_jump = jump[np.isfinite(jump)]
    if not finite_jump.size:
        return False
    # A square wave sampled just above Nyquist has mostly full-scale jumps.
    if float(np.median(finite_jump)) > 0.85 * span:
        return True
    # Ignore the first/last interval: a sine that ends near a peak naturally
    # has one large jump next to a near-zero one, and a segment cut out of a
    # longer record has no context on that side.
    large = jump >= 0.55 * span
    # Two adjacent large jumps are a one-sample spike/narrow pulse.
    if np.any(large[:-1] & large[1:]):
        return True
    # An isolated step (2-level or multi-level PWM): the jump is at least 8x
    # both neighbouring slopes, which cannot happen on a band-limited sine.
    candidates = np.flatnonzero(jump >= 0.25 * span)
    candidates = candidates[(candidates > 0) & (candidates < len(jump) - 1)]
    for index in candidates:
        if not np.isfinite(jump[index]):
            continue
        left, right = jump[index - 1], jump[index + 1]
        if (np.isfinite(left) and np.isfinite(right)
                and left <= jump[index] / 8.0 and right <= jump[index] / 8.0):
            return True
    return False


def sinc_interpolate(x, y, xq, half_width: int = SINC_HALF_WIDTH) -> np.ndarray:
    """Evaluate a Blackman-windowed sinc reconstruction at ``xq``.

    ``x`` must be increasing; ``y`` may contain nonfinite values, which are
    excluded from the local sum.  The kernel width is reduced for short
    segments, and queries without enough support fall back to linear
    interpolation so that trace boundaries never explode.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    xq = np.asarray(xq, dtype=float)
    linear = np.interp(xq, x, y, left=np.nan, right=np.nan)
    if x.size < 3:
        return linear
    spacing = _median_spacing(x)
    if spacing <= 0.0:
        return linear
    width = min(int(half_width), max(2, (x.size - 2) // 2))
    center = np.searchsorted(x, xq, side="right") - 1
    offsets = np.arange(-width, width + 1)
    raw = center[:, None] + offsets[None, :]
    valid = (raw >= 0) & (raw < x.size)
    index = np.where(valid, raw, 0)
    scaled = (xq[:, None] - x[index]) / spacing
    weights = np.where(valid & (np.abs(scaled) <= width),
                       blackman_sinc(scaled, width), 0.0)
    weight_sum = weights.sum(axis=1)
    reconstructed = (weights * y[index]).sum(axis=1) / np.where(
        np.abs(weight_sum) > 1e-12, weight_sum, 1.0)
    # Only evaluate where the full kernel has acquired samples on both sides;
    # normalising a partial window is not reliable at record/segment edges.
    # The caller keeps context samples around the view so the visible interior
    # gets full support.
    support = ((center - width >= 0) & (center + width < x.size)
               & (np.abs(weight_sum) >= 0.35))
    return np.where(support & np.isfinite(reconstructed), reconstructed, linear)


def _contiguous_segments(x: np.ndarray, y: np.ndarray, gap_limit: float):
    """Yield (start, stop, break_before) for finite, reasonably dense runs."""
    segments = []
    start = 0
    count = len(x)
    for index in range(1, count + 1):
        boundary = index == count
        if not boundary:
            dx = x[index] - x[index - 1]
            boundary = (not np.isfinite(y[index - 1]) or not np.isfinite(y[index])
                        or not np.isfinite(dx) or dx > gap_limit or dx <= 0.0)
        if boundary:
            if index - start >= 1 and np.isfinite(y[start:index]).any():
                segments.append((start, index, start > 0))
            start = index
    return segments


def build_display_trace(x, y, lower, upper, pixel_width, *, samples=None, sinc=True,
                        half_width: int = SINC_HALF_WIDTH,
                        min_pixels: float = MIN_SINC_PIXELS,
                        max_points: int = MAX_SINC_POINTS) -> DisplayTrace:
    """Build analog display geometry from one visible sample window.

    ``x``, ``lower`` and ``upper`` use the display time unit (ms in the scope);
    ``y`` uses the signal unit.  ``pixel_width`` is the pane width in pixels.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if x.size == 0:
        return DisplayTrace(x, y, np.zeros(0, dtype=bool), "empty", False, False, 0)

    span = float(upper - lower)
    width = max(160.0, float(pixel_width))
    baseline_connect = np.r_[np.isfinite(y[:-1]) & np.isfinite(y[1:]), False] if x.size > 1 else np.zeros(1, bool)
    if not sinc or span <= 0.0 or x.size < 2:
        return DisplayTrace(x, y, baseline_connect, "linear", False, False, 1)

    spacing = _median_spacing(x)
    gap_limit = max(spacing * 4.0, span * 1e-9) if spacing > 0.0 else span
    segments = _contiguous_segments(x, y, gap_limit)
    if not segments:
        return DisplayTrace(x, y, baseline_connect, "linear", False, False, 0)

    target_points = int(np.clip(round(width * 2.0), 32, max_points))
    output_x, output_y, output_connect = [], [], []
    used_sinc = False
    edge_fallback = False
    for start, stop, break_before in segments:
        seg_x, seg_y = x[start:stop], y[start:stop]
        visible = (seg_x >= lower) & (seg_x <= upper)
        if not bool(visible.any()) and not (seg_x[0] <= upper and seg_x[-1] >= lower):
            continue
        local_spacing = _median_spacing(seg_x)
        local_pixels = (local_spacing / span * width
                        if local_spacing > 0.0 else width)
        edge_detected = has_hard_edge(seg_y)
        uniform_grid = _is_uniform_grid(seg_x)
        visible_spacing = local_pixels >= min_pixels and len(seg_x) >= 4
        use_sinc = (local_spacing > 0.0 and visible_spacing
                    and uniform_grid and not edge_detected)
        if edge_detected and visible_spacing:
            edge_fallback = True
        if use_sinc:
            q0 = max(lower, float(seg_x[0]))
            q1 = min(upper, float(seg_x[-1]))
            if q1 > q0:
                query = np.linspace(q0, q1, target_points)
                values = sinc_interpolate(seg_x, seg_y, query, half_width)
                connect = np.ones(len(query), dtype=bool)
                if break_before and output_connect and len(output_connect[-1]):
                    output_connect[-1][-1] = False
                output_x.append(query)
                output_y.append(values)
                output_connect.append(connect)
                used_sinc = True
                continue
        # Linear/dense/edge fallback: use the acquired samples, including one
        # context point on each side of the view (as Signal.view provides).
        connect = np.r_[np.isfinite(seg_y[:-1]) & np.isfinite(seg_y[1:]), False]
        if break_before and output_connect and len(output_connect[-1]):
            output_connect[-1][-1] = False
        output_x.append(seg_x)
        output_y.append(seg_y)
        output_connect.append(connect)

    if not output_x:
        return DisplayTrace(x, y, baseline_connect, "linear", False, edge_fallback, 0)
    # Break the connection at the end of each emitted segment.
    for connect in output_connect:
        if len(connect):
            connect[-1] = False
    rendered_x = np.concatenate(output_x)
    rendered_y = np.concatenate(output_y)
    rendered_connect = np.concatenate(output_connect)
    method = "sinc" if used_sinc else ("edge" if edge_fallback else "linear")
    return DisplayTrace(rendered_x, rendered_y, rendered_connect, method,
                        used_sinc, edge_fallback, len(output_x))
