"""Unified command-line interface (`sim-ys`) for SIM_YS / PWR_SIM_YS."""

from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

from ._core import abi_version, find_core_library, find_repo_root, version_string


USAGE = """Usage: sim-ys <command> [args...]

Quickstart (first 60 seconds):
  sim-ys preflight                       Verify Python, core ABI, and optional toolchain
  sim-ys demo list                       Browse 15 built-in power electronics demos
  sim-ys init-topology buck my_buck -i   Interactive guided parametric topology wizard
  sim-ys mcp doctor                      Connect Claude/Cursor/Codex/Antigravity (zero API key)

1. Run & Inspect (which UI to pick: `scope` = waveforms/Bode, `scope --companion` = live AI watcher, `workbench` = browser demo/schematic hub):
  info                       Show Python, C toolchain, and sim_ys_core ABI status
  preflight [args...]        Environment, spec, config, netlist (--netlist), and MCU SIL check
  demo <list|run|verify>     List, run, or verify built-in TI reference power demos (add --open)
  run <target> [args...]     Run sim_spec.json, project dir, or MNA netlist.json (add --open)
  corner <netlist|dir>       Parallel Vin/Load/L/C corner sweep matrix + HTML traffic-light report
  scope [wfs|--companion]    Desktop Waveform & Bode Scope (add --companion for live AI review)
  workbench [args...]        Browser Modeling, Schematic & TI Demo Workbench (add --open)

2. Build & Import Your Model:
  init-topology <kind> <dir> [--describe <kind>] [--set k=v] [--interactive]  Scaffold & compile params
  import-header <h...>       Read-only C header constant extraction (file:line) & drift audit
  wrap-controller            Wrap unmodified C control code into sil_abi plugin + provenance
  validate <path>            Validate sim_spec / user config / MNA netlist (schema + topology)
  migrate <src> --out <dst>  Convert legacy/MNA/demo config into sim_spec.v1

3. AI Assistant (Zero API Key · 100% Local):
  mcp [doctor|config|install]  Local stdio MCP server & client auto-config
  eval <list|prepare|grade|report>  Local zero-API Agent evaluation benchmark harness

4. Analysis, Sign-Off & Maintainer:
  analyze <wfs> [args...]    Headless waveform & gate-pair deadtime/ripple check
  diagnose [args...]         Produce diagnosis.v1 (with solver failure explanation)
  report <run_dir> [args...] Offline Glass-Box HTML sign-off report (Layers 1-3 + provenance)
  vv [args...]               Reproducible V&V accuracy & convergence benchmarks
  ams <inspect|modules|assert|fixedpoint|signoff>  Mixed-signal RTL & DFMEA verification suite
  release-check [args...]    Isolated Open-Core public release build & gate check
"""

_COMMAND_HINTS = {
    "doctor": "sim-ys mcp doctor",
    "install": "sim-ys mcp install --client cursor",
    "config": "sim-ys mcp config --client all",
    "init": "sim-ys init-topology --list",
    "topology": "sim-ys init-topology --list",
    "wrap": "sim-ys wrap-controller --help",
    "import": "sim-ys import-header --help",
    "list": "sim-ys demo list  or  sim-ys init-topology --list",
    "test": "sim-ys vv",
    "check": "sim-ys preflight",
}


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
        print("Usage: sim-ys validate <sim_spec.json | 01_sim_config.json | netlist.json> [extra args...]")
        return 0
    target = Path(args[0])
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict) and data.get("schema") == "sim_ys.sim_spec.v1":
            return _run_tool("tools/validate_sim_spec.py", args)
        if isinstance(data, dict) and data.get("schema") == "sim_ys.mna_netlist.v1":
            return _run_tool("tools/validate_mna_netlist.py", args)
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
        print("                 [--svg-out PATH] [--no-svg] [--open]")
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
            runner_args: list[str] = []
            svg_out: Path | None = None
            render_svg = True
            open_scope = False
            i = 0
            while i < len(rest):
                if rest[i] == "--no-svg":
                    render_svg = False
                    i += 1
                elif rest[i] in ("--open", "--open-scope"):
                    open_scope = True
                    i += 1
                elif rest[i] == "--svg-out" and i + 1 < len(rest):
                    svg_out = Path(rest[i + 1])
                    i += 2
                elif rest[i] == "--svg-out":
                    print("sim-ys: --svg-out requires a path", file=sys.stderr)
                    return 2
                else:
                    runner_args.append(rest[i])
                    i += 1
            validation = _run_tool("tools/validate_mna_netlist.py", [str(first)])
            if validation != 0:
                return validation
            if render_svg:
                svg_name = first.stem if first.stem != "netlist" else first.parent.name
                target = svg_out or (repo / "build" / "topology_review" / f"{svg_name}.svg")
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    rendered = subprocess.run(
                        [sys.executable, str(repo / "tools" / "render_mna_svg.py"),
                         "--netlist", str(first), "--out", str(target)],
                        cwd=repo, env=_sub_env(repo), capture_output=True, text=True,
                    )
                    if rendered.returncode == 0:
                        print(f"Topology review: {target}")
                    else:
                        print(f"sim-ys: warning: SVG render failed: {rendered.stderr.strip()}", file=sys.stderr)
                except OSError as exc:
                    print(f"sim-ys: warning: SVG render failed: {exc}", file=sys.stderr)
            exe_ext = ".exe" if os.name == "nt" else ""
            for cand in (
                repo / "build_cmake" / "bin" / f"mna_netlist_runner{exe_ext}",
                repo / "bin" / f"mna_netlist_runner{exe_ext}",
                repo / "build" / f"mna_netlist_runner{exe_ext}",
            ):
                if cand.is_file():
                    wfs_out = None
                    for idx, tok in enumerate(runner_args):
                        if tok == "--wfs-out" and idx + 1 < len(runner_args):
                            wfs_out = runner_args[idx + 1]
                    if open_scope and wfs_out is None:
                        stem = first.stem if first.stem != "netlist" else first.parent.name
                        auto_wfs = repo / "build" / "runs" / f"{stem}.wfs"
                        auto_wfs.parent.mkdir(parents=True, exist_ok=True)
                        wfs_out = str(auto_wfs)
                        runner_args.extend(["--wfs-out", wfs_out])
                    proc = subprocess.run([str(cand), "--netlist", str(first), *runner_args], env=_sub_env(repo))
                    if proc.returncode == 0:
                        if open_scope and wfs_out and Path(wfs_out).is_file():
                            _run_tool("tools/open_scope.py", [wfs_out], root=repo)
                        elif sys.stderr.isatty():
                            if wfs_out:
                                print(f"Next: sim-ys scope {wfs_out}  |  sim-ys analyze {wfs_out}", file=sys.stderr)
                            else:
                                print("Tip: add --wfs-out out.wfs (or --open) to save and inspect waveforms", file=sys.stderr)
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


def _cmd_ams(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help"):
        print("Usage: sim-ys ams <inspect|modules|assert|fixedpoint|signoff> [args...]")
        return 0
    sub, sub_args = args[0], args[1:]
    sub_map = {
        "inspect": "tools/ams_inspect.py",
        "modules": "tools/ams_module_config.py",
        "assert": "tools/ams_dfmea_assert.py",
        "fixedpoint": "tools/ams_fixedpoint.py",
        "signoff": "tools/ams_signoff.py",
    }
    if sub in sub_map:
        return _run_tool(sub_map[sub], sub_args)
    print(f"sim-ys ams: unknown subcommand {sub!r} (expected inspect, modules, assert, fixedpoint, or signoff)",
          file=sys.stderr)
    return 2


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
        "ams": _cmd_ams,
    }
    if cmd in dispatch:
        return dispatch[cmd](rest)
    tool_map = {
        "preflight": "tools/agent_preflight.py",
        "demo": "tools/ti_reference_demo.py",
        "migrate": "tools/migrate_config.py",
        "init-topology": "tools/init_topology.py",
        "import-header": "tools/header_param_import.py",
        "wrap-controller": "tools/wrap_controller.py",
        "eval": "evals/harness/cli.py",
        "analyze": "tools/analyze_wfs.py",
        "diagnose": "tools/diagnose_run.py",
        "report": "tools/glassbox_report.py",
        "corner": "tools/corner_sweep.py",
        "vv": "tools/vv_benchmark.py",
        "workbench": "tools/open_workbench.py",
        "release-check": "tools/verify_public_release.py",
    }
    if cmd in tool_map:
        return _run_tool(tool_map[cmd], rest)
    if cmd == "mcp":
        from .mcp_cli import dispatch_mcp
        return dispatch_mcp(rest)
    all_cmds = sorted({*dispatch, *tool_map, "mcp"})
    suggestion = _COMMAND_HINTS.get(cmd.lower())
    if suggestion is None:
        matches = difflib.get_close_matches(cmd.lower(), all_cmds, n=1, cutoff=0.55)
        if matches:
            suggestion = f"sim-ys {matches[0]}"
    print(f"sim-ys: unknown command {cmd!r}", file=sys.stderr)
    if suggestion:
        print(f"Did you mean: {suggestion}", file=sys.stderr)
    print("Run 'sim-ys --help' to see all commands.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
