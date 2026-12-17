"""Safe AST-based Math Channel engine for SIM_YS Waveform Scope.

Allows users (via UI dialog or scope_config.json) to synthesize derived
waveforms such as instantaneous power ``vds * id``, error signals ``vbus - 400``,
moving averages ``moving_avg(vout, 101)``, or sliding RMS ``rms_window(i_l, 201)``
without re-running the simulation.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Mapping

import numpy as np

from .power_measurements import compute_fft_thd, window_power_stats
from .scope_config import resolve_signal_key
from .scope_data import Signal, Source


class _Held(np.ndarray):
    """Carry zero-order hold through pointwise operations on digital traces."""


def _moving_avg(arr: np.ndarray, window: int = 51) -> np.ndarray:
    data = np.asarray(arr, dtype=np.float64)
    n = max(1, int(round(float(window))))
    if n <= 1 or data.size == 0:
        return data.copy()
    n = min(n, data.size)
    pad_l = (n - 1) // 2
    pad_r = n - 1 - pad_l
    padded = np.pad(data, (pad_l, pad_r), mode="edge")
    kernel = np.ones(n, dtype=np.float64) / float(n)
    return np.convolve(padded, kernel, mode="valid")


def _rms_window(arr: np.ndarray, window: int = 51) -> np.ndarray:
    sq = np.square(np.asarray(arr, dtype=np.float64))
    return np.sqrt(np.maximum(0.0, _moving_avg(sq, window)))


def _diff_series(arr: np.ndarray, time_s: np.ndarray) -> np.ndarray:
    if arr.size < 2:
        return np.zeros_like(arr, dtype=np.float64)
    return np.gradient(np.asarray(arr, dtype=np.float64), time_s)


def _integrate_series(arr: np.ndarray, time_s: np.ndarray) -> np.ndarray:
    if arr.size < 2:
        return np.zeros_like(arr, dtype=np.float64)
    y = np.asarray(arr, dtype=np.float64)
    dt = np.diff(time_s)
    areas = 0.5 * (y[:-1] + y[1:]) * dt
    return np.concatenate(([0.0], np.cumsum(areas)))


def _align_signal(sig: Signal, base_time: np.ndarray) -> np.ndarray:
    t = sig.time
    v = sig.value
    if t.shape == base_time.shape and np.array_equal(t, base_time):
        return np.asarray(v, dtype=np.float64)
    if sig.kind == "step":
        idx = np.clip(t.searchsorted(base_time, side="right") - 1, 0, len(v) - 1)
        return np.asarray(v[idx], dtype=np.float64)
    return np.interp(base_time, t, v).astype(np.float64, copy=False)


def _collect_signal_refs(tree: ast.AST) -> list[str]:
    refs: list[str] = []

    def _visit(node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            for arg in node.args:
                _visit(arg)
            for kw in node.keywords:
                _visit(kw.value)
            return
        if isinstance(node, ast.Attribute):
            # Support dotted names like wave.vout
            parts = []
            cur: ast.AST = node
            while isinstance(cur, ast.Attribute):
                parts.append(cur.attr)
                cur = cur.value
            if isinstance(cur, ast.Name):
                parts.append(cur.id)
                refs.append(".".join(reversed(parts)))
                return
        if isinstance(node, ast.Name):
            refs.append(node.id)
            return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return refs


def evaluate_math_channel(
    name: str,
    expr: str,
    signals: Mapping[str, Signal],
    *,
    unit: str = "",
    label: str | None = None,
) -> Signal:
    """Safely evaluate ``expr`` over ``signals`` and return a new ``Signal``."""
    clean_name = name.strip()
    if not clean_name.removeprefix("math.").strip():
        raise ValueError("Math channel name must not be empty")
    clean_expr = expr.strip()
    if not clean_expr:
        raise ValueError("Math expression must not be empty")

    try:
        tree = ast.parse(clean_expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid math expression syntax: {exc}") from exc

    available_keys = list(signals.keys())
    refs = _collect_signal_refs(tree.body)
    resolved: dict[str, Signal] = {}
    for ref in dict.fromkeys(refs):
        if ref in ("pi", "e"):
            continue
        matched = resolve_signal_key(ref, available_keys)
        if matched is None:
            raise ValueError(f"Unknown signal reference in math expression: {ref!r}")
        resolved[ref] = signals[matched]

    if not resolved:
        raise ValueError("Math expression must reference at least one signal")

    grids = []
    for ref, sig in resolved.items():
        t = np.asarray(sig.time, dtype=np.float64)
        if (t.ndim != 1 or not t.size or not np.isfinite(t).all()
                or np.any(t[1:] < t[:-1]) or sig.value.shape != t.shape):
            raise ValueError(f"Invalid time axis or signal length: {ref}")
        if not grids or not np.array_equal(t, grids[0]):
            grids.append(t)
    lo = max(t[0] for t in grids)
    hi = min(t[-1] for t in grids)
    if hi < lo or (len(resolved) > 1 and hi == lo):
        raise ValueError("Signals have no common time interval")
    primary_time = grids[0]
    if len(grids) > 1:
        primary_time = np.unique(np.concatenate([
            t[t.searchsorted(lo):t.searchsorted(hi, side="right")] for t in grids
        ]))
    elif np.any(primary_time[1:] == primary_time[:-1]):
        # At a simultaneous event the last recorded value is the post-event state.
        primary_time = np.unique(primary_time)

    aligned = {ref: _align_signal(sig, primary_time) for ref, sig in resolved.items()}
    for ref, sig in resolved.items():
        if sig.kind == "step":
            aligned[ref] = aligned[ref].view(_Held)

    def series(x):
        return np.broadcast_to(np.asarray(x, dtype=float), primary_time.shape)

    def stats(x):
        return window_power_stats(primary_time, series(x), lo, hi, is_step=isinstance(x, _Held))

    def integral(x):
        if isinstance(x, _Held):
            return np.r_[0., np.cumsum(x[:-1] * np.diff(primary_time))]
        return _integrate_series(series(x), primary_time)

    def pf(v, i):
        # Integrate the product of two linear (or held) signals exactly per interval.
        v0, i0 = series(v)[:-1], series(i)[:-1]
        dv = 0. if isinstance(v, _Held) else np.diff(series(v))
        di = 0. if isinstance(i, _Held) else np.diff(series(i))
        apparent = stats(v)["rms"] * stats(i)["rms"]
        if not apparent:
            raise ValueError("PF is undefined for zero apparent power")
        power = v0 * i0 + (v0 * di + i0 * dv) / 2 + dv * di / 3
        return np.clip(np.dot(np.diff(primary_time), power) / (hi - lo) / apparent, -1., 1.)

    def spectrum(x, fundamental=None, max_harmonics=10):
        if not float(max_harmonics).is_integer():
            raise ValueError("max_harmonics must be an integer")
        return compute_fft_thd(primary_time, series(x), fundamental, int(max_harmonics),
                               is_step=isinstance(x, _Held))

    def fft(x, hz=None):
        freqs, db, peak, _ = spectrum(x)
        if hz is None:
            hz = peak if peak is not None else 0.
        if not 0 <= hz <= freqs[-1]:
            raise ValueError(f"FFT frequency outside 0..{freqs[-1]:g} Hz")
        return np.interp(hz, freqs, 10 ** (db / 20))

    def thd(x, f_fund_hz=None, max_harmonics=10):
        value = spectrum(x, f_fund_hz, max_harmonics)[3]
        if value is None:
            raise ValueError("THD requires a resolvable fundamental and harmonic")
        return value

    safe_funcs = {
        "abs": np.abs, "sqrt": np.sqrt, "clip": lambda x, lo, hi: np.clip(x, lo, hi),
        "sin": np.sin, "cos": np.cos, "tan": np.tan,
        "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan, "atan2": np.arctan2,
        "exp": np.exp, "log": np.log, "ln": np.log, "log10": np.log10, "pow": np.power,
        "moving_avg": lambda x, n=51: _moving_avg(series(x), n),
        "rms_window": lambda x, n=51: _rms_window(series(x), n),
        "diff": lambda x: _diff_series(series(x), primary_time),
        "integrate": integral, "integral": integral,
        "avg": lambda x: stats(x)["avg"], "rms": lambda x: stats(x)["rms"],
        "mean": lambda x: np.mean(x), "min": lambda x: np.min(x),
        "max": lambda x: np.max(x), "p2p": lambda x: np.ptp(x),
        "pf": pf, "fft": fft, "thd": thd,
    }
    safe_funcs["derivative"] = safe_funcs["diff"]

    def _eval(node: ast.AST):
        value = _evaluate_node(node)
        if not np.isfinite(value).all():
            raise ValueError("Math expression contains non-finite values")
        return value

    def _evaluate_node(node: ast.AST):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return float(node.value)
            raise ValueError(f"Unsupported constant: {node.value!r}")
        if isinstance(node, ast.Name):
            if node.id == "pi":
                return float(np.pi)
            if node.id == "e":
                return float(np.e)
            if node.id in aligned:
                return aligned[node.id]
            raise ValueError(f"Unknown identifier: {node.id!r}")
        if isinstance(node, ast.Attribute):
            parts = []
            cur: ast.AST = node
            while isinstance(cur, ast.Attribute):
                parts.append(cur.attr)
                cur = cur.value
            if isinstance(cur, ast.Name):
                parts.append(cur.id)
                dotted = ".".join(reversed(parts))
                if dotted in aligned:
                    return aligned[dotted]
            raise ValueError("Unsupported attribute access in math expression")
        if isinstance(node, ast.UnaryOp):
            operand = _eval(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.USub):
                return -operand
            raise ValueError("Unsupported unary operator")
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(left, np.ndarray) and isinstance(right, np.ndarray):
                if isinstance(left, _Held) != isinstance(right, _Held):
                    left, right = np.asarray(left), np.asarray(right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return np.divide(left, right)
            if isinstance(node.op, ast.Pow):
                return np.power(left, right)
            raise ValueError("Unsupported binary operator")
        if isinstance(node, ast.Call):
            fname = getattr(node.func, "id", "").lower()
            if fname not in safe_funcs:
                raise ValueError(f"Unsupported math function: {fname!r}")
            fn = safe_funcs[fname]
            args = [_eval(a) for a in node.args]
            # NumPy ufuncs accept a writable positional out parameter. Never expose it.
            if isinstance(fn, np.ufunc) and (len(args) != fn.nin or node.keywords):
                raise ValueError(f"Invalid arguments for {fname}")
            if any(kw.arg is None for kw in node.keywords):
                raise ValueError("Argument unpacking is not supported")
            kwargs = {kw.arg: _eval(kw.value) for kw in node.keywords}
            return fn(*args, **kwargs)
        raise ValueError(f"Unsupported expression node: {type(node).__name__}")

    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            result = _eval(tree.body)
    except (TypeError, ArithmeticError, IndexError) as exc:
        raise ValueError(f"Invalid math expression: {exc}") from exc
    values = np.broadcast_to(np.asarray(result, dtype=np.float64), primary_time.shape).copy()

    if not np.isfinite(values).all():
        raise ValueError("Math channel produced non-finite values")

    col = clean_name.removeprefix("math.")
    display_label = (label or col).strip()
    source = Source(
        path=Path("<math>"),
        key="math",
        group="Math",
        step=isinstance(result, _Held),
        labels={col: display_label},
        units={col: unit.strip()} if unit.strip() else {},
    )
    return Signal(source=source, column=col, _time=primary_time, _value=values)
