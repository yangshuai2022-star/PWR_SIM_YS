#!/usr/bin/env python3
"""Read-only C firmware header (.h) parameter extractor, provenance mapper, and drift auditor."""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import json
import math
import operator
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import topology_params as tp

_BIN_OPS: dict[type[ast.AST], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.BitXor: operator.xor,
}

_UNARY_OPS: dict[type[ast.AST], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Invert: operator.invert,
}

_C_CAST_RE = re.compile(
    r"\(\s*(?:const\s+)?(?:float(?:32_t|64_t)?|double|u?int(?:8|16|32|64)_t|"
    r"unsigned(?:\s+(?:int|long|short))?|long|short|int)\s*\)"
)
_HEX_SUFFIX_RE = re.compile(r"\b(0[xX][0-9a-fA-F]+)[uUlL]+\b")
_DEC_SUFFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_])((?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)[fFlLuU]+\b"
)

_DEFINE_RE = re.compile(r"^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)(.*)$")
_CONST_RE = re.compile(
    r"^\s*(?:static\s+)?(?:inline\s+)?const\s+"
    r"(?:unsigned\s+(?:long|int|short)\s+|"
    r"(?:double|float(?:32_t|64_t)?|u?int(?:8|16|32|64)_t|int|long|short|unsigned)\s+)"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*;\s*$"
)
_ENUM_RE = re.compile(r"\benum\b(?:\s+[A-Za-z_][A-Za-z0-9_]*)?\s*\{(.*?)\}\s*;", re.DOTALL)


def _strip_comments_preserve_lines(text: str) -> str:
    """Strip C /* ... */ and // ... comments while preserving exact 1-based line numbers."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str: str | None = None
    while i < n:
        ch = text[i]
        if in_str is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                out.append("\n" * text[i:].count("\n"))
                break
            newlines = text[i : end + 2].count("\n")
            out.append("\n" * newlines if newlines else " ")
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _logical_lines_with_numbers(clean_text: str) -> list[tuple[int, str]]:
    """Join backslash line continuations while preserving the starting 1-based line number."""
    physical = clean_text.splitlines()
    logical: list[tuple[int, str]] = []
    i = 0
    while i < len(physical):
        start_ln = i + 1
        parts = [physical[i]]
        while parts[-1].rstrip().endswith("\\") and i + 1 < len(physical):
            parts[-1] = parts[-1].rstrip()[:-1]
            i += 1
            parts.append(physical[i])
        logical.append((start_ln, " ".join(p.strip() for p in parts)))
        i += 1
    return logical


def _collect_header_files(inputs: list[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for item in inputs:
        p = item.expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"Header path not found: {item}")
        if p.is_dir():
            for child in sorted(p.rglob("*.h")):
                if child.is_file() and child not in seen:
                    seen.add(child)
                    files.append(child)
        elif p.is_file():
            if p not in seen:
                seen.add(p)
                files.append(p)
    return files


def extract_header_constants(inputs: list[Path]) -> list[dict[str, Any]]:
    """Extract scalar #define, enum, and const declarations with exact file:line provenance."""
    files = _collect_header_files(inputs)
    items: list[dict[str, Any]] = []
    for fpath in files:
        text = fpath.read_text(encoding="utf-8", errors="replace")
        clean = _strip_comments_preserve_lines(text)
        fstr = str(fpath)

        # 1. Logical line scan for #define and scalar const declarations
        for line_no, line in _logical_lines_with_numbers(clean):
            m_def = _DEFINE_RE.match(line)
            if m_def:
                name, rest = m_def.group(1), m_def.group(2)
                # Skip function-like macros (#define FOO(x) ...)
                if rest.startswith("("):
                    continue
                expr = rest.strip()
                if not expr:
                    continue
                # Skip string literal definitions
                if (expr.startswith('"') and expr.endswith('"')) or (expr.startswith("'") and expr.endswith("'")):
                    continue
                items.append({
                    "name": name,
                    "raw_expr": expr,
                    "file": fstr,
                    "line": line_no,
                    "kind": "define",
                })
                continue

            m_const = _CONST_RE.match(line)
            if m_const:
                items.append({
                    "name": m_const.group(1),
                    "raw_expr": m_const.group(2).strip(),
                    "file": fstr,
                    "line": line_no,
                    "kind": "const",
                })

        # 2. Enum blocks across clean text (preserving line numbers)
        for m_enum in _ENUM_RE.finditer(clean):
            body_start = m_enum.start(1)
            body = m_enum.group(1)
            prev_name: str | None = None
            cur_offset = 0
            for raw_part in body.split(","):
                part_len = len(raw_part)
                entry = raw_part.strip()
                if entry:
                    leading_ws = len(raw_part) - len(raw_part.lstrip())
                    line_no = clean[: body_start + cur_offset + leading_ws].count("\n") + 1
                    if "=" in entry:
                        ename, eexpr = entry.split("=", 1)
                        ename = ename.strip()
                        eexpr = eexpr.strip()
                    else:
                        ename = entry
                        eexpr = "0" if prev_name is None else f"({prev_name}) + 1"
                    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", ename):
                        items.append({
                            "name": ename,
                            "raw_expr": eexpr,
                            "file": fstr,
                            "line": line_no,
                            "kind": "enum",
                        })
                        prev_name = ename
                cur_offset += part_len + 1
    return items


def _normalize_c_expr(raw_expr: str) -> str:
    expr = _C_CAST_RE.sub("", raw_expr.strip())
    expr = _HEX_SUFFIX_RE.sub(r"\1", expr)
    expr = _DEC_SUFFIX_RE.sub(r"\1", expr)
    return expr


def _eval_ast(node: ast.AST, env: dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body, env)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError(f"Unsupported literal {node.value!r}")
        val = float(node.value)
        if not math.isfinite(val):
            raise ValueError("Non-finite constant")
        return val
    if isinstance(node, ast.Name):
        if node.id in env:
            return float(env[node.id])
        raise KeyError(node.id)
    if isinstance(node, ast.UnaryOp):
        op_fn = _UNARY_OPS.get(type(node.op))
        if op_fn is None:
            raise ValueError(f"Unsupported unary operator {type(node.op).__name__}")
        val = _eval_ast(node.operand, env)
        if isinstance(node.op, ast.Invert):
            return float(op_fn(int(val)))
        return float(op_fn(val))
    if isinstance(node, ast.BinOp):
        op_fn = _BIN_OPS.get(type(node.op))
        if op_fn is None:
            raise ValueError(f"Unsupported binary operator {type(node.op).__name__}")
        left = _eval_ast(node.left, env)
        right = _eval_ast(node.right, env)
        if isinstance(node.op, (ast.LShift, ast.RShift, ast.BitOr, ast.BitAnd, ast.BitXor)):
            return float(op_fn(int(left), int(right)))
        res = float(op_fn(left, right))
        if not math.isfinite(res):
            raise ValueError("Non-finite arithmetic result")
        return res
    raise ValueError(f"Disallowed AST construct {type(node).__name__}")


def evaluate_constants(raw_items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Safely evaluate extracted scalar expressions via multi-pass AST constant folding."""
    env: dict[str, float] = {"PI": math.pi, "M_PI": math.pi}
    pending = list(raw_items)
    resolved_by_idx: dict[int, dict[str, Any]] = {}
    last_reason: dict[int, str] = {}

    for _ in range(8):
        progressed = False
        for idx, item in enumerate(pending):
            if idx in resolved_by_idx:
                continue
            norm = _normalize_c_expr(item["raw_expr"])
            try:
                tree = ast.parse(norm, mode="eval")
                val = _eval_ast(tree, env)
            except KeyError as missing:
                last_reason[idx] = f"unresolved identifier {missing.args[0]}"
                continue
            except (SyntaxError, ValueError, ZeroDivisionError, TypeError, OverflowError) as exc:
                last_reason[idx] = f"{type(exc).__name__}: {exc}"
                continue
            env[item["name"]] = val
            resolved_by_idx[idx] = {**item, "value": val}
            progressed = True
        if not progressed:
            break

    resolved = [resolved_by_idx[idx] for idx in range(len(pending)) if idx in resolved_by_idx]
    unresolved = [
        {**pending[idx], "reason": last_reason.get(idx, "could not evaluate")}
        for idx in range(len(pending))
        if idx not in resolved_by_idx
    ]
    return resolved, unresolved


def _scale_from_name(name: str, default_scale: float = 1.0) -> float:
    upper = name.upper()
    if upper.endswith("_MHZ"):
        return 1e6
    if upper.endswith("_KHZ"):
        return 1e3
    if upper.endswith("_UH"):
        return 1e-6
    if upper.endswith("_MH"):
        return 1e-3
    if upper.endswith("_NH"):
        return 1e-9
    if upper.endswith("_PF"):
        return 1e-12
    if upper.endswith("_NF"):
        return 1e-9
    if upper.endswith("_UF"):
        return 1e-6
    if upper.endswith("_MF"):
        return 1e-3
    if upper.endswith("_MOHM"):
        return 1e-3
    if upper.endswith("_US"):
        return 1e3  # for deadtime_ns
    if upper.endswith("_S") and "DEAD" in upper:
        return 1e9  # for deadtime_ns
    return default_scale


_BUILTIN_RULES: tuple[tuple[re.Pattern[str], str, float], ...] = (
    (re.compile(r"^(?:PWM|EPWM|DEVICE|CPU|TB)?_?SYSCLK(?:_HZ|_FREQ|_MHZ)?$|^(?:EPWM|TB|CPU)_CLK_(?:HZ|MHZ)$", re.I), "clock_hz", 1.0),
    (re.compile(r"^(?:USER_CTRL_FS|CTRL_FS|PWM_FREQ|FSW|SWITCHING_FREQ|BUCK_PWM_FREQ|LLC_FSW|PSFB_FSW|DAB_FSW|PFC_PWM_SWITCHING_FREQUENCY)(?:_HZ|_KHZ)?$", re.I), "fsw_hz", 1.0),
    (re.compile(r"^(?:EPWM|PWM|BUCK_PWM)?_?(?:TBPRD|PERIOD_TICKS|PERIOD_COUNTS|MAX_PWM_COUNT)$", re.I), "max_pwm_count", 1.0),
    (re.compile(r"^(?:EPWM|PWM|BUCK)?_?(?:DEADBAND|DEADTIME|DB)(?:_NS|_US|_S)?$", re.I), "deadtime_ns", 1.0),
    (re.compile(r"^(?:DB_)?(?:RED|FED|DEADBAND)_COUNTS$", re.I), "deadtime_counts", 1.0),
    (re.compile(r"^(?:BUCK|BOOST|LLC|PSFB|DAB|PRIMARY)?_?(?:VIN|VBUS|VDC)(?:_NOM|_NOMINAL)?(?:_V)?$", re.I), "vin_v", 1.0),
    (re.compile(r"^(?:BUCK|BOOST|LLC|PSFB|DAB)?_?(?:VOUT_REF|VOUT_NOM|VOUT_TARGET|VOUT_SETPOINT|VREF)(?:_V)?$", re.I), "vout_v", 1.0),
    (re.compile(r"^(?:BUCK|BOOST|LLC|PSFB|DAB)?_?IOUT(?:_NOM|_RATED|_MAX)?(?:_A)?$", re.I), "iout_a", 1.0),
    (re.compile(r"^(?:POUT|POWER)(?:_NOM|_RATED)?(?:_W)?$", re.I), "pout_w", 1.0),
    (re.compile(r"^(?:R_?LOAD|NOMINAL_LOAD)(?:_OHM)?$", re.I), "r_load_ohm", 1.0),
    (re.compile(r"^(?:BUCK|BOOST|PSFB)?_?(?:VOUT_SPAN|VOUT_MAX_SENSE|VOUT_ADC_MAX|ADC_VOUT_MAX)(?:_V)?$", re.I), "adc_phys_span", 1.0),
    (re.compile(r"^(?:LLC_)?L_?R(?:_H|_UH|_MH)?$", re.I), "lr_h", 1.0),
    (re.compile(r"^L_?SHIM(?:_H|_UH)?$", re.I), "l_shim_h", 1.0),
    (re.compile(r"^(?:DAB_)?L_?LK(?:_H|_UH)?$", re.I), "l_lk_h", 1.0),
    (re.compile(r"^(?:XFMR|LLC|PSFB|DAB)?_?L_?(?:M|MAG)(?:_H|_UH|_MH)?$", re.I), "lm_h", 1.0),
    (re.compile(r"^(?:BUCK|BOOST|PSFB)?_?L_?(?:OUT|FILTER|BUCK|BOOST|F)?_(?:H|UH|MH)$|^(?:BUCK|BOOST|PSFB)_L_(?:OUT|FILTER|BUCK|BOOST|F)$", re.I), "l_h", 1.0),
    (re.compile(r"^(?:LLC_)?C_?(?:R|RES)(?:_F|_NF|_UF|_PF)?$", re.I), "cr_f", 1.0),
    (re.compile(r"^(?:BUCK|BOOST|LLC|PSFB|DAB)?_?C_?OUT(?:_F|_UF|_MF)?$", re.I), "c_f", 1.0),
    (re.compile(r"^(?:XFMR_)?N_?P(?:_TURNS)?$", re.I), "np_turns", 1.0),
    (re.compile(r"^(?:XFMR_)?N_?S(?:_TURNS)?$", re.I), "ns_turns", 1.0),
    (re.compile(r"^(?:XFMR_)?(?:TURNS_RATIO|XFMR_RATIO)$", re.I), "turns_ratio", 1.0),
    (re.compile(r"^(?:CTRL|VLOOP|PI|BUCK)?_?KP(?:_V)?$", re.I), "kp", 1.0),
    (re.compile(r"^(?:CTRL|VLOOP|PI|BUCK)?_?KI(?:_V)?$", re.I), "ki", 1.0),
)


def map_constants(
    resolved: list[dict[str, Any]],
    custom_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map resolved header constants to SIM_YS parameters, detecting conflicts and unmapped macros."""
    mapped: dict[str, dict[str, Any]] = {}
    conflicts: list[dict[str, Any]] = []
    unmapped: list[dict[str, Any]] = []
    cmap = custom_map or {}

    for item in resolved:
        name = item["name"]
        param_key: str | None = None
        scale = 1.0
        rule_source = "builtin"

        if name in cmap:
            spec = cmap[name]
            rule_source = "custom_map"
            if isinstance(spec, str):
                param_key = spec
            elif isinstance(spec, dict) and isinstance(spec.get("param"), str):
                param_key = spec["param"]
                scale = float(spec.get("scale", 1.0))
        else:
            for pattern, key, base_scale in _BUILTIN_RULES:
                if pattern.match(name):
                    param_key = key
                    scale = _scale_from_name(name, base_scale)
                    break

        if param_key is None:
            unmapped.append({
                "name": name,
                "value": item["value"],
                "file": item["file"],
                "line": item["line"],
                "kind": item["kind"],
            })
            continue

        scaled_val = float(item["value"]) * scale
        record = {
            "param": param_key,
            "value": scaled_val,
            "macro": name,
            "raw_value": item["value"],
            "scale": scale,
            "raw_expr": item["raw_expr"],
            "file": item["file"],
            "line": item["line"],
            "kind": item["kind"],
            "rule": rule_source,
        }
        if param_key in mapped:
            existing = mapped[param_key]
            denom = max(abs(existing["value"]), abs(scaled_val), 1e-12)
            if abs(existing["value"] - scaled_val) / denom > 1e-3:
                conflicts.append({
                    "param": param_key,
                    "first": existing,
                    "second": record,
                })
                # Custom map wins over builtin if second is custom_map
                if rule_source == "custom_map" and existing["rule"] != "custom_map":
                    mapped[param_key] = record
        else:
            mapped[param_key] = record

    # Derive deadtime_ns from deadtime_counts + clock_hz if direct deadtime_ns absent
    if "deadtime_counts" in mapped and "deadtime_ns" not in mapped and "clock_hz" in mapped:
        cnt_rec = mapped.pop("deadtime_counts")
        clk = mapped["clock_hz"]["value"]
        if clk > 0:
            mapped["deadtime_ns"] = {
                **cnt_rec,
                "param": "deadtime_ns",
                "value": cnt_rec["value"] * 1e9 / clk,
                "rule": "derived_from_counts",
            }

    # Derive fsw_hz from clock_hz + max_pwm_count (assuming up_down) if fsw_hz not explicitly present
    if "fsw_hz" not in mapped and "clock_hz" in mapped and "max_pwm_count" in mapped:
        clk_rec = mapped["clock_hz"]
        prd_rec = mapped["max_pwm_count"]
        if prd_rec["value"] > 0:
            mapped["fsw_hz"] = {
                "param": "fsw_hz",
                "value": clk_rec["value"] / (2.0 * prd_rec["value"]),
                "macro": f"{clk_rec['macro']}/{prd_rec['macro']}",
                "raw_value": prd_rec["value"],
                "scale": 1.0,
                "raw_expr": "clock_hz / (2 * max_pwm_count)",
                "file": prd_rec["file"],
                "line": prd_rec["line"],
                "kind": "derived",
                "rule": "derived_from_tbprd",
            }

    return {
        "mapped": mapped,
        "conflicts": conflicts,
        "unmapped_constants": unmapped,
    }


def _extract_netlist_values(netlist: dict[str, Any]) -> dict[str, tuple[str, float]]:
    """Extract comparable physical/DSP values from a sim_ys.mna_netlist.v1 dict."""
    vals: dict[str, tuple[str, float]] = {}
    bindings = netlist.get("dsp_bindings") or {}
    clk = bindings.get("clock_hz")
    if isinstance(clk, (int, float)) and not isinstance(clk, bool):
        vals["clock_hz"] = ("dsp_bindings.clock_hz", float(clk))
    mods = bindings.get("modulators") or []
    if mods and isinstance(mods[0], dict):
        m0 = mods[0]
        prd = m0.get("max_pwm_count")
        if isinstance(prd, (int, float)) and not isinstance(prd, bool):
            vals["max_pwm_count"] = ("dsp_bindings.modulators.0.max_pwm_count", float(prd))
            if "clock_hz" in vals and prd > 0:
                div = 2.0 if m0.get("count_mode", "up_down") == "up_down" else 1.0
                vals["fsw_hz"] = ("derived(clock_hz,max_pwm_count)", vals["clock_hz"][1] / (div * float(prd)))
        db = m0.get("red_counts", m0.get("red_counts_a"))
        if isinstance(db, (int, float)) and not isinstance(db, bool) and "clock_hz" in vals and vals["clock_hz"][1] > 0:
            vals["deadtime_ns"] = ("derived(red_counts,clock_hz)", float(db) * 1e9 / vals["clock_hz"][1])

    adcs = bindings.get("adc") or []
    if adcs and isinstance(adcs[0], dict):
        span = adcs[0].get("phys_span")
        if isinstance(span, (int, float)) and not isinstance(span, bool):
            vals["adc_phys_span"] = ("dsp_bindings.adc.0.phys_span", float(span))

    ctrl = netlist.get("control") or {}
    if isinstance(ctrl, dict):
        for k_src, k_dst in (("ref_v", "vout_v"), ("kp", "kp"), ("ki", "ki")):
            v = ctrl.get(k_src)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                vals[k_dst] = (f"control.{k_src}", float(v))

    for el in netlist.get("elements") or []:
        if not isinstance(el, dict):
            continue
        name = el.get("name", "")
        etype = el.get("type", "")
        if name in ("Vin", "Vdc") and etype == "vdc" and "v" in el:
            vals["vin_v"] = (f"elements.{name}.v", float(el["v"]))
        elif name == "Rload" and etype == "resistor" and "r" in el:
            vals["r_load_ohm"] = ("elements.Rload.r", float(el["r"]))
        elif name in ("Lf", "Lout") and etype == "inductor" and "l" in el:
            vals["l_h"] = (f"elements.{name}.l", float(el["l"]))
        elif name == "Lb" and etype == "sat_inductor" and "l0" in el:
            vals["l_h"] = ("elements.Lb.l0", float(el["l0"]))
        elif name == "Lr" and etype == "inductor" and "l" in el:
            vals["lr_h"] = ("elements.Lr.l", float(el["l"]))
        elif name == "Lshim" and etype == "inductor" and "l" in el:
            vals["l_shim_h"] = ("elements.Lshim.l", float(el["l"]))
        elif name == "Llk" and etype == "inductor" and "l" in el:
            vals["l_lk_h"] = ("elements.Llk.l", float(el["l"]))
        elif name == "Cr" and etype == "capacitor" and "c" in el:
            vals["cr_f"] = ("elements.Cr.c", float(el["c"]))
        elif name == "Cout" and etype == "capacitor" and "c" in el:
            vals["c_f"] = ("elements.Cout.c", float(el["c"]))
        elif name == "T1" and etype in ("transformer", "coupled_inductor"):
            if "ratio" in el:
                vals["turns_ratio"] = ("elements.T1.ratio", float(el["ratio"]))
            if "l_mag" in el:
                vals["lm_h"] = ("elements.T1.l_mag", float(el["l_mag"]))
    return vals


def compare_with_netlist(
    mapped: dict[str, dict[str, Any]],
    netlist_path: Path,
    tol_rel: float = 0.005,
) -> dict[str, Any]:
    """Audit firmware header parameters against an existing MNA netlist.json."""
    netlist = json.loads(netlist_path.read_text(encoding="utf-8"))
    sim_vals = _extract_netlist_values(netlist)

    items: list[dict[str, Any]] = []
    match_count = 0
    drift_count = 0
    for param, fw_rec in sorted(mapped.items()):
        if param not in sim_vals:
            continue
        sim_path, sim_val = sim_vals[param]
        fw_val = float(fw_rec["value"])
        denom = max(abs(fw_val), abs(sim_val), 1e-12)
        rel_diff = abs(fw_val - sim_val) / denom
        matched = abs(fw_val - sim_val) <= max(1e-12, tol_rel * denom)
        status = "MATCH" if matched else "DRIFT"
        if matched:
            match_count += 1
        else:
            drift_count += 1
        items.append({
            "param": param,
            "status": status,
            "macro": fw_rec["macro"],
            "file": fw_rec["file"],
            "line": fw_rec["line"],
            "fw_value": fw_val,
            "sim_path": sim_path,
            "sim_value": sim_val,
            "rel_diff_pct": round(rel_diff * 100.0, 4),
        })
    return {
        "schema": "sim_ys.header_drift.v1",
        "netlist": str(netlist_path),
        "status": "DRIFT" if drift_count else "MATCH",
        "match_count": match_count,
        "drift_count": drift_count,
        "items": items,
    }


def _filter_params_for_topology(kind: str, mapped: dict[str, dict[str, Any]]) -> dict[str, Any]:
    schema = tp.describe_topology(kind)["parameters"]
    allowed = {
        item["key"]
        for tier in ("core", "topology", "optional")
        for item in schema[tier]
    }
    filtered: dict[str, Any] = {}
    for key, rec in mapped.items():
        if key in allowed:
            filtered[key] = rec["value"]
    return filtered


def _render_provenance_section(
    mapped: dict[str, dict[str, Any]],
    conflicts: list[dict[str, Any]],
    unmapped: list[dict[str, Any]],
    unresolved: list[dict[str, Any]],
    drift: dict[str, Any] | None = None,
) -> str:
    lines = [
        "## 固件源码参数溯源（Firmware Header Provenance）",
        "",
        "| 仿真参数 | 固件宏 / 常量 | 源码位置 (`file:line`) | 原始表达式 | 换算后数值 (SI) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for param, rec in sorted(mapped.items()):
        loc = f"{Path(rec['file']).name}:{rec['line']}"
        lines.append(
            f"| `{param}` | `{rec['macro']}` | `{loc}` | `{rec['raw_expr']}` | `{rec['value']:.6g}` |"
        )
    if conflicts:
        lines.extend(["", "### 冲突宏告警（Conflicts）", ""])
        for c in conflicts:
            f1 = f"{Path(c['first']['file']).name}:{c['first']['line']}"
            f2 = f"{Path(c['second']['file']).name}:{c['second']['line']}"
            lines.append(
                f"- `{c['param']}`: `{c['first']['macro']}` (`{f1}` = `{c['first']['value']:g}`) "
                f"vs `{c['second']['macro']}` (`{f2}` = `{c['second']['value']:g}`)"
            )
    if drift is not None:
        lines.extend([
            "",
            f"### 固件 ↔ 仿真漂移对账（{drift['status']}）",
            "",
            f"- 核对总数：`{drift['match_count'] + drift['drift_count']}` · 匹配：`{drift['match_count']}` · 漂移：`{drift['drift_count']}`",
            "",
            "| 参数 | 状态 | 固件位置 | 固件值 | 仿真模型值 | 偏差 |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for item in drift["items"]:
            loc = f"{Path(item['file']).name}:{item['line']}"
            lines.append(
                f"| `{item['param']}` | `{item['status']}` | `{item['macro']}` (`{loc}`) | "
                f"`{item['fw_value']:.6g}` | `{item['sim_value']:.6g}` (`{item['sim_path']}`) | `{item['rel_diff_pct']}%` |"
            )
    lines.extend([
        "",
        f"- 未映射常量数量：`{len(unmapped)}`（未自动匹配规则，已保留在 JSON 清单中供审阅）",
        f"- 未求值表达式数量：`{len(unresolved)}`",
    ])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="header_param_import.py",
        description=__doc__,
    )
    parser.add_argument("headers", nargs="+", type=Path, help="Header file(s) or directories to scan (read-only)")
    parser.add_argument("--map", dest="map_file", type=Path, help="Optional JSON file mapping macro_name -> param_key")
    parser.add_argument("--topology", help="Target topology kind (e.g. buck, boost, llc, psfb, dab)")
    parser.add_argument("--out-params", type=Path, help="Write extracted topology_params JSON to path")
    parser.add_argument("--out-dir", type=Path, help="Directly scaffold topology into directory with provenance")
    parser.add_argument("--out-report", type=Path, help="Write standalone Markdown provenance/drift report")
    parser.add_argument("--compare-netlist", type=Path, help="Compare extracted header params against MNA netlist.json")
    parser.add_argument("--fail-on-drift", action="store_true", help="Exit with code 1 if drift is detected")
    parser.add_argument("--force", action="store_true", help="Overwrite existing files in --out-dir")
    parser.add_argument("--validate", action="store_true", help="Run sim_spec and netlist validators when using --out-dir")
    parser.add_argument("--no-svg", action="store_true", help="Skip rendering topology.svg when using --out-dir")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output")
    args = parser.parse_args(argv)

    if args.out_dir is not None and not args.topology:
        print("error: --out-dir requires --topology", file=sys.stderr)
        return 2

    custom_map: dict[str, Any] = {}
    if args.map_file is not None:
        try:
            loaded_map = json.loads(args.map_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"error: cannot read --map file {args.map_file}: {exc}", file=sys.stderr)
            return 2
        if not isinstance(loaded_map, dict):
            print(f"error: --map file {args.map_file} must be a JSON object", file=sys.stderr)
            return 2
        custom_map = loaded_map

    try:
        raw_items = extract_header_constants(args.headers)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    resolved, unresolved = evaluate_constants(raw_items)
    mapped_res = map_constants(resolved, custom_map=custom_map)
    mapped = mapped_res["mapped"]
    conflicts = mapped_res["conflicts"]
    unmapped = mapped_res["unmapped_constants"]

    drift: dict[str, Any] | None = None
    if args.compare_netlist is not None:
        if not args.compare_netlist.is_file():
            print(f"error: --compare-netlist file not found: {args.compare_netlist}", file=sys.stderr)
            return 2
        drift = compare_with_netlist(mapped, args.compare_netlist)

    topo_params: dict[str, Any]
    if args.topology:
        try:
            topo_params = _filter_params_for_topology(args.topology, mapped)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    else:
        topo_params = {k: rec["value"] for k, rec in sorted(mapped.items())}

    if args.out_params is not None:
        args.out_params.parent.mkdir(parents=True, exist_ok=True)
        args.out_params.write_text(json.dumps(topo_params, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    scaffold_out: dict[str, Any] | None = None
    if args.out_dir is not None:
        from tools import init_topology

        params_tmp = args.out_dir.resolve()
        params_tmp.mkdir(parents=True, exist_ok=True)
        extracted_file = params_tmp / ".extracted_params.tmp.json"
        extracted_file.write_text(json.dumps(topo_params, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = init_topology._scaffold(
                    args.topology,
                    str(args.out_dir),
                    args.force,
                    args.validate,
                    params_file=extracted_file,
                    no_svg=args.no_svg,
                    as_json=True,
                )
        finally:
            extracted_file.unlink(missing_ok=True)
        if rc != 0:
            if args.json and buf.getvalue().strip():
                print(buf.getvalue().strip())
            elif buf.getvalue().strip():
                print(buf.getvalue().strip(), file=sys.stderr)
            return rc
        scaffold_out = json.loads(buf.getvalue())

        # Embed firmware provenance into param_confirmation.json and param_confirmation.md
        prov_doc = {
            "mapped": mapped,
            "conflicts": conflicts,
            "unmapped_constants": unmapped,
            "unresolved": unresolved,
        }
        conf_json_path = args.out_dir / "param_confirmation.json"
        conf_data = json.loads(conf_json_path.read_text(encoding="utf-8"))
        conf_data["firmware_provenance"] = prov_doc
        conf_json_path.write_text(json.dumps(conf_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        conf_md_path = args.out_dir / "param_confirmation.md"
        existing_md = conf_md_path.read_text(encoding="utf-8")
        conf_md_path.write_text(
            existing_md + "\n" + _render_provenance_section(mapped, conflicts, unmapped, unresolved, drift),
            encoding="utf-8",
        )

    prov_md = _render_provenance_section(mapped, conflicts, unmapped, unresolved, drift)
    if args.out_report is not None:
        args.out_report.parent.mkdir(parents=True, exist_ok=True)
        args.out_report.write_text(prov_md, encoding="utf-8")

    drift_failed = bool(args.fail_on_drift and drift is not None and drift["drift_count"] > 0)
    payload = {
        "schema": "sim_ys.header_import.v1",
        "status": "DRIFT" if drift_failed else "OK",
        "headers": [str(p.resolve()) for p in _collect_header_files(args.headers)],
        "topology": args.topology,
        "topology_params": topo_params,
        "mapped": mapped,
        "conflicts": conflicts,
        "unmapped_constants": unmapped,
        "unresolved": unresolved,
        "drift": drift,
        "scaffold": scaffold_out,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(prov_md.rstrip())
        if scaffold_out:
            print(f"\nScaffolded topology '{args.topology}' into {args.out_dir} (with file:line provenance).")

    return 1 if drift_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
