"""Native zero-dependency VCD waveform reader & digital/FSM/Q-format value formatter (P1-02)."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

import numpy as np

from .scope_data import Signal, Source

_TIMESCALE_UNITS = {
    "s": 1.0,
    "ms": 1e-3,
    "us": 1e-6,
    "ns": 1e-9,
    "ps": 1e-12,
    "fs": 1e-15,
}
_RE_TIMESCALE = re.compile(r"(\d+)\s*(fs|ps|ns|us|ms|s)", re.IGNORECASE)


def format_digital_value(
    value: float | None,
    *,
    radix: str | None = None,
    enum_map: Mapping[Any, str] | None = None,
    q_scale: float | None = None,
    bits: int | None = None,
    unit: str = "",
) -> str:
    """Format a digital/bus/FSM/Q-format value for Scope cursors, HUD, and tables."""
    if value is None or not np.isfinite(value):
        return "—"
    if q_scale is not None and q_scale != 0.0:
        phys = float(value) * float(q_scale)
        return f"{phys:.6g} {unit}".strip()
    ival = int(round(float(value)))
    if enum_map:
        name = enum_map.get(ival) or enum_map.get(str(ival))
        if name:
            return f"{name} ({ival})"
    if radix:
        r = radix.lower()
        if r == "hex":
            if bits and ival < 0:
                ival &= (1 << bits) - 1
            return f"0x{ival:X} ({ival})" if ival >= 0 else f"-0x{-ival:X}"
        if r == "bin":
            if bits and ival < 0:
                ival &= (1 << bits) - 1
            width = bits or 1
            return f"0b{ival:0{width}b}" if ival >= 0 else f"-0b{-ival:b}"
        if r == "signed" and bits:
            sign_bit = 1 << (bits - 1)
            mask = (1 << bits) - 1
            v = ival & mask
            if v & sign_bit:
                v -= (1 << bits)
            return str(v)
        if r == "dec":
            return str(ival)
    return f"{float(value):.6g} {unit}".strip()


def read_vcd(source: Source) -> list[Signal]:
    """Parse an IEEE-1364 VCD file into step-interpolated Scope ``Signal`` objects."""
    path = Path(source.path)
    timescale_s = 1e-9
    scope_stack: list[str] = []
    # id_code -> list of (full_name, width)
    id_to_vars: dict[str, list[tuple[str, int]]] = {}
    var_widths: dict[str, int] = {}

    # Streaming parse: header then value-change dump
    in_header = True
    timescale_pending = False
    cur_t = 0.0
    # id_code -> (times_list, values_list)
    times_by_id: dict[str, list[float]] = {}
    vals_by_id: dict[str, list[float]] = {}

    with path.open("r", encoding="utf-8", errors="ignore") as fp:
        for raw_line in fp:
            line = raw_line.strip()
            if not line:
                continue
            if in_header:
                if timescale_pending:
                    m = _RE_TIMESCALE.search(line)
                    if m:
                        timescale_s = float(m.group(1)) * _TIMESCALE_UNITS[m.group(2).lower()]
                    if "$end" in line:
                        timescale_pending = False
                    continue
                if line.startswith("$timescale"):
                    m = _RE_TIMESCALE.search(line)
                    if m:
                        timescale_s = float(m.group(1)) * _TIMESCALE_UNITS[m.group(2).lower()]
                    if "$end" not in line:
                        timescale_pending = True
                    continue
                if line.startswith("$scope"):
                    parts = line.split()
                    if len(parts) >= 3:
                        scope_stack.append(parts[2])
                    continue
                if line.startswith("$upscope"):
                    if scope_stack:
                        scope_stack.pop()
                    continue
                if line.startswith("$var"):
                    parts = line.split()
                    # $var wire 1 ! clk $end  or  $var reg 16 " dach [15:0] $end
                    if len(parts) >= 5:
                        width = int(parts[2])
                        id_code = parts[3]
                        raw_name = parts[4]
                        full_name = ".".join([*scope_stack, raw_name]) if scope_stack else raw_name
                        id_to_vars.setdefault(id_code, []).append((full_name, width))
                        var_widths[full_name] = width
                        times_by_id.setdefault(id_code, [])
                        vals_by_id.setdefault(id_code, [])
                    continue
                if line.startswith("$enddefinitions"):
                    in_header = False
                    continue
                continue

            # Value-change section
            ch = line[0]
            if ch == "#":
                try:
                    cur_t = float(line[1:].split()[0]) * timescale_s
                except ValueError:
                    pass
                continue
            if ch == "$":
                # $dumpvars / $end / $comment etc.
                continue
            if ch in ("0", "1", "x", "X", "z", "Z"):
                id_code = line[1:].strip()
                if id_code in times_by_id:
                    val = 0.0 if ch == "0" else (1.0 if ch == "1" else float("nan"))
                    ts = times_by_id[id_code]
                    vs = vals_by_id[id_code]
                    if ts and ts[-1] == cur_t:
                        vs[-1] = val
                    else:
                        ts.append(cur_t)
                        vs.append(val)
                continue
            if ch in ("b", "B", "r", "R"):
                parts = line[1:].split()
                if len(parts) >= 2:
                    raw_v, id_code = parts[0], parts[1]
                    if id_code in times_by_id:
                        if ch in ("r", "R"):
                            try:
                                val = float(raw_v)
                            except ValueError:
                                val = float("nan")
                        else:
                            if any(c in raw_v for c in ("x", "X", "z", "Z")):
                                val = float("nan")
                            else:
                                val = float(int(raw_v, 2))
                        ts = times_by_id[id_code]
                        vs = vals_by_id[id_code]
                        if ts and ts[-1] == cur_t:
                            vs[-1] = val
                        else:
                            ts.append(cur_t)
                            vs.append(val)

    if not id_to_vars:
        raise ValueError(f"VCD file contains no signal definitions: {path.name}")

    max_t = max((ts[-1] for ts in times_by_id.values() if ts), default=cur_t)
    binary_cols = frozenset(name for name, w in var_widths.items() if w == 1)
    vcd_source = Source(
        path=source.path,
        key=source.key or "vcd",
        group=source.group or "VCD",
        step=True,
        labels=dict(source.labels),
        units=dict(source.units),
        analog_columns=frozenset(),
        binary_columns=binary_cols,
    )

    signals: list[Signal] = []
    for id_code, entries in id_to_vars.items():
        ts = times_by_id[id_code]
        vs = vals_by_id[id_code]
        if not ts:
            continue
        if ts[-1] < max_t:
            ts = [*ts, max_t]
            vs = [*vs, vs[-1]]
        t_arr = np.asarray(ts, dtype=np.float64)
        v_arr = np.asarray(vs, dtype=np.float64)
        for full_name, _width in entries:
            signals.append(Signal(vcd_source, full_name, t_arr, v_arr))

    if not signals:
        raise ValueError(f"VCD file contains no value-change samples: {path.name}")
    return signals
