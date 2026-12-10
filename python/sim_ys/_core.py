"""ctypes loader & helpers for sim_ys_core (.dylib on macOS arm64 / .dll on Windows x64)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import platform
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_ABI_VERSION = 1


def find_repo_root() -> Path:
    return REPO_ROOT


def find_core_library(repo_root: Path | None = None) -> Path | None:
    root = Path(repo_root) if repo_root else REPO_ROOT
    system = platform.system()
    if system == "Windows":
        names = [
            root / "lib" / "sim_ys_core.dll",
            root / "bin" / "sim_ys_core.dll",
            root / "build_cmake" / "lib" / "sim_ys_core.dll",
            root / "build_cmake" / "bin" / "sim_ys_core.dll",
            root / "build_cmake" / "Release" / "sim_ys_core.dll",
            root / "build_cmake" / "sim_ys_core.dll",
        ]
    elif system == "Darwin":
        names = [
            root / "lib" / "libsim_ys_core.dylib",
            root / "build_cmake" / "lib" / "libsim_ys_core.dylib",
            root / "build_cmake" / "libsim_ys_core.dylib",
            root / "build" / "libsim_ys_core.dylib",
        ]
    else:
        names = [
            root / "lib" / "libsim_ys_core.so",
            root / "build_cmake" / "lib" / "libsim_ys_core.so",
            root / "build_cmake" / "libsim_ys_core.so",
        ]
    for path in names:
        if path.is_file():
            return path
    return None


def load_core_library(lib_path: Path | str | None = None) -> ctypes.CDLL:
    path = Path(lib_path) if lib_path else find_core_library()
    if path is None or not path.is_file():
        raise FileNotFoundError(
            "Unable to locate sim_ys_core shared library under lib/ or build_cmake/."
        )
    if platform.system() == "Windows" and hasattr(ctypes, "WinDLL"):
        import os

        os.add_dll_directory(str(path.parent))
    lib = ctypes.CDLL(str(path))
    lib.sim_ys_abi_version.argtypes = []
    lib.sim_ys_abi_version.restype = ctypes.c_uint32
    lib.sim_ys_version_string.argtypes = []
    lib.sim_ys_version_string.restype = ctypes.c_char_p
    ver = int(lib.sim_ys_abi_version())
    if ver != EXPECTED_ABI_VERSION:
        raise RuntimeError(f"ABI mismatch: expected {EXPECTED_ABI_VERSION}, got {ver}")
    return lib


def abi_version(lib_path: Path | str | None = None) -> int:
    return int(load_core_library(lib_path).sim_ys_abi_version())


def version_string(lib_path: Path | str | None = None) -> str:
    raw = load_core_library(lib_path).sim_ys_version_string()
    return raw.decode("utf-8") if raw else ""


def run_user_project(project_dir: Path | str, *, mode: str = "closed-loop",
                     fra: bool = False, open_scope: bool = False) -> None:
    proj = Path(project_dir).resolve()
    runner_py = proj / "04_run_sim.py"
    if not runner_py.is_file():
        raise FileNotFoundError(f"Missing 04_run_sim.py in {proj}")
    cmd = [sys.executable, str(runner_py), "--mode", mode]
    if fra:
        cmd.append("--fra")
    if open_scope:
        cmd.append("--open-scope")
    subprocess.run(cmd, cwd=REPO_ROOT, check=True)
