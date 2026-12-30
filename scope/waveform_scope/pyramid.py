"""Multi-level Min/Max Mipmap pyramid for fluid desktop oscilloscope rendering.

The pyramid accelerates two hot paths inside :meth:`Signal.view` without ever
altering raw samples, cursor readouts, measurements, or exports:

1. ``range_minmax`` computes the exact finite ``(min, max)`` over ``[start, stop)``
   in ``O(log N)`` by combining coarsest aligned interior blocks with raw slices
   at the two partial boundaries.
2. ``envelope_indices`` and ``step_indices`` select original sample indices for
   peak-detect envelopes and step edges while avoiding full raw array scans on
   multi-million-sample captures.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

PYRAMID_MIN_SAMPLES = 65_536
BASE_BLOCK = 64
COARSEN_FACTOR = 4


@dataclass(frozen=True)
class _PyramidLevel:
    stride: int
    n_blocks: int
    min_val: np.ndarray   # float64 (inf when all_nan)
    max_val: np.ndarray   # float64 (-inf when all_nan)
    min_idx: np.ndarray   # int64 original sample index
    max_idx: np.ndarray   # int64 original sample index
    nan_idx: np.ndarray   # int64 first non-finite sample index, or -1
    all_nan: np.ndarray   # bool


def _array_key(value: np.ndarray) -> tuple[int, int, int]:
    return (id(value), int(value.ctypes.data), int(len(value)))


def _values_differ(a, b) -> bool:
    """True if two scalars differ, treating NaN != finite and NaN == NaN."""
    af = bool(np.isfinite(a))
    bf = bool(np.isfinite(b))
    if af != bf:
        return True
    if not af:
        return False
    return bool(a != b)


def _extrema_indices_slice(value: np.ndarray, start: int, stop: int, budget: int) -> np.ndarray:
    """Exact copy of sample-bin extrema logic returning absolute indices in [start, stop)."""
    n = stop - start
    if n <= 0:
        return np.empty(0, dtype=np.int64)
    bins = (budget - 2) // 2
    if bins < 1 or n <= 2 or n <= 2 * bins:
        return np.arange(start, stop, dtype=np.int64)

    sub = value[start:stop]
    seg_len = (n + bins - 1) // bins
    bins = (n + seg_len - 1) // seg_len
    total = bins * seg_len

    finite = np.isfinite(sub)
    padded_min = np.full(total, np.inf, dtype=np.float64)
    padded_max = np.full(total, -np.inf, dtype=np.float64)
    sub_f = np.asarray(sub, dtype=np.float64)
    padded_min[:n] = np.where(finite, sub_f, np.inf)
    padded_max[:n] = np.where(finite, sub_f, -np.inf)

    vmin = padded_min.reshape(bins, seg_len)
    vmax = padded_max.reshape(bins, seg_len)
    starts = np.arange(bins, dtype=np.int64) * seg_len
    min_idx = starts + vmin.argmin(axis=1)
    max_idx = starts + vmax.argmax(axis=1)
    no_finite = ~np.isfinite(vmin.min(axis=1))
    min_idx[no_finite] = starts[no_finite]
    max_idx[no_finite] = starts[no_finite]

    nf_mask = np.zeros(total, dtype=bool)
    nf_mask[:n] = ~finite
    nf = nf_mask.reshape(bins, seg_len)
    has_nf = nf.any(axis=1) & ~no_finite
    if has_nf.any():
        extra = nf.argmax(axis=1)[has_nf] + starts[has_nf]
        indices = np.unique(np.r_[0, n - 1, min_idx, max_idx, extra])
    else:
        indices = np.unique(np.r_[0, n - 1, min_idx, max_idx])
    return indices + start


def _slice_summary_indices(value: np.ndarray, start: int, stop: int) -> list[int]:
    """Return min, max, and optional first non-finite absolute indices for [start, stop)."""
    if stop <= start:
        return []
    sub = np.asarray(value[start:stop], dtype=np.float64)
    finite = np.isfinite(sub)
    if not finite.any():
        return [start]
    s_min = np.where(finite, sub, np.inf)
    s_max = np.where(finite, sub, -np.inf)
    out = [start + int(s_min.argmin()), start + int(s_max.argmax())]
    if not finite.all():
        out.append(start + int((~finite).argmax()))
    return out


class SignalPyramid:
    """Lazy multi-level Min/Max mipmap built over a 1-D numeric signal array."""

    __slots__ = ("array_key", "n", "levels", "block_changed")

    def __init__(self, value: np.ndarray) -> None:
        arr = np.asarray(value)
        if arr.ndim != 1:
            raise ValueError("SignalPyramid expects a 1-D array")
        self.array_key = _array_key(value)
        self.n = int(len(arr))
        levels: list[_PyramidLevel] = []

        # Build Level 0 over full BASE_BLOCK chunks (partial tail handled dynamically).
        n_blk = self.n // BASE_BLOCK
        if n_blk > 0:
            full_len = n_blk * BASE_BLOCK
            blk = np.asarray(arr[:full_len], dtype=np.float64).reshape(n_blk, BASE_BLOCK)
            fin = np.isfinite(blk)
            all_nan = ~fin.any(axis=1)
            has_nan = (~fin).any(axis=1)

            b_min_in = np.where(fin, blk, np.inf)
            b_max_in = np.where(fin, blk, -np.inf)
            min_local = b_min_in.argmin(axis=1).astype(np.int64)
            max_local = b_max_in.argmax(axis=1).astype(np.int64)
            starts = np.arange(n_blk, dtype=np.int64) * BASE_BLOCK
            rows = np.arange(n_blk, dtype=np.int64)

            min_val = b_min_in[rows, min_local]
            max_val = b_max_in[rows, max_local]
            min_val[all_nan] = np.inf
            max_val[all_nan] = -np.inf

            min_idx = np.where(all_nan, starts, starts + min_local)
            max_idx = np.where(all_nan, starts, starts + max_local)

            nan_local = (~fin).argmax(axis=1).astype(np.int64)
            nan_idx = np.where(has_nan, starts + nan_local, -1)

            # Fast step-edge block filter: internal change, non-finite sample, or boundary jump.
            changed = (min_val != max_val) | (nan_idx >= 0) | all_nan
            if n_blk > 1:
                prev_end = np.asarray(arr[BASE_BLOCK - 1 : full_len - 1 : BASE_BLOCK], dtype=np.float64)
                curr_start = np.asarray(arr[BASE_BLOCK : full_len : BASE_BLOCK], dtype=np.float64)
                pe_fin = np.isfinite(prev_end)
                cs_fin = np.isfinite(curr_start)
                boundary_diff = (pe_fin != cs_fin) | (pe_fin & cs_fin & (prev_end != curr_start))
                changed[1:] |= boundary_diff
            self.block_changed = changed

            levels.append(
                _PyramidLevel(
                    stride=BASE_BLOCK,
                    n_blocks=n_blk,
                    min_val=min_val,
                    max_val=max_val,
                    min_idx=min_idx,
                    max_idx=max_idx,
                    nan_idx=nan_idx,
                    all_nan=all_nan,
                )
            )
        else:
            self.block_changed = np.empty(0, dtype=bool)

        # Build coarser levels by grouping COARSEN_FACTOR consecutive child blocks.
        while levels and levels[-1].n_blocks >= COARSEN_FACTOR:
            prev = levels[-1]
            c_blk = prev.n_blocks // COARSEN_FACTOR
            used = c_blk * COARSEN_FACTOR

            p_min = prev.min_val[:used].reshape(c_blk, COARSEN_FACTOR)
            p_max = prev.max_val[:used].reshape(c_blk, COARSEN_FACTOR)
            p_min_i = prev.min_idx[:used].reshape(c_blk, COARSEN_FACTOR)
            p_max_i = prev.max_idx[:used].reshape(c_blk, COARSEN_FACTOR)
            p_nan_i = prev.nan_idx[:used].reshape(c_blk, COARSEN_FACTOR)
            p_all_nan = prev.all_nan[:used].reshape(c_blk, COARSEN_FACTOR)

            rows = np.arange(c_blk, dtype=np.int64)
            c_all_nan = p_all_nan.all(axis=1)

            min_pos = p_min.argmin(axis=1)
            max_pos = p_max.argmax(axis=1)
            c_min_val = p_min[rows, min_pos]
            c_max_val = p_max[rows, max_pos]
            c_min_val[c_all_nan] = np.inf
            c_max_val[c_all_nan] = -np.inf

            c_min_idx = np.where(c_all_nan, p_min_i[:, 0], p_min_i[rows, min_pos])
            c_max_idx = np.where(c_all_nan, p_max_i[:, 0], p_max_i[rows, max_pos])

            nan_mask = p_nan_i >= 0
            has_nan = nan_mask.any(axis=1)
            first_nan_pos = nan_mask.argmax(axis=1)
            c_nan_idx = np.where(has_nan, p_nan_i[rows, first_nan_pos], -1)

            levels.append(
                _PyramidLevel(
                    stride=prev.stride * COARSEN_FACTOR,
                    n_blocks=c_blk,
                    min_val=c_min_val,
                    max_val=c_max_val,
                    min_idx=c_min_idx,
                    max_idx=c_max_idx,
                    nan_idx=c_nan_idx,
                    all_nan=c_all_nan,
                )
            )

        self.levels = tuple(levels)

    def matches(self, value: np.ndarray) -> bool:
        return self.array_key == _array_key(value)

    def _range_minmax_raw(self, value: np.ndarray, start: int, stop: int) -> tuple[float, float]:
        if stop <= start:
            return np.inf, -np.inf
        sub = np.asarray(value[start:stop], dtype=np.float64)
        fin = np.isfinite(sub)
        if not fin.any():
            return np.inf, -np.inf
        vals = sub[fin]
        return float(vals.min()), float(vals.max())

    def _range_minmax_rec(self, value: np.ndarray, start: int, stop: int, level_idx: int) -> tuple[float, float]:
        if stop <= start:
            return np.inf, -np.inf
        if level_idx < 0:
            return self._range_minmax_raw(value, start, stop)

        lvl = self.levels[level_idx]
        s = lvl.stride
        b0 = (start + s - 1) // s
        b1 = min(stop // s, lvl.n_blocks)
        if b1 <= b0:
            return self._range_minmax_rec(value, start, stop, level_idx - 1)

        lo = float(lvl.min_val[b0:b1].min())
        hi = float(lvl.max_val[b0:b1].max())
        left_end = b0 * s
        if left_end > start:
            l_lo, l_hi = self._range_minmax_rec(value, start, left_end, level_idx - 1)
            if l_lo < lo:
                lo = l_lo
            if l_hi > hi:
                hi = l_hi
        right_start = b1 * s
        if right_start < stop:
            r_lo, r_hi = self._range_minmax_rec(value, right_start, stop, level_idx - 1)
            if r_lo < lo:
                lo = r_lo
            if r_hi > hi:
                hi = r_hi
        return lo, hi

    def range_minmax(self, value: np.ndarray, start: int, stop: int) -> tuple[float | None, float | None]:
        """Return exact finite ``(min, max)`` over ``[start, stop)`` in ``O(log N)``."""
        start = max(0, int(start))
        stop = min(self.n, int(stop))
        if stop <= start:
            return None, None
        if not self.levels or stop - start < BASE_BLOCK:
            lo, hi = self._range_minmax_raw(value, start, stop)
        else:
            lo, hi = self._range_minmax_rec(value, start, stop, len(self.levels) - 1)
        if not np.isfinite(lo) or not np.isfinite(hi):
            return None, None
        return lo, hi

    def envelope_indices(self, value: np.ndarray, start: int, stop: int, budget: int) -> np.ndarray:
        """Select original sample indices preserving min/max envelope and NaN gaps."""
        start = max(0, int(start))
        stop = min(self.n, int(stop))
        n = stop - start
        if n <= 0:
            return np.empty(0, dtype=np.int64)
        bins = (budget - 2) // 2
        if bins < 1 or n <= 2 or n <= 2 * bins or not self.levels:
            return _extrema_indices_slice(value, start, stop, budget)

        # Pick the coarsest level where interior full blocks still provide >= bins blocks.
        chosen: _PyramidLevel | None = None
        for lvl in reversed(self.levels):
            b0 = (start + lvl.stride - 1) // lvl.stride
            b1 = min(stop // lvl.stride, lvl.n_blocks)
            if b1 - b0 >= bins:
                chosen = lvl
                break
        if chosen is None:
            # Even L0 has fewer blocks than bins: slice is small enough for direct bin scan.
            return _extrema_indices_slice(value, start, stop, budget)

        s = chosen.stride
        b0 = (start + s - 1) // s
        b1 = min(stop // s, chosen.n_blocks)
        m = b1 - b0

        seg_blk = (m + bins - 1) // bins
        groups = (m + seg_blk - 1) // seg_blk
        total = groups * seg_blk

        # Extract middle full blocks strictly from precomputed level arrays.
        sub_min = chosen.min_val[b0:b1]
        sub_max = chosen.max_val[b0:b1]
        sub_min_i = chosen.min_idx[b0:b1]
        sub_max_i = chosen.max_idx[b0:b1]
        sub_nan_i = chosen.nan_idx[b0:b1]
        sub_all_nan = chosen.all_nan[b0:b1]

        pad_min = np.full(total, np.inf, dtype=np.float64)
        pad_max = np.full(total, -np.inf, dtype=np.float64)
        pad_min_i = np.full(total, start, dtype=np.int64)
        pad_max_i = np.full(total, start, dtype=np.int64)
        pad_nan_i = np.full(total, -1, dtype=np.int64)
        pad_all_nan = np.ones(total, dtype=bool)

        pad_min[:m] = sub_min
        pad_max[:m] = sub_max
        pad_min_i[:m] = sub_min_i
        pad_max_i[:m] = sub_max_i
        pad_nan_i[:m] = sub_nan_i
        pad_all_nan[:m] = sub_all_nan

        g_min = pad_min.reshape(groups, seg_blk)
        g_max = pad_max.reshape(groups, seg_blk)
        g_min_i = pad_min_i.reshape(groups, seg_blk)
        g_max_i = pad_max_i.reshape(groups, seg_blk)
        g_nan_i = pad_nan_i.reshape(groups, seg_blk)
        g_all_nan = pad_all_nan.reshape(groups, seg_blk)

        rows = np.arange(groups, dtype=np.int64)
        no_finite = g_all_nan.all(axis=1)
        min_pos = g_min.argmin(axis=1)
        max_pos = g_max.argmax(axis=1)

        min_idx = np.where(no_finite, g_min_i[:, 0], g_min_i[rows, min_pos])
        max_idx = np.where(no_finite, g_max_i[:, 0], g_max_i[rows, max_pos])

        nan_mask = g_nan_i >= 0
        has_nan = nan_mask.any(axis=1) & ~no_finite
        parts: list[np.ndarray] = [
            np.asarray([start, stop - 1], dtype=np.int64),
            min_idx,
            max_idx,
        ]
        if has_nan.any():
            first_nan_pos = nan_mask.argmax(axis=1)
            parts.append(g_nan_i[rows[has_nan], first_nan_pos[has_nan]])

        left_end = b0 * s
        if left_end > start:
            parts.append(np.asarray(_slice_summary_indices(value, start, left_end), dtype=np.int64))
        right_start = b1 * s
        if right_start < stop:
            parts.append(np.asarray(_slice_summary_indices(value, right_start, stop), dtype=np.int64))

        return np.unique(np.concatenate(parts))

    def step_indices(self, value: np.ndarray, start: int, stop: int, budget: int) -> np.ndarray:
        """Fast step-edge index extraction using L0 ``block_changed`` bitmap."""
        start = max(0, int(start))
        stop = min(self.n, int(stop))
        n = stop - start
        if n <= 0:
            return np.empty(0, dtype=np.int64)
        if n <= budget or not self.levels:
            return np.arange(start, stop, dtype=np.int64)

        b0 = start // BASE_BLOCK
        b1 = min((stop - 1) // BASE_BLOCK, len(self.block_changed) - 1)
        changed_rel = np.flatnonzero(self.block_changed[b0 : b1 + 1])
        tail_start = len(self.block_changed) * BASE_BLOCK
        has_tail = stop > tail_start

        if changed_rel.size > max(1, budget // 2):
            return self.envelope_indices(value, start, stop, budget)

        parts: list[np.ndarray] = [np.asarray([start, stop - 1], dtype=np.int64)]
        total_changes = 0
        for rel in changed_rel:
            blk = int(b0 + rel)
            lo = max(start, blk * BASE_BLOCK)
            hi = min(stop, (blk + 1) * BASE_BLOCK)
            if hi <= lo:
                continue
            # Include sample immediately before lo to catch boundary transitions.
            scan_lo = max(start, lo - 1)
            seg = value[scan_lo:hi]
            if len(seg) < 2:
                continue
            s_a = seg[:-1]
            s_b = seg[1:]
            diff = (s_b != s_a) & ~(np.isnan(s_a) & np.isnan(s_b))
            hits = np.flatnonzero(diff) + scan_lo + 1
            if hits.size:
                total_changes += int(hits.size)
                if total_changes + 2 > budget:
                    return self.envelope_indices(value, start, stop, budget)
                parts.append(hits)

        if has_tail:
            t_lo = max(start, tail_start - 1)
            seg = value[t_lo:stop]
            if len(seg) >= 2:
                s_a = seg[:-1]
                s_b = seg[1:]
                diff = (s_b != s_a) & ~(np.isnan(s_a) & np.isnan(s_b))
                hits = np.flatnonzero(diff) + t_lo + 1
                if hits.size:
                    total_changes += int(hits.size)
                    if total_changes + 2 > budget:
                        return self.envelope_indices(value, start, stop, budget)
                    parts.append(hits)

        return np.unique(np.concatenate(parts))
