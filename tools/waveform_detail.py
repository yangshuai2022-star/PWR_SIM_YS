"""Detailed Buck captures are replayed only by the project runner that built the executable."""

import hashlib
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4


PERIODS = {"fast": 500e-9, "standard": 50e-9, "fine": 5e-9, "ultra": 1e-9}


def run_capture(exe, config, mode, destination, env, *, profile=None, window=None, target_step_s=1e-9):
    if not isinstance(target_step_s, (int, float)) or isinstance(target_step_s, bool) or not math.isfinite(target_step_s) or target_step_s <= 0:
        raise ValueError("target_step_s must be a positive finite number")
    sim = dict(config["simulation"])
    destination = Path(destination)
    with TemporaryDirectory(dir=destination.parent) as work:
        work = Path(work)
        cfg = work / "capture.json"
        command = [str(exe), "--config", str(cfg), "--mode", mode]

        def run(*args):
            cfg.write_text(json.dumps({**config, "simulation": sim}), encoding="utf-8")
            subprocess.run([*command, *map(str, args)], env=env, check=True, timeout=300)

        resume = []
        if window is not None:
            start, stop = window
            if not 0 <= start < stop <= sim["t_stop_s"] or stop - start < 1e-12:
                raise ValueError("细节区间必须在原仿真范围内，且宽度至少为 1 ps")
            if start > 0:
                checkpoint = work / "start.ckpt"
                run("--t-stop", start, "--save-ckpt", checkpoint)
                resume = ["--load-ckpt", checkpoint]
            duration = stop - start
            sim.update(t_stop_s=duration, steady_window_start_s=start, steady_window_stop_s=stop,
                       record_solver_steps=True, rtol=min(sim["rtol"], 1e-6),
                       max_step_s=min(sim["max_step_s"], max(1e-12, duration / 512), float(target_step_s)),
                       sample_period_s=min(sim["sample_period_s"], max(1e-12, duration / 1024), float(target_step_s)))
        elif profile:
            sim.update(sample_period_s=PERIODS[profile], record_solver_steps=profile in ("fine", "ultra"))
            if profile == "ultra":
                sim.update(max_step_s=min(sim["max_step_s"], 1e-9), rtol=min(sim["rtol"], 1e-6))
        if not math.isfinite(sim["sample_period_s"]) or sim["sample_period_s"] <= 0:
            raise ValueError("无效的录波间隔")
        wave = work / "capture.wfs"
        run(*resume, "--wfs-out", wave)
        wave.replace(destination)
    return destination


def open_project_scope(exe, config, mode, wave, env):
    from waveform_scope.scope_data import file_case
    from waveform_scope.scope_desktop import run_app

    case = file_case(wave)
    digest = hashlib.sha256(exe.read_bytes()).digest()
    generations = {case.id: case.archive_generation}

    def supported(capture):
        return capture.case.id in generations and generations[capture.case.id] == capture.case.archive_generation

    def refine(capture, start, stop):
        if not supported(capture) or hashlib.sha256(exe.read_bytes()).digest() != digest:
            raise ValueError("当前波形或仿真程序已变化，请重新运行工程")
        start, stop = max(start, capture.lower), min(stop, capture.upper, config["simulation"]["t_stop_s"])
        target = wave.with_name(f"{wave.stem}_detail_{uuid4().hex[:8]}.wfs")
        run_capture(exe, config, mode, target, env, window=(start, stop))
        detail = file_case(target)
        generations[detail.id] = detail.archive_generation
        return target

    return run_app({case.id: case}, detail_builder=refine, detail_supported=supported,
                   restore_previous=False, enable_ipc=False)
