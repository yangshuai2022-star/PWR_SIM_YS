#!/usr/bin/env python3
"""Declarative On-Chip AFE Specification Validator & Catalog (P1-01)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SUPPORTED_AFE_TYPES = frozenset({
    "comparator",
    "csa",
    "zcd",
    "slope_comp",
    "ota",
    "rc_debounce",
    "por_uvlo",
    "gate_driver",
    "optocoupler",
    "pin_mux",
})

_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "comparator": ("name", "positive", "negative", "output"),
    "csa": ("name", "input", "output", "gain"),
    "zcd": ("name", "input", "output"),
    "slope_comp": ("name", "output", "slope_v_per_s"),
    "ota": ("name", "ref", "fb", "output", "gm_a_per_v"),
    "rc_debounce": ("name", "input", "output"),
    "por_uvlo": ("name", "supply", "output", "v_on", "v_off"),
    "gate_driver": ("name", "hs_in", "ls_in", "hs_out", "ls_out", "deadtime_ns"),
    "optocoupler": ("name", "i_led", "i_out", "ctr"),
    "pin_mux": ("name", "output", "settle_s"),
}


def validate_afe_spec(spec: dict[str, Any]) -> list[str]:
    """Validate a declarative AFE block list (`sim_ys.ams_afe.v1`). Returns error list."""
    errors: list[str] = []
    if not isinstance(spec, dict):
        return ["AFE spec root must be a JSON object"]
    blocks = spec.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        return ["AFE spec requires a non-empty 'blocks' list"]

    seen_names: set[str] = set()
    for idx, blk in enumerate(blocks):
        ctx = f"blocks[{idx}]"
        if not isinstance(blk, dict):
            errors.append(f"{ctx}: must be an object")
            continue
        btype = str(blk.get("type", "")).strip().lower()
        if btype not in SUPPORTED_AFE_TYPES:
            errors.append(f"{ctx}.type: unsupported AFE type {btype!r}")
            continue
        for req in _REQUIRED_FIELDS[btype]:
            if req not in blk or blk[req] is None:
                errors.append(f"{ctx}: missing required field {req!r} for {btype}")
        name = str(blk.get("name", "")).strip()
        if name:
            if name in seen_names:
                errors.append(f"{ctx}.name: duplicate AFE block name {name!r}")
            seen_names.add(name)
        if btype == "por_uvlo" and "v_on" in blk and "v_off" in blk:
            if float(blk["v_on"]) <= float(blk["v_off"]):
                errors.append(f"{ctx}: por_uvlo requires v_on > v_off")
        if btype == "comparator":
            if float(blk.get("hysteresis_v", 0.0)) < 0.0:
                errors.append(f"{ctx}: hysteresis_v must be >= 0")
            if float(blk.get("min_pulse_width_s", 0.0)) < 0.0:
                errors.append(f"{ctx}: min_pulse_width_s must be >= 0")
            if float(blk.get("leb_edge_jitter_s", 0.0)) < 0.0:
                errors.append(f"{ctx}: leb_edge_jitter_s must be >= 0")
        if btype == "ota" and float(blk.get("sat_recovery_s", 0.0)) < 0.0:
            errors.append(f"{ctx}: sat_recovery_s must be >= 0")
        if btype == "pin_mux":
            if float(blk.get("settle_s", 0.0)) < 0.0:
                errors.append(f"{ctx}: settle_s must be >= 0")
            xtalk = float(blk.get("crosstalk_ratio", 0.0))
            if xtalk < 0.0 or xtalk > 1.0:
                errors.append(f"{ctx}: crosstalk_ratio must be in [0, 1]")
    return errors


def load_afe_spec(path: str | Path) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    errs = validate_afe_spec(raw)
    if errs:
        raise ValueError("Invalid AFE spec:\n  " + "\n  ".join(errs))
    return raw
