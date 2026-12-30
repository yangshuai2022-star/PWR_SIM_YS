"""Build each reference model against the same SIM_YS core and toolchain."""

import json
import os
from pathlib import Path
import platform
import subprocess


ROOT = Path(__file__).resolve().parents[3]


def _normalize_cmake_command(command: list[str]) -> list[str]:
    if (
        command
        and Path(command[0]).name == "cmake"
        and "-S" in command
        and platform.system() == "Darwin"
        and Path("/usr/bin/make").is_file()
        and "-G" not in command
        and not any(arg.startswith("-DCMAKE_MAKE_PROGRAM=") for arg in command)
    ):
        return [*command, "-DCMAKE_MAKE_PROGRAM=/usr/bin/make"]
    return command


def invoke(command, log: Path, timeout: int) -> str:
    command = _normalize_cmake_command(list(map(str, command)))
    with log.open("a", encoding="utf-8") as output:
        output.write(json.dumps(command, ensure_ascii=False) + "\n")
        result = subprocess.run(command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=timeout, errors="replace")
        output.write(result.stdout)
        output.write(f"exit_code={result.returncode}\n")
    if result.returncode:
        detail = result.stdout.strip().splitlines()
        raise RuntimeError(f"{command[0]} exited {result.returncode}: {detail[-1] if detail else log}")
    return result.stdout
def cmake_build_dir(cache_key: str, output: Path) -> Path:
    cache_root = os.environ.get("SIM_YS_DEMO_BUILD_CACHE")
    if cache_root:
        return Path(cache_root).resolve() / cache_key
    return output / "build"


def find_prebuilt(target: str) -> Path | None:
    prebuilt_dir = os.environ.get("SIM_YS_PREBUILT_BIN_DIR")
    if not prebuilt_dir:
        return None
    name = target + (".exe" if os.name == "nt" else "")
    candidate = Path(prebuilt_dir) / name
    return candidate.resolve() if candidate.is_file() else None


def build_cmake_target(source_dir: Path, target: str, output: Path, *, cache_key: str,
                       configure_timeout: int = 90, build_timeout: int = 180) -> Path:
    prebuilt = find_prebuilt(target)
    if prebuilt is not None:
        return prebuilt
    build_dir = cmake_build_dir(cache_key, output)
    log = output / "build.log"
    if not (build_dir / "CMakeCache.txt").is_file():
        invoke(["cmake", "-S", source_dir, "-B", build_dir, "-DCMAKE_BUILD_TYPE=Release",
                "-DBUILD_TESTING=OFF"], log, configure_timeout)
    invoke(["cmake", "--build", build_dir, "--config", "Release", "--target", target,
            "--parallel", "4"], log, build_timeout)
    executable = build_dir / "bin" / (target + (".exe" if os.name == "nt" else ""))
    if not executable.is_file():
        raise FileNotFoundError(f"CMake target did not produce {executable}")
    return executable


def build(target: str, output: Path) -> Path:
    return build_cmake_target(ROOT, target, output, cache_key="_root_cmake")
