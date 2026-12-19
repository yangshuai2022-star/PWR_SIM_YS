#!/usr/bin/env python3
"""Unified Agent & User Preflight: checks Python, C compiler, core ABI, config tolerances, sim_spec, and MCU SIL coverage."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "python", ROOT / "scope"):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)

from sim_ys import abi_version, find_core_library, version_string
from tools.c_toolchain import CompilerNotFoundError, detect_c_compiler
from tools.mcu_adapter_preflight import preflight as mcu_preflight
from tools import validate_mna_netlist
from tools.validate_sim_spec import validate_sim_spec_file
from tools.validate_user_config import validate_project_config


def _audit_numerical_tolerances(config_path: Path) -> list[dict]:
    findings: list[dict] = []
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [{"level": "error", "message": f"Failed to parse {config_path}: {exc}"}]
    sim = data.get("simulation", {}) if isinstance(data, dict) else {}
    plant = data.get("plant", {}) if isinstance(data, dict) else {}
    rtol = sim.get("rtol")
    atol = sim.get("atol")
    min_step = sim.get("min_step_s", 1e-14)
    event_tol = sim.get("event_tol_s", 1e-12)
    coss = plant.get("coss_f", 0.0)
    if isinstance(rtol, (int, float)) and rtol < 1e-8:
        findings.append({"level": "warning", "message": f"simulation.rtol={rtol:g} is unusually tight; recommended 1e-5..1e-6."})
    if isinstance(atol, (int, float)) and coss and coss > 0 and atol < 1e-5:
        findings.append({"level": "warning", "message": f"simulation.atol={atol:g} with coss_f={coss:g} risks SIM_STEP_FAILED; prefer 1e-4..1e-3 on fast switching nodes."})
    if isinstance(event_tol, (int, float)) and isinstance(min_step, (int, float)) and event_tol < min_step:
        findings.append({"level": "error", "message": f"event_tol_s ({event_tol:g}) < min_step_s ({min_step:g}) violates solver invariant."})
    return findings


def _is_mna_netlist_file(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(data, dict) and data.get("schema") == "sim_ys.mna_netlist.v1"


def run_preflight(
    *,
    spec: Path | None = None,
    config: Path | None = None,
    netlist: Path | None = None,
    device: str | None = None,
    require: list[str] | None = None,
) -> dict:
    blockers: list[str] = []
    warnings: list[str] = []

    py_ok = sys.version_info >= (3, 10)
    if not py_ok:
        blockers.append(f"Python >= 3.10 required, got {platform.python_version()}")

    pkg_status = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "scipy", "PySide6", "pyqtgraph", "jsonschema", "pycparser")
    }
    if not pkg_status["numpy"]:
        blockers.append("Missing required Python package: numpy")
    for opt in ("scipy", "PySide6", "pyqtgraph"):
        if not pkg_status[opt]:
            warnings.append(f"Optional package '{opt}' not installed (required for FRA/Scope GUI).")
    for opt in ("jsonschema", "pycparser"):
        if not pkg_status[opt]:
            warnings.append(f"Optional package '{opt}' not installed (required for MCP/System SIL).")

    try:
        cc_raw = detect_c_compiler()
    except CompilerNotFoundError:
        cc_raw = None
        warnings.append("No C99 compiler detected (OK for prebuilt runners; required for custom C plants/plugins).")
    except RuntimeError as exc:
        cc_raw = None
        blockers.append(f"C compiler configuration: {exc}")
    cc = (
        {"command": list(cc_raw.command), "system": cc_raw.system, "msvc": cc_raw.msvc}
        if cc_raw is not None
        else None
    )
    core_lib = find_core_library(ROOT)
    core_info: dict[str, object] = {"library": str(core_lib) if core_lib else None, "abi_version": None, "version": None}
    if core_lib is None:
        blockers.append("sim_ys_core shared library not found. Restore matching lib/ and bin/ for your platform (DC/SETUP_GUIDE.md) or build the core in a source checkout.")
    else:
        try:
            core_info["abi_version"] = abi_version(core_lib)
            core_info["version"] = version_string(core_lib)
        except Exception as exc:
            blockers.append(f"Failed to load sim_ys_core ABI from {core_lib}: {exc}")

    spec_report = None
    if spec is not None:
        errs, warns = validate_sim_spec_file(spec)
        spec_report = {"path": str(spec), "errors": errs, "warnings": warns}
        blockers.extend(f"sim_spec: {e}" for e in errs)
        warnings.extend(f"sim_spec: {w}" for w in warns)

    if config is not None and netlist is None and _is_mna_netlist_file(config):
        netlist = config
        config = None

    config_report = None
    if config is not None:
        errs, warns = validate_project_config(config)
        tol_findings = _audit_numerical_tolerances(config)
        config_report = {"path": str(config), "errors": errs, "warnings": warns, "tolerance_audit": tol_findings}
        blockers.extend(f"config: {e}" for e in errs)
        warnings.extend(f"config: {w}" for w in warns)
        for item in tol_findings:
            (blockers if item["level"] == "error" else warnings).append(f"tolerance: {item['message']}")

    netlist_report = None
    if netlist is not None:
        nl_errs, nl_warns = validate_mna_netlist.validate_mna_netlist_file(netlist)
        topo_checked = False
        if not nl_errs:
            runner = validate_mna_netlist._find_runner(None)
            if runner is not None:
                t_errs, t_warns = validate_mna_netlist.check_topology(netlist, runner)
                nl_errs.extend(t_errs)
                nl_warns.extend(t_warns)
                topo_checked = True
            else:
                nl_warns.append("topology: mna_netlist_runner not built; skipped C topology check")
        netlist_report = {
            "path": str(netlist),
            "topology_checked": topo_checked,
            "errors": nl_errs,
            "warnings": nl_warns,
        }
        blockers.extend(f"netlist: {e}" for e in nl_errs)
        warnings.extend(f"netlist: {w}" for w in nl_warns)

    mcu_report = None
    if device is not None:
        try:
            mcu_report = mcu_preflight(device, require or [])
            if mcu_report["status"] == "BLOCKED":
                blockers.append(
                    f"MCU SIL blocked for {device}: missing {', '.join(mcu_report['missing_or_unknown'])}"
                )
        except ValueError as exc:
            blockers.append(str(exc))

    status = "PASS" if not blockers else "BLOCKED"
    return {
        "schema": "sim_ys.agent_preflight.v1",
        "status": status,
        "repo_root": str(ROOT),
        "python": {"executable": sys.executable, "version": platform.python_version(), "ok": py_ok},
        "packages": pkg_status,
        "c_compiler": cc,
        "core": core_info,
        "spec": spec_report,
        "config": config_report,
        "netlist": netlist_report,
        "mcu_sil": mcu_report,
        "blockers": blockers,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, help="Optional sim_spec.json to validate")
    parser.add_argument("--config", type=Path, help="Optional 01_sim_config.json (or MNA netlist.json) to validate & audit")
    parser.add_argument("--netlist", type=Path, help="Optional sim_ys.mna_netlist.v1 JSON to validate (schema + physical + topology)")
    parser.add_argument("--device", help="Optional MCU target (e.g. f280049c, f280039c) for SIL preflight")
    parser.add_argument("--require", action="append", default=[], metavar="CAPABILITY",
                        help="Required MCU SIL capability (repeatable, used with --device)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args(argv)

    report = run_preflight(
        spec=args.spec,
        config=args.config,
        netlist=args.netlist,
        device=args.device,
        require=args.require,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"SIM_YS Agent Preflight: {report['status']}")
        print(f"  Python    : {report['python']['version']} ({report['python']['executable']})")
        print(f"  Core ABI  : v{report['core']['abi_version']} ({report['core']['version']}) @ {report['core']['library']}")
        print(f"  C Compiler: {report['c_compiler'] or 'not found'}")
        print(f"  Packages  : {', '.join(f'{k}={v}' for k, v in report['packages'].items())}")
        if report["netlist"]:
            nl = report["netlist"]
            print(f"  Netlist   : {nl['path']} (errors={len(nl['errors'])}, warnings={len(nl['warnings'])}, topo={nl['topology_checked']})")
        if report["mcu_sil"]:
            m = report["mcu_sil"]
            print(f"  MCU SIL   : {m['device']} -> {m['status']} ({m['qualification']})")
        for w in report["warnings"]:
            print(f"  [WARN]  {w}")
        for b in report["blockers"]:
            print(f"  [BLOCK] {b}")
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
