#!/usr/bin/env python3
"""AI-Native guardrails for SIM_YS CLI & Agents.

Provides:
- ``poka_yoke_error``: self-healing structured error envelope (`sim_ys.agent_error.v1`)
  so Agents can recover in a single turn instead of guessing.
- ``check_si_sanity``: deterministic power-electronics SI magnitude and timing
  sanity checks that reject obvious LLM unit errors (e.g. `47` F vs `47e-6` F,
  `100` Hz vs `100e3` Hz, `100` s deadtime vs `100e-9` s) before running C solvers.
- ``extract_first_compiler_error``: extracts the first actionable error line from
  noisy CMake / gcc / clang / MSVC logs.
"""

from __future__ import annotations

import math
import re
from typing import Any


def poka_yoke_error(
    code: str,
    cause: str,
    *,
    received: Any = None,
    expected: Any = None,
    offending_field: str | None = None,
    fix_cmd: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a compact self-healing error envelope."""
    doc: dict[str, Any] = {
        "schema": "sim_ys.agent_error.v1",
        "status": "ERROR",
        "code": str(code),
        "cause": str(cause),
    }
    if offending_field:
        doc["offending_field"] = offending_field
    if received is not None:
        doc["received"] = received
    if expected is not None:
        doc["expected"] = expected
    if fix_cmd:
        doc["fix_cmd"] = fix_cmd
    if details:
        doc["details"] = details
    return doc


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _walk_si(
    node: Any,
    path: str,
    violations: list[dict[str, Any]],
    *,
    f_sw_ctx: float | None = None,
) -> None:
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _walk_si(item, f"{path}[{idx}]", violations, f_sw_ctx=f_sw_ctx)
        return
    if not isinstance(node, dict):
        return

    # Local f_sw discovery for deadtime cross-check
    local_fsw = f_sw_ctx
    for fk in ("f_sw_hz", "switching_freq_hz", "pwm_freq_hz", "f_sw"):
        if _is_num(node.get(fk)) and float(node[fk]) > 0.0:
            local_fsw = float(node[fk])
            break

    elem_type = str(node.get("type", "")).lower()

    # Check MNA element fields ("c", "l", "coss_f", "r_esr", etc.)
    if elem_type == "capacitor" and "c" in node and _is_num(node["c"]):
        v = float(node["c"])
        if v <= 0.0 or v > 1.0:
            violations.append(
                {
                    "field": f"{path}.c",
                    "value": v,
                    "expected": "(0, 1.0] F",
                    "cause": f"Capacitor value {v:g} F is outside normal power-electronics range (unit error: forgot e-6 for µF?)",
                    "fix_hint": f"If you meant {v:g} µF, use {v * 1e-6:.6g}; pass --allow-extreme-si to override.",
                }
            )
    if elem_type == "inductor" and "l" in node and _is_num(node["l"]):
        v = float(node["l"])
        if v <= 0.0 or v > 1.0:
            violations.append(
                {
                    "field": f"{path}.l",
                    "value": v,
                    "expected": "(0, 1.0] H",
                    "cause": f"Inductor value {v:g} H is outside normal power-electronics range (unit error: forgot e-6 for µH?)",
                    "fix_hint": f"If you meant {v:g} µH, use {v * 1e-6:.6g}; pass --allow-extreme-si to override.",
                }
            )

    # Named SI keys across sim_spec, netlist, and 01_sim_config
    cap_keys = ("c_f", "c_out_f", "c_in_f", "coss_f", "c_res_f", "c_fly_f")
    ind_keys = ("l_h", "l_main_h", "lm_h", "lr_h", "l_out_h", "l_in_h")
    fsw_keys = ("f_sw_hz", "switching_freq_hz", "pwm_freq_hz")
    dt_keys = ("deadtime_s", "deadtime_red_s", "deadtime_fed_s", "db_red_s", "db_fed_s")
    tstop_keys = ("t_stop_s", "stop_s")
    duty_keys = ("duty", "duty_init", "duty_cycle")

    for k, raw in node.items():
        fpath = f"{path}.{k}" if path else k
        if not _is_num(raw):
            continue
        v = float(raw)
        kl = k.lower()
        if kl in cap_keys:
            if v < 0.0 or (kl != "coss_f" and v == 0.0) or v > 1.0:
                violations.append(
                    {
                        "field": fpath,
                        "value": v,
                        "expected": "(0, 1.0] F" if kl != "coss_f" else "[0, 1.0] F",
                        "cause": f"Capacitance {v:g} F looks physically implausible (check µF/nF/pF scaling).",
                        "fix_hint": f"Use SI Farads (e.g. {v * 1e-6:.6g} for µF) or --allow-extreme-si.",
                    }
                )
        elif kl in ind_keys:
            if v <= 0.0 or v > 1.0:
                violations.append(
                    {
                        "field": fpath,
                        "value": v,
                        "expected": "(0, 1.0] H",
                        "cause": f"Inductance {v:g} H looks physically implausible (check µH/mH scaling).",
                        "fix_hint": f"Use SI Henrys (e.g. {v * 1e-6:.6g} for µH) or --allow-extreme-si.",
                    }
                )
        elif kl in fsw_keys:
            if v < 100.0 or v > 50e6:
                violations.append(
                    {
                        "field": fpath,
                        "value": v,
                        "expected": "[100, 5e7] Hz",
                        "cause": f"Switching frequency {v:g} Hz is outside power-converter range (forgot e3 for kHz?).",
                        "fix_hint": f"If you meant {v:g} kHz, use {v * 1e3:.6g}; or --allow-extreme-si.",
                    }
                )
        elif kl in dt_keys:
            max_dt = 1e-3 if local_fsw is None else min(1e-3, 0.25 / local_fsw)
            if v < 0.0 or v >= max_dt:
                violations.append(
                    {
                        "field": fpath,
                        "value": v,
                        "expected": f"[0, {max_dt:.3e}) s",
                        "cause": f"Deadtime {v:g} s exceeds safe fraction of switching period (forgot e-9 for ns?).",
                        "fix_hint": f"If you meant {v:g} ns, use {v * 1e-9:.6g}; or --allow-extreme-si.",
                    }
                )
        elif kl in tstop_keys:
            if v <= 0.0 or v > 60.0:
                violations.append(
                    {
                        "field": fpath,
                        "value": v,
                        "expected": "(0, 60.0] s",
                        "cause": f"Simulation stop time {v:g} s is excessive or non-positive (forgot e-3 for ms?).",
                        "fix_hint": f"If you meant {v:g} ms, use {v * 1e-3:.6g}; or --allow-extreme-si.",
                    }
                )
        elif kl in duty_keys:
            if v < 0.0 or v > 1.0:
                violations.append(
                    {
                        "field": fpath,
                        "value": v,
                        "expected": "[0.0, 1.0]",
                        "cause": f"Duty cycle {v:g} is outside [0, 1] (forgot to divide percentage by 100?).",
                        "fix_hint": f"Use fractional duty in [0, 1] (e.g. {v / 100.0:.4g} for {v:g}%).",
                    }
                )

    # Cross-field step/tolerance checks on the same dict
    t_stop = node.get("t_stop_s", node.get("stop_s"))
    max_step = node.get("max_step_s", node.get("max_step"))
    min_step = node.get("min_step_s", node.get("min_step"))
    ev_tol = node.get("event_tol_s")
    if _is_num(t_stop) and _is_num(max_step) and float(max_step) >= float(t_stop):
        violations.append(
            {
                "field": f"{path}.max_step_s" if path else "max_step_s",
                "value": float(max_step),
                "expected": f"< {float(t_stop):g} s",
                "cause": "max_step_s must be strictly smaller than t_stop_s.",
                "fix_hint": f"Set max_step_s <= {float(t_stop) / 20.0:.3e}.",
            }
        )
    if _is_num(min_step) and _is_num(ev_tol) and float(ev_tol) < float(min_step):
        violations.append(
            {
                "field": f"{path}.event_tol_s" if path else "event_tol_s",
                "value": float(ev_tol),
                "expected": f">= {float(min_step):g} s",
                "cause": "event_tol_s must be >= min_step_s.",
                "fix_hint": f"Set event_tol_s >= {float(min_step):.3e} (default 1e-12).",
            }
        )

    for k, val in node.items():
        if isinstance(val, (dict, list)):
            child_path = f"{path}.{k}" if path else k
            _walk_si(val, child_path, violations, f_sw_ctx=local_fsw)


def check_si_sanity(doc: dict[str, Any], *, source_name: str = "") -> list[dict[str, Any]]:
    """Return structured SI unit / timing sanity violations (empty list when clean)."""
    if not isinstance(doc, dict):
        return []
    violations: list[dict[str, Any]] = []
    # Seed top-level switching frequency if declared anywhere at top or simulation block
    f_sw_ctx: float | None = None
    for block in (doc, doc.get("simulation") or {}, doc.get("dsp_peripherals") or {}):
        if isinstance(block, dict):
            for fk in ("f_sw_hz", "switching_freq_hz", "pwm_freq_hz"):
                if _is_num(block.get(fk)) and float(block[fk]) > 0.0:
                    f_sw_ctx = float(block[fk])
                    break
        if f_sw_ctx is not None:
            break
    _walk_si(doc, source_name, violations, f_sw_ctx=f_sw_ctx)
    return violations


_CLANG_ERR_RE = re.compile(r"^(?P<file>[^\s:]+):(?P<line>\d+)(?::(?P<col>\d+))?:\s*(?:fatal )?error:\s*(?P<msg>.+)$")
_MSVC_ERR_RE = re.compile(r"^(?P<file>[^(]+)\((?P<line>\d+)\):\s*(?:fatal )?error\s+[A-Z0-9]+:\s*(?P<msg>.+)$")


def extract_first_compiler_error(log_text: str) -> dict[str, Any]:
    """Extract the first actionable compiler/runtime error from build/run output."""
    lines = [ln.strip() for ln in (log_text or "").splitlines() if ln.strip()]
    for ln in lines:
        m = _CLANG_ERR_RE.match(ln) or _MSVC_ERR_RE.match(ln)
        if m:
            info: dict[str, Any] = {
                "file": m.group("file"),
                "line": int(m.group("line")),
                "message": m.group("msg").strip(),
            }
            if "col" in m.groupdict() and m.group("col"):
                info["column"] = int(m.group("col"))
            return info
    for ln in lines:
        low = ln.lower()
        if any(tok in low for tok in ("error:", "fail:", "failed", "exception", "traceback", "crime_scene")):
            return {"message": ln[:300]}
    return {"message": lines[-1][:300] if lines else "No diagnostic output recorded"}
