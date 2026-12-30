"""Unified command-line interface (`sim-ys`) for SIM_YS / PWR_SIM_YS."""

from __future__ import annotations

import difflib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from ._core import (
    abi_version,
    find_core_library,
    find_mna_runner,
    find_repo_root,
    probe_core_features,
    version_string,
)


USAGE = """Usage: sim-ys <command> [args...]

AI-Native 8-Verb Core Spine (recommended for Agents & fast CLI workflows):
  sim-ys preflight                       Verify Python, core ABI, and optional toolchain
  sim-ys run <target> --agent [args...]  SI-guarded run -> run_id + <=3.5KB brief.v1 JSON
  sim-ys brief <run:id|wfs|run_dir>      L0 budgeted summary & ranked ROIs (<=3.5KB)
  sim-ys inspect <run:id|wfs> --roi ID   L1 stats, sketches, trends, capped events (<=4KB)
  sim-ys slice <run:id|wfs> --roi ID     L2 peak-preserving downsampled samples (<=6KB)
  sim-ys diff <base> <cand>              Delta-only comparison (supports run:prev run:latest)
  sim-ys runs <list|show|latest|prune>   Manage registered run handles
  sim-ys scope <run:id|wfs>              Open desktop Waveform & Bode Scope

Quickstart (first 60 seconds):
  sim-ys capabilities --agent            Ultra-compact 8-verb Agent workflow schema (~1 KB)
  sim-ys capabilities --json             Full CLI/ABI/dependency discovery
  sim-ys demo list                       Browse 15 built-in power electronics demos
  sim-ys init-topology buck my_buck -i   Interactive guided parametric topology wizard
  sim-ys mcp doctor                      Connect Claude/Cursor/Codex/Antigravity (zero API key)

1. Run & Inspect (which UI to pick: `scope` = waveforms/Bode, `scope --companion` = live AI watcher, `workbench` = browser demo/schematic hub):
  info [--json]              Show Python, C toolchain, runner, and sim_ys_core ABI features
  capabilities [--json]      List all CLI commands, schemas, ABI features, and optional deps
  preflight [args...]        Environment, spec, config, netlist (--netlist), and MCU SIL check
  demo <list|run|verify>     List, run, or verify built-in TI reference power demos (add --open)
  run <target> [args...]     Run sim_spec.json, project dir, or MNA netlist.json (--json/--pwl-accel/--no-validate/--quiet/--open)
  pop <netlist.json>         Direct ABI v2 periodic operating point (POP) shooting solver
  pac <netlist.json>         Direct ABI v2 monodromy periodic small-signal AC (PAC) sweep
  corner <netlist|dir>       Parallel Vin/Load/L/C corner sweep matrix + HTML traffic-light report
  scope [wfs|--companion]    Desktop Waveform & Bode Scope (add --companion for live AI review)
  studio [--project <dir>]   Local 100% offline 6-stage Full-Chain Digital Twin Studio (--open)
  workbench [args...]        Browser Modeling, Schematic & TI Demo Workbench (add --open)

2. Build & Import Your Model:
  init-topology <kind> <dir> [--describe <kind>] [--set k=v] [--interactive]  Scaffold & compile params
  import-header <h...>       Read-only C header constant extraction (file:line) & drift audit
  import-plecs [args...]     Import PLECS model into SIM_YS netlist/config
  wrap-controller            Wrap unmodified C control code into sil_abi plugin + provenance
  validate <path>            Validate sim_spec / user config / MNA netlist (schema + topology)
  migrate <src> --out <dst>  Convert legacy/MNA/demo config into sim_spec.v1

3. AI Assistant (Zero API Key · 100% Local):
  mcp [doctor|config|install]  Local stdio MCP server & client auto-config
  eval <list|prepare|grade|report>  Local zero-API Agent evaluation benchmark harness
  debug [args...]            AI-assisted fault hypothesis & evidence workflow

4. Analysis, Verification & Maintainer:
  brief <wfs|run>            AI-Native L0 budgeted summary & ranked ROIs (<= 3.5 KB)
  inspect <wfs> [args...]    AI-Native L1 ROI/window stats, sketches, trends, capped events
  slice <wfs> [args...]      AI-Native L2 peak-preserving downsampled waveform slice (<= 256 pts)
  diff <base> <cand>         AI-Native delta-only comparison between two WFS/runs
  analyze <wfs> [args...]    Headless waveform & gate-pair deadtime/ripple check
  compare-runs <a> <b>       Compare two .wfs or mna_run.v1 JSON runs (FIRST_DIVERGENCE report)
  bench-compare [args...]    Compare simulation waveforms/Bode against bench measurements
  fra [args...]              Run frequency-response sweep (tools/fra_sweep.py)
  autotune [args...]         Automated loop compensator tuning workflow
  stress-hunt [args...]      AFE non-ideal grid stress-hunt scanner
  diagnose [args...]         Produce diagnosis.v1 (with solver failure explanation)
  report <run_dir> [args...] Offline Glass-Box HTML sign-off report (Layers 1-3 + provenance)
  vv [args...]               Reproducible V&V accuracy & convergence benchmarks
  ams <inspect|modules|assert|fixedpoint|signoff>  Mixed-signal RTL & DFMEA verification suite
  release-check [args...]    Isolated Open-Core public release build & gate check

5. 10X Virtual Lab & Agent Loop:
  daemon [ping|run]          Resident simulation daemon pool (zero startup overhead)
  time-travel <capture|list|fork>  Full-system SYTT1 snapshots and branching
  counterfactual <netlist>   Counterfactual Scope causal ablation (Pass 1/2/3)
  adversarial <netlist>      Adversarial worst-case search & delta-debug shrink
  inverse-design <netlist>   NSGA-II multi-objective inverse design optimizer
  schematic-audit [args...]  KiCad/BOM/header front-end discrepancy audit
  auto-calibrate <netlist>   FIM/SVD identifiability-guarded model calibration
  multiscale <netlist>       POP probe and guarded adaptive cycle skipping
  knowledge <search|add|get|replay|reindex>  Personal engineering knowledge store
  exp <create|fork|evaluate|compare|archive>  Agent Loop 12-API experiment engine
  research <buck-tuning|run>  Autonomous overnight research & morning reports
  research-center <enqueue|list|status|run-next|run-all|pause|resume|report>  Overnight task queue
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


def _optional_deps_status() -> dict[str, bool]:
    return {
        pkg: importlib.util.find_spec(mod) is not None
        for pkg, mod in (
            ("numpy", "numpy"),
            ("scipy", "scipy"),
            ("PySide6", "PySide6"),
            ("pyqtgraph", "pyqtgraph"),
            ("jsonschema", "jsonschema"),
            ("pycparser", "pycparser"),
            ("pytest", "pytest"),
            ("plotly", "plotly"),
        )
    }


def _find_compiler() -> str | None:
    for cand in ("cc", "clang", "gcc", "cl"):
        found = shutil.which(cand)
        if found:
            return found
    return None


def _cmd_info(args: list[str]) -> int:
    as_json = "--json" in args
    repo = find_repo_root()
    lib = find_core_library(repo)
    runner = find_mna_runner(repo)
    info: dict[str, object] = {
        "schema": "sim_ys.info.v1",
        "repo_root": str(repo),
        "python": sys.executable,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "c_compiler": _find_compiler(),
        "core_library": str(lib) if lib else None,
        "mna_runner": str(runner) if runner else None,
        "core_abi_version": None,
        "core_version": None,
        "core_features": {},
        "optional_deps": _optional_deps_status(),
    }
    if lib is not None:
        try:
            info["core_abi_version"] = abi_version(lib)
            info["core_version"] = version_string(lib)
            info["core_features"] = probe_core_features(lib)
        except Exception as exc:  # pragma: no cover
            info["core_error"] = str(exc)
    if as_json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
    else:
        print(f"SIM_YS root : {info['repo_root']}")
        print(f"Python      : {info['python_version']} ({info['python']})")
        print(f"C compiler  : {info['c_compiler'] or 'NOT FOUND'}")
        print(f"Core library: {info['core_library'] or 'NOT FOUND (run cmake --build build_cmake)'}")
        print(f"MNA runner  : {info['mna_runner'] or 'NOT FOUND (run cmake --build build_cmake --target mna_netlist_runner)'}")
        if info["core_abi_version"] is not None:
            print(f"Core ABI    : v{info['core_abi_version']} ({info['core_version']})")
            feats = ", ".join(k for k, v in info["core_features"].items() if v)
            print(f"Features    : {feats}")
    return 0 if info["core_abi_version"] is not None else 1


def _cmd_capabilities(args: list[str]) -> int:
    agent_mode = "--agent" in args
    as_json = "--json" in args or agent_mode
    repo = find_repo_root()
    lib = find_core_library(repo)
    runner = find_mna_runner(repo)
    features: dict[str, bool] = {}
    abi_ver = None
    core_ver = None
    if lib is not None:
        try:
            abi_ver = abi_version(lib)
            core_ver = version_string(lib)
            features = probe_core_features(lib)
        except Exception:
            pass
    if agent_mode:
        core_caps = {
            "schema": "sim_ys.capabilities_agent.v1",
            "core_abi_version": abi_ver,
            "core_version": core_ver,
            "mna_runner_available": runner is not None,
            "mcp_core_profile_env": "SIM_YS_MCP_PROFILE=core",
            "spine": [
                {"cmd": "preflight", "use": "Check environment/ABI before first run"},
                {"cmd": "run <target> --agent", "use": "SI-guarded run; returns run_id + <=3.5KB brief.v1"},
                {"cmd": "brief <run:id|wfs>", "use": "L0 summary, verdict, crime_scene, ranked ROIs"},
                {"cmd": "inspect <run:id|wfs> --roi <id>", "use": "L1 stats, trends, sparkline, <=16 events"},
                {"cmd": "slice <run:id|wfs> --roi <id> --points 64", "use": "L2 peak-preserving samples"},
                {"cmd": "diff <run:prev|a> <run:latest|b>", "use": "Delta-only comparison"},
                {"cmd": "runs list|show|latest", "use": "Inspect registered run handles"},
                {"cmd": "scope <run:id|wfs>", "use": "Open desktop scope for human sign-off"},
            ],
            "exit_codes": {"0": "ok", "1": "spec_fail", "2": "config_or_si_error", "3": "topology_error", "4": "solver_failed", "5": "missing_bin"},
        }
        print(json.dumps(core_caps, ensure_ascii=False, separators=(",", ":")))
        return 0
    caps = {
        "schema": "sim_ys.capabilities.v1",
        "core_abi_version": abi_ver,
        "core_version": core_ver,
        "core_features": features,
        "mna_runner_available": runner is not None,
        "c_compiler": _find_compiler(),
        "optional_deps": _optional_deps_status(),
        "exit_codes": {
            "0": "ok / pass",
            "1": "spec_failed / assertion_failed / diverged",
            "2": "config_error / invalid_arguments",
            "3": "topology_error / compile_error",
            "4": "solver_failed / step_failed / pop_not_converged",
            "5": "missing_dependency_or_binary",
        },
        "schemas": [
            "sim_ys.info.v1",
            "sim_ys.capabilities.v1",
            "sim_ys.mna_run.v1",
            "sim_ys.mna_validate.v1",
            "sim_ys.mna_batch.v1",
            "sim_ys.pop.v1",
            "sim_ys.pac.v1",
            "sim_ys.compare_runs.v1",
        ],
        "commands": {
            "info": {"flags": ["--json"]},
            "capabilities": {"flags": ["--json"]},
            "run": {"flags": ["--json", "--quiet", "--no-validate", "--no-svg", "--pwl-accel", "--save-checkpoint", "--load-checkpoint", "--gmin", "--event-tol", "--initial-step", "--newton-tol", "--max-newton-iters", "--max-mode-iters", "--open"]},
            "pop": {"flags": ["--period", "--t0", "--max-iters", "--rel-tol", "--abs-tol", "--fd-eps", "--warmup", "--pwl-accel", "--json"]},
            "pac": {"flags": ["--period", "--t0", "--perturb-elem", "--probe-kind", "--obs-pos", "--obs-neg", "--obs-elem", "--f-start", "--f-stop", "--points", "--pop-first", "--out-csv", "--json"]},
            "compare-runs": {"flags": ["--tol-v", "--tol-i", "--tol-default", "--signals", "--include-diag", "--json"]},
            "validate": {"flags": ["--json", "--runner"]},
            "fra": {"script": "tools/fra_sweep.py"},
            "bench-compare": {"script": "tools/compare_bench.py"},
            "stress-hunt": {"script": "tools/sim_stress_hunt.py"},
            "import-plecs": {"script": "tools/plecs_import.py"},
            "autotune": {"script": "tools/autotune_loop.py"},
            "debug": {"script": "tools/ai_debug.py"},
            "preflight": {"script": "tools/agent_preflight.py"},
            "demo": {"script": "tools/ti_reference_demo.py"},
            "corner": {"script": "tools/corner_sweep.py"},
            "analyze": {"script": "tools/analyze_wfs.py"},
            "diagnose": {"script": "tools/diagnose_run.py"},
            "report": {"script": "tools/glassbox_report.py"},
            "vv": {"script": "tools/vv_benchmark.py"},
            "ams": {"subcommands": ["inspect", "modules", "assert", "fixedpoint", "signoff"]},
            "mcp": {"subcommands": ["doctor", "config", "install"]},
            "eval": {"script": "evals/harness/cli.py"},
            "init-topology": {"script": "tools/init_topology.py"},
            "import-header": {"script": "tools/header_param_import.py"},
            "wrap-controller": {"script": "tools/wrap_controller.py"},
            "migrate": {"script": "tools/migrate_config.py"},
            "scope": {"flags": ["--companion"]},
            "workbench": {"script": "tools/open_workbench.py"},
            "release-check": {"script": "tools/verify_public_release.py"},
            "daemon": {"script": "tools/sim_daemon.py"},
            "time-travel": {"script": "tools/time_travel.py"},
            "counterfactual": {"script": "tools/counterfactual_lab.py"},
            "adversarial": {"script": "tools/adversarial_hunt.py"},
            "inverse-design": {"script": "tools/inverse_design.py"},
            "schematic-audit": {"script": "tools/schematic_audit.py"},
            "auto-calibrate": {"script": "tools/auto_calibrate.py"},
            "multiscale": {"script": "tools/multiscale_runner.py"},
            "knowledge": {"script": "tools/knowledge_base.py"},
            "exp": {"script": "tools/experiment_lab.py"},
            "research": {"script": "tools/autonomous_research.py"},
            "research-center": {"script": "tools/research_center.py"},
        },
    }
    if as_json:
        print(json.dumps(caps, indent=2, ensure_ascii=False))
    else:
        print(f"Core ABI: v{abi_ver} ({core_ver}) | MNA runner: {'OK' if runner else 'MISSING'}")
        print(f"Commands ({len(caps['commands'])}): {', '.join(sorted(caps['commands']))}")
        print(f"Schemas : {', '.join(caps['schemas'])}")
    return 0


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


def _emit_agent_run(args: list[str]) -> int:
    """AI-Native contract runner: SI sanity gate -> quiet run -> registry -> brief.v1."""
    from datetime import datetime, timezone

    repo = find_repo_root()
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from tools.agent_context import build_brief, compact_json
    from tools.agent_guardrails import check_si_sanity, extract_first_compiler_error, poka_yoke_error
    from tools.run_registry import register_run

    allow_extreme_si = "--allow-extreme-si" in args
    cleaned = [a for a in args if a not in ("--agent", "--allow-extreme-si")]
    if not cleaned:
        print(compact_json(poka_yoke_error("MISSING_TARGET", "sim-ys run --agent requires a target path", fix_cmd="sim-ys run <netlist.json|sim_spec.json|dir> --agent")))
        return 2

    target = Path(cleaned[0]).expanduser().resolve()
    rest = cleaned[1:]
    if not target.exists():
        print(compact_json(poka_yoke_error("TARGET_NOT_FOUND", f"Target does not exist: {target}", received=str(target))))
        return 2

    # Resolve target JSONs for SI sanity preflight
    si_docs: list[tuple[str, dict]] = []
    schema = None
    if target.is_file() and target.suffix == ".json":
        try:
            doc = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                schema = doc.get("schema")
                si_docs.append((target.name, doc))
        except (OSError, ValueError) as exc:
            print(compact_json(poka_yoke_error("INVALID_JSON", str(exc), offending_field=str(target))))
            return 2
    elif target.is_dir():
        for name in ("sim_spec.json", "01_sim_config.json", "netlist.json"):
            cand = target / name
            if cand.is_file():
                try:
                    d = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        if name == "sim_spec.json" and schema is None:
                            schema = d.get("schema")
                        si_docs.append((name, d))
                except (OSError, ValueError):
                    pass

    if not allow_extreme_si:
        violations = []
        for sname, sdoc in si_docs:
            violations.extend(check_si_sanity(sdoc, source_name=sname))
        if violations:
            first = violations[0]
            print(compact_json(poka_yoke_error(
                "PREFLIGHT_SI_SANITY_FAILED",
                first["cause"],
                offending_field=first["field"],
                received=first["value"],
                expected=first["expected"],
                fix_cmd=first["fix_hint"],
                details={"violation_count": len(violations), "violations": violations[:4]},
            )))
            return 2

    # Create isolated run directory for log & artifacts
    label = target.stem if target.is_file() else target.name
    if label == "netlist":
        label = target.parent.name
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_dir = repo / "build" / "runs" / f"{label}_{ts}"
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "build_run.log"

    wfs_path: Path | None = None
    diag_path: Path | None = None
    crime_path: Path | None = None
    rc = 1

    if schema == "sim_ys.mna_netlist.v1":
        cand = find_mna_runner(repo)
        if cand is None:
            print(compact_json(poka_yoke_error(
                "MISSING_BINARY",
                "mna_netlist_runner not built",
                fix_cmd="cmake --build build_cmake --target mna_netlist_runner",
            )))
            return 5
        user_wfs = None
        for idx, tok in enumerate(rest):
            if tok == "--wfs-out" and idx + 1 < len(rest):
                user_wfs = Path(rest[idx + 1]).expanduser().resolve()
        wfs_path = user_wfs or (run_dir / "run.wfs")
        run_args = [str(cand), "--netlist", str(target), "--json"]
        if user_wfs is None:
            run_args.extend(["--wfs-out", str(wfs_path)])
        run_args.extend(rest)
        proc = subprocess.run(run_args, cwd=Path.cwd(), env=_sub_env(repo), capture_output=True, text=True)
        log_path.write_text((proc.stdout or "") + "\n" + (proc.stderr or ""), encoding="utf-8")
        rc = proc.returncode
        if wfs_path is not None and Path(f"{wfs_path}.crime_scene.json").is_file():
            crime_path = Path(f"{wfs_path}.crime_scene.json")
        if wfs_path is not None and not wfs_path.is_file():
            wfs_path = None
    else:
        spec_path = target if (target.is_file() and target.suffix == ".json") else (target / "sim_spec.json")
        if spec_path.is_file():
            out_dir = run_dir / "matrix"
            run_args = [sys.executable, str(repo / "tools/run_matrix.py"), "--spec", str(spec_path), "--out-dir", str(out_dir), "--json", *rest]
            proc = subprocess.run(run_args, cwd=Path.cwd(), env=_sub_env(repo), capture_output=True, text=True)
            log_path.write_text((proc.stdout or "") + "\n" + (proc.stderr or ""), encoding="utf-8")
            rc = proc.returncode
            diag_hits = sorted(out_dir.glob("*/diagnosis.json")) or sorted(out_dir.glob("diagnosis.json"))
            if diag_hits:
                diag_path = diag_hits[0]
                try:
                    d_doc = json.loads(diag_path.read_text(encoding="utf-8"))
                    wp = (d_doc.get("artifacts") or {}).get("wfs_path")
                    if wp and Path(wp).is_file():
                        wfs_path = Path(wp)
                except (OSError, ValueError):
                    pass
            if wfs_path is None:
                wfs_hits = sorted(out_dir.glob("*.wfs")) or sorted(out_dir.glob("*/*.wfs"))
                if wfs_hits:
                    wfs_path = wfs_hits[0]
        else:
            print(compact_json(poka_yoke_error(
                "UNSUPPORTED_AGENT_TARGET",
                f"Expected mna_netlist.v1, sim_spec.v1, or project directory with sim_spec.json; got {target}",
            )))
            return 2

    if wfs_path is None and diag_path is None and crime_path is None:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        err_info = extract_first_compiler_error(log_text)
        err_info["log_path"] = str(log_path)
        print(compact_json(poka_yoke_error(
            "RUN_FAILED",
            err_info.get("message", "Simulation failed without producing artifacts"),
            details=err_info,
        )))
        return rc or 1

    brief_source: Path = crime_path if (crime_path and not wfs_path and not diag_path) else (diag_path or wfs_path)  # type: ignore[assignment]
    brief = build_brief(brief_source, max_bytes=3500)
    rec = register_run(
        label=label,
        target=target,
        wfs_path=wfs_path,
        diagnosis_path=diag_path,
        crime_scene_path=crime_path,
        run_dir=run_dir,
        log_path=log_path,
        verdict=brief.get("verdict"),
        solver_trust=(brief.get("solver_trust") or {}).get("status"),
        duration_s=(brief.get("capture_meta") or {}).get("duration_s"),
    )
    rid = rec["run_id"]
    brief["run_id"] = rid
    brief["log_path"] = str(log_path)
    next_q = []
    if wfs_path is not None:
        top_fault = next((r for r in brief.get("rois", []) if r.get("kind") in ("fault", "transient")), None)
        if top_fault:
            next_q.append(f"sim-ys inspect {rid} --roi {top_fault['id']}")
            next_q.append(f"sim-ys slice {rid} --roi {top_fault['id']} --points 64")
            next_q.append(f"sim-ys scope {rid} --roi {top_fault['id']}")
        next_q.append(f"sim-ys inspect {rid} --roi steady_cycles")
        if not top_fault:
            next_q.append(f"sim-ys scope {rid}")
    brief["next_queries"] = next_q
    # Re-measure final byte budget including injected run_id / next_queries
    raw = compact_json(brief).encode("utf-8")
    if isinstance(brief.get("_budget"), dict):
        brief["_budget"]["bytes"] = len(raw)
        brief["_budget"]["est_tokens"] = int(round(len(raw) / 4.0))
    print(compact_json(brief))
    return rc


def _cmd_run(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help"):
        print("Usage:")
        print("  sim-ys run <target> --agent [--allow-extreme-si] [args...]  (AI-Native compact mode)")
        print("  sim-ys run --spec <sim_spec.json> [run_matrix args...]")
        print("  sim-ys run <sim_spec.json> [run_matrix args...]")
        print("  sim-ys run <project_dir> [--mode closed-loop|open-loop] [--fra] [--open-scope]")
        print("  sim-ys run <netlist.json> [--t-stop S] [--wfs-out PATH] [--ctrl-plugin LIB]")
        print("                 [--svg-out PATH] [--no-svg] [--open]")
        return 0
    if "--agent" in args or os.environ.get("SIM_YS_AGENT") == "1":
        return _emit_agent_run(args)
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
            run_validate = True
            quiet = False
            json_mode = False
            open_scope = False
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == "--no-svg":
                    render_svg = False
                    i += 1
                elif tok == "--no-validate":
                    run_validate = False
                    i += 1
                elif tok == "--quiet":
                    quiet = True
                    render_svg = False
                    i += 1
                elif tok == "--json":
                    json_mode = True
                    render_svg = False
                    runner_args.append(tok)
                    i += 1
                elif tok in ("--open", "--open-scope"):
                    open_scope = True
                    i += 1
                elif tok == "--svg-out" and i + 1 < len(rest):
                    svg_out = Path(rest[i + 1])
                    i += 2
                elif tok == "--svg-out":
                    print("sim-ys: --svg-out requires a path", file=sys.stderr)
                    return 2
                else:
                    runner_args.append(tok)
                    i += 1
            if run_validate:
                val_script = repo / "tools/validate_mna_netlist.py"
                if json_mode or quiet:
                    val_proc = subprocess.run(
                        [sys.executable, str(val_script), str(first), *(["--json"] if json_mode else [])],
                        cwd=Path.cwd(), env=_sub_env(repo), capture_output=True, text=True,
                    )
                    if val_proc.returncode != 0:
                        if json_mode and val_proc.stdout.strip():
                            print(val_proc.stdout.strip())
                        elif val_proc.stderr.strip():
                            print(val_proc.stderr.strip(), file=sys.stderr)
                        return val_proc.returncode
                else:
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
            cand = find_mna_runner(repo)
            if cand is not None:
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
                if proc.returncode == 0 and not json_mode and not quiet:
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
            return 5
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
        "capabilities": _cmd_capabilities,
        "validate": _cmd_validate,
        "run": _cmd_run,
        "scope": _cmd_scope,
        "ams": _cmd_ams,
    }
    if cmd in dispatch:
        return dispatch[cmd](rest)
    if cmd in ("pop", "pac", "compare-runs"):
        return _run_tool("tools/cli_abiv2.py", [cmd, *rest])
    tool_map = {
        "preflight": "tools/agent_preflight.py",
        "demo": "tools/ti_reference_demo.py",
        "migrate": "tools/migrate_config.py",
        "init-topology": "tools/init_topology.py",
        "import-header": "tools/header_param_import.py",
        "import-plecs": "tools/plecs_import.py",
        "wrap-controller": "tools/wrap_controller.py",
        "fra": "tools/fra_sweep.py",
        "bench-compare": "tools/compare_bench.py",
        "stress-hunt": "tools/sim_stress_hunt.py",
        "autotune": "tools/autotune_loop.py",
        "debug": "tools/ai_debug.py",
        "eval": "evals/harness/cli.py",
        "analyze": "tools/analyze_wfs.py",
        "brief": "tools/agent_context.py",
        "inspect": "tools/agent_context.py",
        "slice": "tools/agent_context.py",
        "diff": "tools/agent_context.py",
        "runs": "tools/run_registry.py",
        "diagnose": "tools/diagnose_run.py",
        "report": "tools/glassbox_report.py",
        "corner": "tools/corner_sweep.py",
        "vv": "tools/vv_benchmark.py",
        "workbench": "tools/open_workbench.py",
        "studio": "tools/local_studio_server.py",
        "release-check": "tools/verify_public_release.py",
        "daemon": "tools/sim_daemon.py",
        "time-travel": "tools/time_travel.py",
        "counterfactual": "tools/counterfactual_lab.py",
        "adversarial": "tools/adversarial_hunt.py",
        "inverse-design": "tools/inverse_design.py",
        "schematic-audit": "tools/schematic_audit.py",
        "auto-calibrate": "tools/auto_calibrate.py",
        "multiscale": "tools/multiscale_runner.py",
        "knowledge": "tools/knowledge_base.py",
        "exp": "tools/experiment_lab.py",
        "research": "tools/autonomous_research.py",
        "research-center": "tools/research_center.py",
    }
    if cmd in ("brief", "inspect", "slice", "diff"):
        return _run_tool("tools/agent_context.py", [cmd, *rest])
    if cmd in tool_map:
        return _run_tool(tool_map[cmd], rest)
    if cmd == "mcp":
        from .mcp_cli import dispatch_mcp
        return dispatch_mcp(rest)
    all_cmds = sorted({*dispatch, *tool_map, "pop", "pac", "compare-runs", "mcp"})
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
