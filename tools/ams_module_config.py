#!/usr/bin/env python3
"""Declarative Pluggable Digital Module Configuration & Readiness Validator (P0-02).

Validates a chip module-mode manifest (`sim_ys.ams_modules.v1`) assigning each
digital module one of the 5 native SIM_YS execution modes:
    behavior | c_reference | rtl | lockstep | replay

Optionally cross-checks the manifest against `tools/ams_inspect.py` output on a
real project directory to confirm required C references / RTL adapters exist
before compilation, and emits `-D...` compile macro flags for progressive RTL
migration.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .ams_inspect import inspect_project

VALID_MODES = frozenset({"behavior", "c_reference", "rtl", "lockstep", "replay"})


@dataclass(frozen=True)
class ModuleModeSpec:
    name: str
    mode: str
    macro: str | None = None
    replay_file: str | None = None


def parse_module_config(data: dict[str, Any]) -> dict[str, ModuleModeSpec]:
    if not isinstance(data, dict):
        raise ValueError("module config root must be a JSON object")
    mods = data.get("modules")
    if not isinstance(mods, dict) or not mods:
        raise ValueError("module config requires a non-empty 'modules' object")
    parsed: dict[str, ModuleModeSpec] = {}
    for name, raw in mods.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("module name must be a non-empty string")
        if isinstance(raw, str):
            mode, macro, replay_file = raw.strip(), None, None
        elif isinstance(raw, dict):
            mode = str(raw.get("mode", "")).strip()
            macro = str(raw["macro"]).strip() if raw.get("macro") else None
            replay_file = str(raw["replay_file"]).strip() if raw.get("replay_file") else None
        else:
            raise ValueError(f"modules.{name}: must be a mode string or object")
        if mode not in VALID_MODES:
            raise ValueError(
                f"modules.{name}.mode: invalid mode {mode!r} (expected one of {sorted(VALID_MODES)})"
            )
        parsed[name.strip()] = ModuleModeSpec(
            name=name.strip(), mode=mode, macro=macro, replay_file=replay_file
        )
    return parsed


def load_module_config(path: str | Path) -> dict[str, ModuleModeSpec]:
    resolved = Path(path).expanduser().resolve()
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    return parse_module_config(raw)


def validate_against_project(
    config: dict[str, ModuleModeSpec],
    project_dir: str | Path,
) -> dict[str, Any]:
    """Cross-check module modes against actual C/SV/Shim artifacts in ``project_dir``."""
    inv = inspect_project(project_dir)
    by_name = {m["name"]: m for m in inv["modules"]}
    by_lower = {m["name"].lower(): m for m in inv["modules"]}

    issues: list[str] = []
    defines: list[str] = []
    resolved_plan: list[dict[str, Any]] = []

    for mod_name, spec in config.items():
        found = by_name.get(mod_name) or by_lower.get(mod_name.lower())
        if found is None:
            issues.append(f"{mod_name}: module not found in project")
            resolved_plan.append({"name": mod_name, "mode": spec.mode, "status": "BLOCKED"})
            continue

        needs_rtl = spec.mode in ("rtl", "lockstep")
        needs_c = spec.mode in ("c_reference", "lockstep")
        mod_issues: list[str] = []
        if needs_rtl and found["adapter_status"] != "FOUND":
            mod_issues.append(f"{mod_name}: mode={spec.mode} requires RTL adapter/shim")
        if needs_c and found["c_reference_status"] != "FOUND":
            mod_issues.append(f"{mod_name}: mode={spec.mode} requires C reference")
        if spec.mode == "replay" and not spec.replay_file:
            mod_issues.append(f"{mod_name}: mode=replay requires 'replay_file'")

        macro = spec.macro or (found["rtl_hook_macros"][0] if found["rtl_hook_macros"] else None)
        if needs_rtl and macro:
            defines.append(f"-D{macro}")

        issues.extend(mod_issues)
        resolved_plan.append({
            "name": found["name"],
            "mode": spec.mode,
            "macro": macro,
            "status": "READY" if not mod_issues else "BLOCKED",
            "issues": mod_issues,
        })

    return {
        "schema": "sim_ys.ams_module_plan.v1",
        "verdict": "READY" if not issues else "BLOCKED",
        "ready": not issues,
        "defines": sorted(set(defines)),
        "issues": issues,
        "modules": resolved_plan,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate SIM_YS pluggable digital module configuration.")
    parser.add_argument("config_json", help="Path to module mode config JSON")
    parser.add_argument("--project", required=True, help="Path to chip project directory")
    parser.add_argument("--json", action="store_true", help="Print JSON plan to stdout")
    args = parser.parse_args(argv)

    cfg = load_module_config(args.config_json)
    plan = validate_against_project(cfg, args.project)
    if args.json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    else:
        print(f"Module Plan Verdict : {plan['verdict']}")
        if plan["defines"]:
            print(f"RTL Compile Defines : {' '.join(plan['defines'])}")
        for m in plan["modules"]:
            print(f"  {m['name']:22s} mode={m['mode']:12s} status={m['status']}")
        for iss in plan["issues"]:
            print(f"  [BLOCKED] {iss}")
    return 0 if plan["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
