"""Build and exercise the independent Solar Boost model, including a frozen-duty control."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import BadZipFile

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from tools.analyze_wfs import _load_wfs


def invoke(command: list[str], log: Path, timeout: int) -> str:
    if (
        command
        and Path(command[0]).name == "cmake"
        and "-S" in command
        and sys.platform == "darwin"
        and Path("/usr/bin/make").is_file()
        and "-G" not in command
        and not any(arg.startswith("-DCMAKE_MAKE_PROGRAM=") for arg in command)
    ):
        command = [*command, "-DCMAKE_MAKE_PROGRAM=/usr/bin/make"]
    run = subprocess.run(command, cwd=log.parent, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=timeout)
    with log.open("a", encoding="utf-8") as output:
        output.write(json.dumps(command) + "\n")
        output.write(run.stdout + run.stderr)
        output.write(f"exit_code={run.returncode}\n")
    if run.returncode != 0:
        raise RuntimeError(f"{command[0]} exited {run.returncode}. See {log}")
    return run.stdout


def check(name: str, passed: bool, value: object, limit: object) -> dict:
    return {"id": name, "passed": bool(passed), "value": value, "limit": limit}


def metrics(wfs: Path, native: dict, frozen: dict, step: bool) -> tuple[dict, list[dict]]:
    manifest, axes, wave = _load_wfs(wfs)
    signals = {entry["id"]: entry["axis"] for entry in manifest["signals"]}
    if not all(np.isfinite(axis).all() and np.all(np.diff(axis) >= 0) for axis in axes.values()):
        raise ValueError("Nonfinite or nonmonotonic WFS time axes")
    if not all(np.isfinite(samples).all() for samples in wave.values()):
        raise ValueError("Nonfinite WFS waveform")
    time = axes[signals["vpv_v"]]
    pv, power, duty = (wave[name] for name in ("vpv_v", "pv_power_w", "duty_active"))
    final = time >= 0.54
    prior = (time > 0.25) & (time < 0.29)
    if final.sum() < 2500 or prior.sum() < 1500 or float(time[-1]) < 0.5999:
        raise ValueError("Incomplete WFS capture")

    optimum_v_a = 330.0 * 9.0 ** (-0.125)
    optimum_p_a = 2.2 * (8.0 / 9.0) * optimum_v_a
    optimum_v_b = 300.0 * 9.0 ** (-0.125) if step else optimum_v_a
    optimum_p_b = 2.2 * (0.55 if step else 1.0) * (8.0 / 9.0) * optimum_v_b
    first_v, final_v = float(pv[prior].mean()), float(pv[final].mean())
    first_p, final_p = float(power[prior].mean()), float(power[final].mean())
    first_duty, final_duty = float(duty[prior].mean()), float(duty[final].mean())
    actual_capture = final_p / optimum_p_b
    frozen_capture = frozen["last_window_mean_w"] / optimum_p_b
    gate = wave["boost_gate"]
    tg = axes[signals["boost_gate"]]
    rising = tg[1:][(gate[:-1] == 0) & (gate[1:] == 1)]
    if rising.size < 80:
        raise ValueError("Insufficient output PWM edges")
    measured_hz = (rising.size - 1) / float(rising[-1] - rising[0])
    adc = np.concatenate([wave[name] for name in ("adc_vpv", "adc_ipv", "adc_il")])
    active_duty_range = [float(duty.min()), float(duty.max())]
    inductor_current_range = [float(wave["il_a"].min()), float(wave["il_a"].max())]
    actual = {
        **native,
        "initial_v": float(pv[0]),
        "before_step_pv_mean_v": first_v,
        "final_pv_mean_v": final_v,
        "before_step_mpp_v": optimum_v_a,
        "final_mpp_v": optimum_v_b,
        "before_step_pv_mean_w": first_p,
        "final_pv_mean_w": final_p,
        "final_available_mpp_w": optimum_p_b,
        "final_power_capture": actual_capture,
        "frozen_duty_power_capture": frozen_capture,
        "before_step_active_duty": first_duty,
        "final_active_duty": final_duty,
        "active_duty_range": active_duty_range,
        "inductor_current_range_a": inductor_current_range,
        "observed_pwm_hz": measured_hz,
    }
    checks = [
        check("initial_point_off_mpp", abs(actual["initial_v"] - optimum_v_a) > 25,
              actual["initial_v"], "> 25 V away from nominal MPP"),
        check("adc_sampled_loop", 29990 <= native["adc_isr_calls"] <= 30005
              and native["adc_isr_overruns"] == 0, native["adc_isr_calls"], [29990, 30005]),
        check("adc_12bit_codes", adc.min() >= 0 and adc.max() <= 4095 and np.all(adc == np.floor(adc)),
              [float(adc.min()), float(adc.max())], [0, 4095]),
        check("average_inductor_current_positive", inductor_current_range[0] > 0.0,
              inductor_current_range[0], 0.0),
        check("mppt_executes", native["mppt_updates"] > 35, native["mppt_updates"], "> 35 valid probe pairs"),
        check("tracks_initial_mpp", abs(first_v - optimum_v_a) <= 6.0 and first_p / optimum_p_a >= 0.985,
              [first_v, first_p / optimum_p_a], [optimum_v_a, 0.985]),
        check("tracks_final_mpp", abs(final_v - optimum_v_b) <= 6.0 and 0.985 <= actual_capture <= 1.001,
              [final_v, actual_capture], [optimum_v_b, 0.985]),
        check("rejects_frozen_duty", frozen_capture < 0.95 and actual_capture - frozen_capture > 0.04,
              [frozen_capture, actual_capture], [0.95, 0.04]),
        check("active_pwm_range", active_duty_range[1] - active_duty_range[0] > 0.06
              and active_duty_range[0] >= 0.15 and active_duty_range[1] <= 0.58,
              active_duty_range, [0.15, 0.58]),
        check("effective_pwm_frequency", abs(measured_hz - 100000.0) < 1000,
              measured_hz, [99000, 101000]),
    ]
    if step:
        checks.append(check("mpp_moves_after_irradiance_step", first_v - final_v >= 15.0
                            and final_duty - first_duty > 0.04,
                            [first_v - final_v, final_duty - first_duty], [15.0, 0.04]))
    return actual, checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=("fixed_irradiance", "irradiance_step"))
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    out = args.out_dir.resolve()
    wfs = out / "waveforms.wfs"
    payload = {"status": "FAIL", "wfs_path": str(wfs), "metrics": {}, "checks": []}
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise ValueError("out-dir must be unique or empty")
        prebuilt_dir = os.environ.get("SIM_YS_PREBUILT_BIN_DIR")
        prebuilt = (Path(prebuilt_dir) / ("solar_mppt_model.exe" if os.name == "nt" else "solar_mppt_model")) if prebuilt_dir else None
        if prebuilt and prebuilt.is_file():
            exe = prebuilt.resolve()
        else:
            cache_root = os.environ.get("SIM_YS_DEMO_BUILD_CACHE")
            build = Path(cache_root).resolve() / "tidm_solar_dcdc_mppt" if cache_root else out / "build"
            if not (build / "CMakeCache.txt").is_file():
                invoke(["cmake", "-S", str(HERE), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
                        "-DBUILD_TESTING=OFF"], out / "build.log", 80)
            invoke(["cmake", "--build", str(build), "--config", "Release", "--target", "solar_mppt_model",
                    "--parallel", "4"], out / "build.log", 100)
            exe = build / "bin" / ("solar_mppt_model.exe" if os.name == "nt" else "solar_mppt_model")
        run = [str(exe)]
        step = args.scenario == "irradiance_step"
        if step:
            run.append("--irradiance-step")
        native = json.loads(invoke([*run, "--wfs-out", str(wfs)], out / "solver.log", 25))
        frozen = json.loads(invoke([*run, "--freeze-duty"], out / "frozen-duty.log", 25))
        actual, checks = metrics(wfs, native, frozen, step)
        payload.update(metrics=actual, checks=checks)
        if all(item["passed"] for item in checks):
            payload["status"] = "PASS"
    except (OSError, RuntimeError, ValueError, KeyError, BadZipFile, subprocess.TimeoutExpired) as error:
        payload["error"] = str(error)
    print(json.dumps(payload, allow_nan=False))
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
