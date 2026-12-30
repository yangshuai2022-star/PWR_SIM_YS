#!/usr/bin/env python3
"""Step 4: One-click build, simulate, analyze, and optional Virtual FRA + Scope runner."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys


def _find_repo_root(start: Path) -> Path:
    for candidate in (start, *start.parents):
        if (candidate / "include" / "sim_ys").is_dir() and (candidate / "peripherals").is_dir():
            return candidate
    raise RuntimeError(
        f"Cannot locate PWR_SIM_YS/SIM_YS repository root above {start}. "
        "Keep project folders under user_config/projects/<name>/ inside the repository."
    )


PROJECT_DIR = Path(__file__).resolve().parent
REPO_ROOT = _find_repo_root(PROJECT_DIR)
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


try:
    from tools.c_toolchain import compile_open_shell_exe
except ModuleNotFoundError as exc:
    if exc.name != "tools.c_toolchain":
        raise
    compile_open_shell_exe = None


def _find_core_lib(repo_root: Path) -> Path | None:
    system = platform.system()
    filename = {
        "Windows": "sim_ys_core.lib",
        "Darwin": "libsim_ys_core.dylib",
    }.get(system, "libsim_ys_core.so")
    cmake_dir = repo_root / "build_cmake"
    candidates = [
        repo_root / "lib" / filename,
        cmake_dir / "lib" / filename,
        cmake_dir / "Release" / filename,
        cmake_dir / filename,
        repo_root / "build" / filename,
    ]
    return next((path for path in candidates if path.is_file()), None)


def compile_user_runner(project_dir: Path, out_dir: Path, force_static: bool = False, *,
                        use_cache: bool = True, force_rebuild: bool = False,
                        build_info: dict | None = None) -> Path:
    system = platform.system()
    out_exe = out_dir / ("user_sim.exe" if system == "Windows" else "user_sim")
    sources = [
        project_dir / "03_user_plant.c",
        REPO_ROOT / "core" / "config" / "sim_json.c",
        *sorted((REPO_ROOT / "peripherals").glob("*.c")),
        REPO_ROOT / "devices" / "power" / "mosfet_switch.c",
        REPO_ROOT / "devices" / "power" / "diode_pwl.c",
        REPO_ROOT / "control" / "filters" / "iir_biquad.c",
        REPO_ROOT / "control" / "compensators" / "discrete_tf.c",
    ]
    includes = [
        project_dir,
        REPO_ROOT / "include",
        REPO_ROOT / "core" / "config",
        REPO_ROOT / "peripherals",
        REPO_ROOT / "devices" / "power",
        REPO_ROOT / "control" / "filters",
        REPO_ROOT / "control" / "compensators",
    ]

    core_lib = None if force_static else _find_core_lib(REPO_ROOT)
    if core_lib is not None:
        if compile_open_shell_exe is not None:
            return compile_open_shell_exe(
                sources, out_exe, include_dirs=includes, libraries=[core_lib],
                rpath_dirs=[core_lib.parent], cache_namespace=project_dir,
                use_cache=use_cache, force_rebuild=force_rebuild, build_info=build_info,
            )

        # Older public-release manifests omit the compiler helper.
        out_dir.mkdir(parents=True, exist_ok=True)
        inputs = [*(f"-I{path}" for path in includes), *map(str, sources), str(core_lib)]
        if system == "Windows":
            cmd = ["cl", "/nologo", "/O2", "/W3", *inputs,
                   f"/Fo:{out_dir}{os.sep}", f"/Fe:{out_exe}"]
        else:
            origin = "@loader_path" if system == "Darwin" else "$ORIGIN"
            cmd = [os.environ.get("CC", "cc"), "-O3", "-std=c99", "-Wall", "-Wextra", "-Werror",
                   *inputs, f"-Wl,-rpath,{core_lib.parent}", f"-Wl,-rpath,{origin}/../lib",
                   "-lm", "-o", str(out_exe)]
        subprocess.run(cmd, cwd=REPO_ROOT, check=True, timeout=120)
        if build_info is not None:
            build_info.update(cache_state="disabled", reason="compiler-helper-missing",
                              output_path=str(out_exe.resolve()))
        return out_exe
    if system == "Windows":
        raise RuntimeError("Missing lib/sim_ys_core.lib. Build CMake Release first.")

    # Source fallback is available in the private full-source checkout.
    private_core = [
        REPO_ROOT / "core" / "linalg" / "dense_lu.c",
        REPO_ROOT / "core" / "linalg" / "sparse_lu.c",
        REPO_ROOT / "core" / "ode" / "trbdf2_solver.c",
        REPO_ROOT / "core" / "ode" / "pop_solver.c",
        REPO_ROOT / "core" / "ode" / "event_scheduler.c",
        REPO_ROOT / "core" / "pwl" / "pwl_engine.c",
        REPO_ROOT / "core" / "mna" / "mna_circuit.c",
        REPO_ROOT / "core" / "wfs_writer" / "wfs_writer.c",
        REPO_ROOT / "core" / "abi" / "sim_ys_core_abi.c",
    ]
    if not all(path.is_file() for path in private_core):
        suffix = ".dylib" if system == "Darwin" else ".so"
        raise RuntimeError(
            f"lib/libsim_ys_core{suffix} not found. Run CMake build or use a Release package."
        )
    if compile_open_shell_exe is None:
        raise RuntimeError("Static-source builds require tools/c_toolchain.py.")
    includes.extend(REPO_ROOT / "core" / module
                    for module in ("linalg", "ode", "pwl", "mna", "wfs_writer"))
    return compile_open_shell_exe(
        [*sources, *private_core], out_exe, include_dirs=includes,
        defines=["SIM_YS_STATIC"], link_flags=["-lz"], cache_namespace=project_dir,
        use_cache=use_cache, force_rebuild=force_rebuild, build_info=build_info,
    )


def _sub_env(core_lib: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    pp = [str(REPO_ROOT), str(REPO_ROOT / "scope")]
    if env.get("PYTHONPATH"):
        pp.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp)
    if platform.system() == "Windows" and core_lib is not None:
        dll_dirs = [str(core_lib.parent), str(core_lib.parent.parent / "bin")]
        env["PATH"] = os.pathsep.join([*dll_dirs, env.get("PATH", "")])
    return env


def run_project(project_dir: Path, *, mode: str | None = None, run_fra: bool = False,
                open_scope: bool = False, force_static: bool = False,
                validate_only: bool = False, profile=None, window=None,
                use_cache: bool = True, force_rebuild: bool = False) -> dict:
    from tools.validate_user_config import validate_project_config

    cfg_path = project_dir / "01_sim_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    errors, warnings = validate_project_config(project_dir, check_fra=bool(run_fra or cfg.get("fra", {}).get("enabled", False)))
    for w in warnings:
        print(f"[WARNING] {w}", file=sys.stderr)
    if errors:
        for e in errors:
            print(f"[ERROR] {e}", file=sys.stderr)
        raise SystemExit(2)
    if validate_only:
        print(f"Config validation PASSED: {cfg_path} ({len(warnings)} warning(s)).")
        return {"validated": True, "warnings": warnings}

    out_dir = project_dir / "out"
    out_dir.mkdir(parents=True, exist_ok=True)

    build_info: dict = {}
    exe = compile_user_runner(project_dir, out_dir, force_static=force_static,
                              use_cache=use_cache, force_rebuild=force_rebuild, build_info=build_info)
    if build_info:
        print(f"[build] cache={build_info.get('cache_state')} reason={build_info.get('reason')} "
              f"key={str(build_info.get('key', ''))[:12]} "
              f"sha256={str(build_info.get('binary', {}).get('sha256', ''))[:12]}", file=sys.stderr)
    core_lib = _find_core_lib(REPO_ROOT)
    env = _sub_env(core_lib)

    eff_mode = mode or cfg.get("mode", "closed-loop")
    from tools.waveform_detail import run_capture
    suffix = "_detail" if window else (f"_{profile}" if profile else "")
    wfs_path = out_dir / f"{cfg.get('project_name', 'user_sim')}_{eff_mode}{suffix}.wfs"
    run_capture(exe, cfg, eff_mode, wfs_path, env, profile=profile, window=window)
    sim_cfg = cfg["simulation"]
    t_s0, t_s1 = window or (sim_cfg["steady_window_start_s"], sim_cfg["steady_window_stop_s"])
    ana = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "analyze_wfs.py"),
            "--json",
            "--gate-pair", "pwm_h,pwm_l",
            "--t-start", str(t_s0),
            "--t-stop", str(t_s1),
            str(wfs_path),
        ],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=True,
    )
    report = json.loads(ana.stdout)
    (out_dir / f"analysis{suffix}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    fra_cfg = cfg.get("fra", {})
    fra_csv = None
    if not window and (run_fra or fra_cfg.get("enabled", False)):
        fra_csv = out_dir / "fra_sweep.csv"
        fra_cmd = [
            sys.executable,
            str(REPO_ROOT / "tools" / "fra_sweep.py"),
            "--runner", str(exe),
            "--mode", str(fra_cfg.get("mode", "complete_loop")),
            "--sim-mode", eff_mode,
            "--f-start", str(fra_cfg.get("f_start_hz", 100.0)),
            "--f-stop", str(fra_cfg.get("f_stop_hz", 45000.0)),
            "--points", str(fra_cfg.get("points", 240)),
            "--amp", str(fra_cfg.get("amp", 0.02)),
            "--settle-cycles", str(fra_cfg.get("settle_cycles", 6)),
            "--meas-cycles", str(fra_cfg.get("meas_cycles", 8)),
            "--warm-t-stop", str(fra_cfg.get("warm_t_stop_s", 0.0045)),
            "--config", str(cfg_path),
            "--out-csv", str(fra_csv),
        ]
        subprocess.run(fra_cmd, cwd=REPO_ROOT, env=env, check=True)

    if open_scope:
        from tools.waveform_detail import open_project_scope
        sys.path.insert(0, str(REPO_ROOT / "scope"))
        open_project_scope(exe, cfg, eff_mode, wfs_path, env)
        if fra_csv is not None and fra_csv.is_file():
            subprocess.run([sys.executable, str(REPO_ROOT / "tools" / "open_scope.py"), str(fra_csv)],
                           cwd=REPO_ROOT, env=env, check=True)

    return {"wfs_path": str(wfs_path), "analysis": report, "fra_csv": str(fra_csv) if fra_csv else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build & run Step-by-Step user_config project.")
    parser.add_argument("--mode", choices=("open-loop", "closed-loop"), default=None)
    parser.add_argument("--fra", action="store_true", help="Also run parallel Virtual FRA sweep.")
    parser.add_argument("--open-scope", action="store_true", help="Launch Scope GUI on outputs.")
    parser.add_argument("--static-source", action="store_true", help="Link internal core/*.c (private repo only).")
    parser.add_argument("--validate-only", action="store_true", help="Validate 01_sim_config.json & 02_user_controller.h without compiling.")
    parser.add_argument("--no-build-cache", action="store_true", help="Disable reuse of compiled runners.")
    parser.add_argument("--force-rebuild", action="store_true", help="Rebuild even when a valid cached runner exists.")
    recording = parser.add_mutually_exclusive_group()
    recording.add_argument("--record", choices=("fast", "standard", "fine", "ultra"), help="500 ns, 50 ns, 5 ns or 1 ns (ultra) + solver steps")
    recording.add_argument("--detail-window", type=float, nargs=2, metavar=("START_S", "STOP_S"),
                           help="Replay from a warm checkpoint with finer integration and recording")
    args = parser.parse_args(argv)
    if args.detail_window and args.fra:
        parser.error("--detail-window is a transient capture and cannot run FRA")

    summary = run_project(PROJECT_DIR, mode=args.mode, run_fra=args.fra,
                          open_scope=args.open_scope, force_static=args.static_source,
                          validate_only=args.validate_only, profile=args.record, window=args.detail_window,
                          use_cache=not args.no_build_cache, force_rebuild=args.force_rebuild)
    if args.validate_only:
        return 0
    vout = summary["analysis"]["channels"]["vout_v"]
    gate = summary["analysis"]["gate_pairs"][0]
    print(f"Summary: vout_mean={vout['window_mean']:.3f} V, vout_pp={vout['window_p2p']:.4f} V, "
          f"shoot_through={gate['shoot_through_samples']}, wfs={summary['wfs_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
