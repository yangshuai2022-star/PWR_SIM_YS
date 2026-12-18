#!/usr/bin/env python3
"""Isolated Open-Core (PWR_SIM_YS) release build & gate verification runner."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools import build_public_release as bpr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build_cmake")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild CMake Release targets before staging")
    parser.add_argument("--platform", default=bpr.default_platform_tag())
    parser.add_argument("--quick", action="store_true",
                        help="Run Gates 1-3 + isolated CMake + sim-ys CLI smoke (skip full 30-scenario TI demo verify)")
    args = parser.parse_args(argv)
    import platform as _platform
    cmake_extra = ["-DCMAKE_MAKE_PROGRAM=/usr/bin/make"] if (_platform.system() == "Darwin" and Path("/usr/bin/make").is_file()) else []
    build_dir = args.build_dir.resolve()
    if args.rebuild or not (build_dir / "lib").is_dir():
        subprocess.run(["cmake", "-S", str(ROOT), "-B", str(build_dir), "-DCMAKE_BUILD_TYPE=Release", *cmake_extra], check=True)
        subprocess.run(["cmake", "--build", str(build_dir), "--parallel"], check=True)

    with TemporaryDirectory(prefix="pwr_sim_ys_gate_") as tmp:
        stage_dir = Path(tmp) / "PWR_SIM_YS_public"
        zip_path = bpr.stage_public_repo(build_dir, stage_dir, args.platform)
        bpr.verify_gate_1_symbols(stage_dir, args.platform)
        bpr.verify_gate_2_strings(stage_dir)
        bpr.verify_gate_3_source_purity(stage_dir, zip_path)
        if args.quick:
            # Verify isolated public CMake build + editable package metadata + sim-ys CLI
            import os, re, shutil, zipfile
            m_ver = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
            expected_ver = m_ver.group(1) if m_ver else "0.4.0"
            iso = Path(tmp) / "iso_quick"
            iso.mkdir()
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(iso)
            if shutil.which("cmake"):
                subprocess.run(
                    ["cmake", "-S", str(iso), "-B", str(Path(tmp) / "iso_build"), "-DCMAKE_BUILD_TYPE=Release", *cmake_extra],
                    cwd=iso, check=True,
                )
                subprocess.run(
                    ["cmake", "--build", str(Path(tmp) / "iso_build"), "--parallel"],
                    cwd=iso, check=True,
                )
            venv_dir = Path(tmp) / "iso_venv"
            venv_py = venv_dir / ("Scripts/python.exe" if args.platform.startswith("windows") else "bin/python")
            venv_cli = venv_dir / ("Scripts/sim-ys.exe" if args.platform.startswith("windows") else "bin/sim-ys")
            env_clean = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
                           cwd=iso, env=env_clean, check=True)
            if sys.prefix != sys.base_prefix:
                import site
                iso_sp = next(venv_dir.glob("lib/python*/site-packages"), venv_dir / "Lib/site-packages")
                if iso_sp.is_dir():
                    host_sp = [p for p in site.getsitepackages() if Path(p).is_dir()]
                    (iso_sp / "_host_venv.pth").write_text("\n".join(host_sp) + "\n", encoding="utf-8")
            subprocess.run([str(venv_py), "-m", "pip", "install", "--no-build-isolation", "--no-deps", "-e", "."],
                           cwd=iso, env=env_clean, check=True)
            subprocess.run(
                [str(venv_py), "-c",
                 "import importlib.metadata, json, subprocess; "
                 "pkg_ver = importlib.metadata.version('sim-ys'); "
                 f"info = json.loads(subprocess.check_output([r'{venv_cli}', 'info', '--json'], text=True)); "
                 f"assert info['core_version'] == pkg_ver == {expected_ver!r}, (info['core_version'], pkg_ver); "
                 f"subprocess.check_call([r'{venv_cli}', 'preflight', '--json', '--spec', 'user_config/template_mna/sim_spec.json'])"],
                cwd=iso, env=env_clean, check=True,
            )
            print("Quick Open-Core Release Gate PASS (Gates 1-3 + isolated public CMake + pip-installed sim-ys CLI)")
        else:
            bpr.verify_gate_4_isolated_consumer(stage_dir, args.platform)
            print("Full Open-Core Release Gate PASS (Gates 1-4 incl. public CMake, CLI & TI demos)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
