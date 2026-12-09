"""Build each reference model against the same SIM_YS core and toolchain."""

import json
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[3]


def invoke(command, log: Path, timeout: int) -> str:
    command = list(map(str, command))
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


def build(target: str, output: Path) -> Path:
    build_dir = output / "build"
    log = output / "build.log"
    invoke(["cmake", "-S", ROOT, "-B", build_dir, "-DCMAKE_BUILD_TYPE=Release",
            "-DBUILD_TESTING=OFF"], log, 90)
    invoke(["cmake", "--build", build_dir, "--config", "Release", "--target", target,
            "--parallel", "4"], log, 180)
    executable = build_dir / "bin" / (target + (".exe" if os.name == "nt" else ""))
    if not executable.is_file():
        raise FileNotFoundError(f"CMake target did not produce {executable}")
    return executable
