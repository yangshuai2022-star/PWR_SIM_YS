"""Unified command-line interface (`sim-ys`) for SIM_YS / PWR_SIM_YS."""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import subprocess
import sys

from ._core import abi_version, find_core_library, find_repo_root, version_string


USAGE = """Usage: sim-ys <command> [args...]

Core commands:
  info                       Show Python, C toolchain, and sim_ys_core ABI status
  preflight [args...]        Run environment, spec, config, and MCU SIL preflight
  demo <list|run|verify>     Run or verify TI reference demos
  run [args...]              Run a sim_spec.json matrix, MNA netlist, or user project
  validate <path>            Validate a sim_spec.json or 01_sim_config.json file
  migrate <src> --out <dst>  Convert legacy/MNA/demo config into sim_spec.v1
  analyze <wfs> [args...]    Headless waveform & gate-pair deadtime/ripple check
  diagnose [args...]         Produce diagnosis.v1 (with solver failure explanation)
  vv [args...]               Run reproducible V&V accuracy & convergence benchmarks
  workbench [args...]        Launch the primary SIM_YS modeling & review Workbench
  scope [wfs|--companion]    Launch Waveform Scope (or --companion live review mode)
  mcp                        Start the local stdio sim-ys-mcp server
  release-check [args...]    Run isolated Open-Core public release build & gate check
"""


def _sub_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    entries = [str(root), str(root / "python"), str(root / "scope")]
    existing = env.get("PYTHONPATH")
    if existing:
        entries.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(entries))
    return env


def _run_tool(script_rel: str, args: list[str], *, root: Path | None = None) -> int:
    repo = root or find_repo_root()
    script = repo / script_rel
    if not script.is_file():
        print(f"sim-ys: tool not found: {script}", file=sys.stderr)
        return 2
    proc = subprocess.run([sys.executable, str(script), *args], cwd=Path.cwd(), env=_sub_env(repo))
    return proc.returncode


def _cmd_info(args: list[str]) -> int:
    as_json = "--json" in args
    repo = find_repo_root()
    lib = find_core_library(repo)
    info: dict[str, object] = {
        "repo_root": str(repo),
        "python": sys.executable,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "core_library": str(lib) if lib else None,
        "core_abi_version": None,
        "core_version": None,
    }
    if lib is not None:
        try:
            info["core_abi_version"] = abi_version(lib)
            info["core_version"] = version_string(lib)
        except Exception as exc:  # pragma: no cover
            info["core_error"] = str(exc)
    if as_json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
    else:
        print(f"SIM_YS root : {info['repo_root']}")
        print(f"Python      : {info['python_version']} ({info['python']})")
        print(f"Core library: {info['core_library'] or 'NOT FOUND (run cmake --build build_cmake)'}")
        if info["core_abi_version"] is not None:
            print(f"Core ABI    : v{info['core_abi_version']} ({info['core_version']})")
    return 0 if info["core_abi_version"] is not None else 1


def _cmd_validate(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help"):
        print("Usage: sim-ys validate <sim_spec.json | 01_sim_config.json> [extra args...]")
        return 0
    target = Path(args[0])
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict) and data.get("schema") == "sim_ys.sim_spec.v1":
            return _run_tool("tools/validate_sim_spec.py", args)
        if isinstance(data, dict) and ("dsp_peripherals" in data or "plant" in data):
            return _run_tool("tools/validate_user_config.py", args)
    return _run_tool("tools/validate_sim_spec.py", args)


def _cmd_run(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help"):
        print("Usage:")
        print("  sim-ys run --spec <sim_spec.json> [run_matrix args...]")
        print("  sim-ys run <sim_spec.json> [run_matrix args...]")
        print("  sim-ys run <project_dir> [--mode closed-loop|open-loop] [--fra] [--open-scope]")
        print("  sim-ys run <netlist.json> [--t-stop S] [--wfs-out PATH] [--ctrl-plugin LIB]")
        return 0
    if args[0].startswith("-"):
        return _run_tool("tools/run_matrix.py", args)
    first = Path(args[0])
    rest = args[1:]
    if first.is_dir():
        if (first / "sim_spec.json").is_file() and "--mode" not in rest and "--fra" not in rest:
            return _run_tool("tools/run_matrix.py", ["--spec", str(first / "sim_spec.json"), *rest])
        if (first / "04_run_sim.py").is_file():
            proc = subprocess.run([sys.executable, str(first / "04_run_sim.py"), *rest], env=_sub_env(find_repo_root()))
            return proc.returncode
    if first.is_file() and first.suffix == ".json":
        try:
            data = json.loads(first.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        schema = data.get("schema") if isinstance(data, dict) else None
        if schema == "sim_ys.sim_spec.v1":
            return _run_tool("tools/run_matrix.py", ["--spec", str(first), *rest])
        if schema == "sim_ys.mna_netlist.v1":
            repo = find_repo_root()
            exe_ext = ".exe" if os.name == "nt" else ""
            for cand in (
                repo / "build_cmake" / "bin" / f"mna_netlist_runner{exe_ext}",
                repo / "bin" / f"mna_netlist_runner{exe_ext}",
                repo / "build" / f"mna_netlist_runner{exe_ext}",
            ):
                if cand.is_file():
                    proc = subprocess.run([str(cand), "--netlist", str(first), *rest], env=_sub_env(repo))
                    return proc.returncode
            print("sim-ys: mna_netlist_runner not built; run 'cmake --build build_cmake --target mna_netlist_runner'",
                  file=sys.stderr)
            return 2
    return _run_tool("tools/run_matrix.py", args)


def _cmd_scope(args: list[str]) -> int:
    if "--companion" in args:
        cleaned = [a for a in args if a != "--companion"]
        return _run_tool("tools/open_companion.py", cleaned)
    if not args:
        repo = find_repo_root()
        proc = subprocess.run([sys.executable, "-m", "scope.adapters.scope_launcher"], env=_sub_env(repo))
        return proc.returncode
    return _run_tool("tools/open_scope.py", args)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE.strip())
        return 0
    cmd, rest = args[0], args[1:]
    dispatch = {
        "info": _cmd_info,
        "validate": _cmd_validate,
        "run": _cmd_run,
        "scope": _cmd_scope,
    }
    if cmd in dispatch:
        return dispatch[cmd](rest)
    tool_map = {
        "preflight": "tools/agent_preflight.py",
        "demo": "tools/ti_reference_demo.py",
        "migrate": "tools/migrate_config.py",
        "analyze": "tools/analyze_wfs.py",
        "diagnose": "tools/diagnose_run.py",
        "vv": "tools/vv_benchmark.py",
        "workbench": "tools/open_workbench.py",
        "release-check": "tools/verify_public_release.py",
    }
    if cmd in tool_map:
        return _run_tool(tool_map[cmd], rest)
    if cmd == "mcp":
        repo = find_repo_root()
        proc = subprocess.run([sys.executable, "-m", "mcp.sim_ys_mcp.server", *rest], env=_sub_env(repo))
        return proc.returncode
    print(f"sim-ys: unknown command {cmd!r}\n\n{USAGE.strip()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
