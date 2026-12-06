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


def _find_core_lib(repo_root: Path) -> Path | None:
    is_win = platform.system() == "Windows"
    candidates = (
        [
            repo_root / "lib" / "sim_ys_core.lib",
            repo_root / "build_cmake" / "Release" / "sim_ys_core.lib",
            repo_root / "build_cmake" / "sim_ys_core.lib",
        ]
        if is_win
        else [
            repo_root / "lib" / "libsim_ys_core.dylib",
            repo_root / "build_cmake" / "libsim_ys_core.dylib",
            repo_root / "build" / "libsim_ys_core.dylib",
        ]
    )
    for c in candidates:
        if c.is_file():
            return c
    return None


def compile_user_runner(project_dir: Path, out_dir: Path, force_static: bool = False) -> Path:
    cfg_dir = project_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    exe_name = "user_sim.exe" if platform.system() == "Windows" else "user_sim"
    out_exe = out_dir / exe_name

    open_shell_srcs = [
        str(cfg_dir / "03_user_plant.c"),
        str(REPO_ROOT / "core" / "config" / "sim_json.c"),
        *sorted(str(p) for p in (REPO_ROOT / "peripherals").glob("*.c")),
        *(str(p) for module in ("abm", "analog", "logic")
          for p in sorted((REPO_ROOT / "devices" / module).glob("*.c"))),
        str(REPO_ROOT / "devices" / "power" / "mosfet_switch.c"),
        str(REPO_ROOT / "devices" / "power" / "diode_pwl.c"),
        str(REPO_ROOT / "control" / "filters" / "iir_biquad.c"),
        str(REPO_ROOT / "control" / "compensators" / "discrete_tf.c"),
    ]
    includes = [
        f"-I{cfg_dir}",
        f"-I{REPO_ROOT / 'include'}",
        f"-I{REPO_ROOT / 'core' / 'config'}",
        f"-I{REPO_ROOT / 'peripherals'}",
        f"-I{REPO_ROOT / 'devices' / 'power'}",
        f"-I{REPO_ROOT / 'devices' / 'analog'}",
        f"-I{REPO_ROOT / 'devices' / 'logic'}",
        f"-I{REPO_ROOT / 'control' / 'filters'}",
        f"-I{REPO_ROOT / 'control' / 'compensators'}",
    ]

    core_lib = None if force_static else _find_core_lib(REPO_ROOT)
    if platform.system() == "Windows":
        if core_lib is None:
            raise RuntimeError("Missing lib/sim_ys_core.lib. Build CMake Release first.")
        cmd = [
            "cl", "/nologo", "/O2", "/W3",
            *includes,
            *open_shell_srcs,
            str(core_lib),
            f"/Fo:{out_dir}{os.sep}",
            f"/Fe:{out_exe}",
        ]
    elif core_lib is not None:
        lib_dir = core_lib.parent
        cmd = [
            os.environ.get("CC", "cc"),
            "-O3", "-std=c99", "-Wall", "-Wextra", "-Werror",
            *includes,
            *open_shell_srcs,
            str(core_lib),
            f"-Wl,-rpath,{lib_dir}",
            "-Wl,-rpath,@loader_path/../lib",
            "-lm",
            "-o", str(out_exe),
        ]
    else:
        # Fallback only inside private full-source checkout before libsim_ys_core is built
        private_core = [
            str(REPO_ROOT / "core" / "linalg" / "dense_lu.c"),
            str(REPO_ROOT / "core" / "ode" / "trbdf2_solver.c"),
            str(REPO_ROOT / "core" / "ode" / "event_scheduler.c"),
            str(REPO_ROOT / "core" / "pwl" / "pwl_engine.c"),
            str(REPO_ROOT / "core" / "mna" / "mna_circuit.c"),
            str(REPO_ROOT / "core" / "wfs_writer" / "wfs_writer.c"),
            str(REPO_ROOT / "core" / "abi" / "sim_ys_core_abi.c"),
        ]
        if not all(Path(p).is_file() for p in private_core):
            raise RuntimeError(
                "lib/libsim_ys_core.dylib not found. Run CMake build or use a Release package."
            )
        cmd = [
            os.environ.get("CC", "cc"),
            "-O3", "-std=c99", "-Wall", "-Wextra", "-Werror", "-DSIM_YS_STATIC",
            *includes,
            f"-I{REPO_ROOT / 'core' / 'linalg'}",
            f"-I{REPO_ROOT / 'core' / 'ode'}",
            f"-I{REPO_ROOT / 'core' / 'pwl'}",
            f"-I{REPO_ROOT / 'core' / 'wfs_writer'}",
            *open_shell_srcs,
            *private_core,
            "-lm", "-lz",
            "-o", str(out_exe),
        ]

    subprocess.run(cmd, cwd=REPO_ROOT, check=True)
    return out_exe


def _sub_env(core_lib: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    pp = [str(REPO_ROOT), str(REPO_ROOT / "scope")]
    if env.get("PYTHONPATH"):
        pp.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp)
    if platform.system() == "Windows" and core_lib is not None:
        env["PATH"] = f"{core_lib.parent}{os.pathsep}{env.get('PATH', '')}"
    return env


def run_project(project_dir: Path, *, mode: str | None = None, run_fra: bool = False,
                open_scope: bool = False, force_static: bool = False,
                validate_only: bool = False) -> dict:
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

    exe = compile_user_runner(project_dir, out_dir, force_static=force_static)
    core_lib = _find_core_lib(REPO_ROOT)
    env = _sub_env(core_lib)

    eff_mode = mode or cfg.get("mode", "closed-loop")
    wfs_path = out_dir / f"{cfg.get('project_name', 'user_sim')}_{eff_mode}.wfs"
    subprocess.run(
        [str(exe), "--config", str(cfg_path), "--mode", eff_mode, "--wfs-out", str(wfs_path)],
        cwd=REPO_ROOT, env=env, check=True,
    )

    sim_cfg = cfg.get("simulation", {})
    t_s0 = float(sim_cfg.get("steady_window_start_s", 0.007))
    t_s1 = float(sim_cfg.get("steady_window_stop_s", cfg.get("simulation", {}).get("t_stop_s", 0.008)))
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
    (out_dir / "analysis.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    fra_cfg = cfg.get("fra", {})
    fra_csv = None
    if run_fra or fra_cfg.get("enabled", False):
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
        subprocess.run([sys.executable, str(REPO_ROOT / "tools" / "open_scope.py"), str(wfs_path)],
                       cwd=REPO_ROOT, env=env, check=True)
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
    args = parser.parse_args(argv)

    summary = run_project(PROJECT_DIR, mode=args.mode, run_fra=args.fra,
                          open_scope=args.open_scope, force_static=args.static_source,
                          validate_only=args.validate_only)
    if args.validate_only:
        return 0
    vout = summary["analysis"]["channels"]["vout_v"]
    gate = summary["analysis"]["gate_pairs"][0]
    print(f"Summary: vout_mean={vout['window_mean']:.3f} V, vout_pp={vout['window_p2p']:.4f} V, "
          f"shoot_through={gate['shoot_through_samples']}, wfs={summary['wfs_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
