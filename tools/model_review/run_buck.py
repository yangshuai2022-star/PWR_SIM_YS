"""Build the reviewed Buck plant and archive its actual C run and WFS analysis."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from .workbench_io import check_vout_coverage

from .model import PROJECT, ROOT, validate

PLANT = PROJECT / "03_user_plant.c"
CONTROLLER = PROJECT / "02_user_controller.h"
PI_SOURCE = ROOT / "control" / "compensators" / "pi_pif_pid.c"
ANALYZER = ROOT / "tools" / "analyze_wfs.py"


def _run_command(command: list[str], *, timeout: float, stage: str) -> str:
    try:
        completed = subprocess.run(
            command, cwd=ROOT, check=True, text=True, capture_output=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{stage}超过 {timeout:g} 秒") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise RuntimeError(f"{stage}失败（退出码 {error.returncode}）\n{detail}") from error
    return completed.stdout


def _build(executable: Path) -> list[str]:
    sources = [
        PLANT,
        ROOT / "core/config/sim_json.c",
        ROOT / "core/linalg/dense_lu.c",
        ROOT / "core/linalg/sparse_lu.c",
        ROOT / "core/ode/trbdf2_solver.c",
        ROOT / "core/ode/pop_solver.c",
        ROOT / "core/ode/event_scheduler.c",
        ROOT / "core/pwl/pwl_engine.c",
        ROOT / "core/mna/mna_circuit.c",
        ROOT / "core/wfs_writer/wfs_writer.c",
        ROOT / "core/abi/sim_ys_core_abi.c",
        ROOT / "devices/power/diode_pwl.c",
        ROOT / "devices/power/mosfet_switch.c",
        ROOT / "control/filters/iir_biquad.c",
        PI_SOURCE,
        *sorted((ROOT / "peripherals").glob("*.c")),
    ]
    includes = [
        "include", "core/config", "core/linalg", "core/ode", "core/pwl", "core/mna",
        "core/wfs_writer", "devices/power", "control/filters", "control/compensators",
        "peripherals",
    ]
    command = [
        *shlex.split(os.environ.get("CC") or "cc"),
        "-O3", "-std=c99", "-Wall", "-Wextra", "-Werror", "-DSIM_YS_STATIC",
        *(f"-I{path}" for path in includes),
        *(p.relative_to(ROOT).as_posix() for p in sources),
        "-lm", "-lz", "-o", str(executable),
    ]
    _run_command(command, timeout=60, stage="编译 Buck 模型")
    return command


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def run(config: dict, output_dir: Path) -> dict:
    """Run an already confirmed configuration in its own evidence directory."""
    config = validate(config)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    runtime = output_dir / "simulation-config.json"
    executable = output_dir / ("buck_model.exe" if os.name == "nt" else "buck_model")
    wfs = output_dir / "buck.wfs"
    analysis_path = output_dir / "analysis.json"
    trace = output_dir / "c-run.json"
    runtime.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    build_command = _build(executable)
    run_stdout = _run_command(
        [str(executable), "--config", str(runtime), "--wfs-out", str(wfs)],
        timeout=90, stage="运行 Buck 仿真",
    )
    result = json.loads(run_stdout)
    trace.write_text(run_stdout, encoding="utf-8")
    stop_s = config["stop_ms"] * 1e-3
    start_s = stop_s - min(1e-3, stop_s * 0.2)
    step_s = config["step_ms"] * 1e-3
    if config["r_start_ohm"] != config["r_end_ohm"] and step_s < stop_s:
        start_s = max(start_s, step_s)
    analysis_stdout = _run_command(
        [
            sys.executable, str(ANALYZER), "--json", "--gate-pair", "pwm_h,pwm_l",
            "--t-start", str(start_s), "--t-stop", str(stop_s), str(wfs),
        ],
        timeout=30, stage="分析 Buck WFS",
    )
    analysis_path.write_text(analysis_stdout, encoding="utf-8")
    analysis = json.loads(analysis_stdout)
    gate = analysis["gate_pairs"][0]
    vout = analysis["channels"]["vout_v"]
    result["metrics"].update(
        mean_v=vout["window_mean"],
        ripple_v=vout["window_p2p"],
        peak_v=vout["full_max"],
        window_start_ms=start_s * 1e3,
        window_stop_ms=stop_s * 1e3,
        switching_freq_hz=gate["switching_freq_hz"],
        duty_h_mean=gate["duty_h_mean"],
        deadtime_red_ns=gate["min_deadtime_red_ns"],
        deadtime_fed_ns=gate["min_deadtime_fed_ns"],
        solver_health=analysis["solver_health"],
    )
    check_vout_coverage(wfs, stop_s)
    result.update(
        wfs_path=str(wfs),
        analysis_path=str(analysis_path),
        provenance={
            "build_command": build_command,
            "controller": "sim_pi_step" if config["controller"] == "pi" else "USER_CTRL_Run",
            "source_sha256": {
                p.relative_to(ROOT).as_posix(): _sha256(p)
                for p in (PLANT, CONTROLLER, PI_SOURCE, ANALYZER)
            },
            "artifact_sha256": {
                p.name: _sha256(p) for p in (runtime, executable, wfs, analysis_path, trace)
            },
        },
    )
    return result
