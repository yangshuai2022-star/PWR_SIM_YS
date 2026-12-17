"""Run the workbench's confirmed electrical netlist through the C99 DSP/MNA model."""

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys

from .projects import ROOT, TRANSFERS, validate
from .workbench_io import check_vout_coverage

REFERENCE = ROOT / "user_config/projects/workbench_reference"
PLANT = REFERENCE / "03_user_plant.c"
CONTROLLER = REFERENCE / "02_user_controller.h"
ANALYZER = ROOT / "tools/analyze_wfs.py"
ADC_REFERENCE_V = 3.3
PWM_CLOCK_HZ = 200e6

SOURCES = (
    PLANT.relative_to(ROOT).as_posix(),
    "core/config/sim_json.c", "core/linalg/dense_lu.c", "core/linalg/sparse_lu.c",
    "core/ode/trbdf2_solver.c", "core/ode/pop_solver.c",
    "core/ode/event_scheduler.c", "core/pwl/pwl_engine.c", "core/mna/mna_circuit.c",
    "core/wfs_writer/wfs_writer.c", "core/abi/sim_ys_core_abi.c",
    "control/compensators/pi_pif_pid.c",
    *(p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "peripherals").glob("*.c"))),
)
INCLUDES = (
    "include", "core/config", "core/linalg", "core/ode", "core/pwl", "core/mna",
    "core/wfs_writer", "control/compensators", "peripherals",
)


@dataclass(frozen=True)
class Prepared:
    executable: Path
    runtime: Path
    netlist: Path
    fs_hz: float
    build_command: tuple[str, ...]

    def arguments(self):
        return [str(self.executable), "--config", str(self.runtime), "--netlist", str(self.netlist)]


def _command(args, *, timeout, stage):
    try:
        result = subprocess.run(args, cwd=ROOT, check=True, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{stage}超过 {timeout:g} 秒") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise RuntimeError(f"{stage}失败（退出码 {error.returncode}）\n{detail}") from error
    except OSError as error:
        raise RuntimeError(f"{stage}无法启动：{error}") from error
    return result.stdout


def _write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _netlist_element(part, gate_pins):
    pins, p = part["pins"], part["params"]
    entry = {"type": part["type"], "name": part["id"]}
    if part["type"] == "mosfet":
        entry.update(d=pins["D"], s=pins["S"], pin=gate_pins[pins["G"]], mod_ch=0,
                     g_on=1 / p["ron_ohm"], coss_f=p["coss_pf"] * 1e-12, body_vf=p["vf_v"])
    elif part["type"] == "diode":
        entry.update(a=pins["A"], k=pins["K"], vf=p["vf_v"], g_on=1 / p["ron_ohm"])
    else:
        entry.update(p=pins["p"], n=pins["n"])
        if part["type"] == "vdc":
            entry.update(v=p["v"])
        elif part["type"] == "inductor":
            entry.update(l=p["l_uh"] * 1e-6, r_ser=p["dcr_ohm"], i_init=0.0)
        elif part["type"] == "capacitor":
            entry.update(c=p["c_uf"] * 1e-6, r_esr=p["esr_ohm"], v_init=0.0)
        elif part["type"] == "resistor":
            entry.update(r=p["ohm"])
        else:
            raise ValueError(f"没有 {part['type']} 的 MNA 器件适配")
    return entry


def _netlist(project):
    bindings = project["control_graph"]["bindings"]
    gate_pins = {bindings["pwm_a"]: "A_H"}
    if bindings["pwm_b"] is not None:
        gate_pins[bindings["pwm_b"]] = "A_L"
    elements = [_netlist_element(part, gate_pins) for part in project["elements"]]
    current_element = bindings["current_element"]
    node_p, node_n = bindings["vout_p"], bindings["vout_n"]
    signals = [
        {"sig_id": 0, "kind": "node_v", "p": node_p, "n": node_n},
        {"sig_id": 1, "kind": "elem_i", "elem": current_element,
         "gain": ADC_REFERENCE_V / project["params"]["il_span_a"], "clamp": True,
         "min": 0.0, "max": ADC_REFERENCE_V},
    ]
    active = next(part for part in elements if part.get("pin") == "A_H")
    buck = project["topology"] == "sync_buck"
    switch_node = active["s"] if buck else active["d"]
    probes = [
        {"id": "vout_v", "label": "Vout", "kind": "node_v", "p": node_p, "n": node_n},
        {"id": "il_a", "label": "iL", "kind": "elem_i", "elem": current_element},
        {"id": "vsw_v", "label": "Vsw", "kind": "node_v", "p": switch_node, "n": node_n},
        {"id": "pwm_h", "label": f"{active['name']} gate", "kind": "gate", "pin": "A_H"},
        {"id": "pwm_compare_duty", "label": "PWM compare duty", "kind": "mod_duty"},
        {"id": "adc_vout_v", "label": "ADC Vout", "kind": "adc_phys", "unit": "V", "soc_id": 0},
        {"id": "adc_il_a", "label": "ADC iL", "kind": "adc_phys", "unit": "A", "soc_id": 1},
    ]
    if buck:
        low = next(part for part in elements if part.get("pin") == "A_L")
        probes.append({"id": "pwm_l", "label": f"{low['name']} gate", "kind": "gate", "pin": "A_L"})
    return {"schema": "sim_ys.mna_netlist.v1", "name": project["name"], "elements": elements,
            "signals": signals, "probes": probes}


def _actual_sample_rate(project):
    factor = 1 if project["control"] == "peak_current" else 2
    counts = math.floor(PWM_CLOCK_HZ / (project["params"]["fs_khz"] * 1000 * factor) + .5)
    return PWM_CLOCK_HZ / (factor * counts)


def prepare(project, output_dir):
    """Build once per run; concurrent tone runs only read these prepared files."""
    project = validate(project)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    executable = output_dir / ("reference_switching.exe" if os.name == "nt" else "reference_switching")
    runtime = output_dir / "simulation-config.json"
    netlist = output_dir / "mna-netlist.json"
    load = next(part for part in project["elements"] if part["id"] == "R1")
    settings = {"peak_max_a": 0.0, "slope_a_us": 0.0, **project["params"],
                "topology": project["topology"], "control": project["control"],
                "current_element": project["control_graph"]["bindings"]["current_element"],
                "load_ohm": load["params"]["ohm"]}
    _write_json(runtime, settings)
    _write_json(netlist, _netlist(project))

    command = (
        *shlex.split(os.environ.get("CC") or "cc"),
        "-O3", "-std=c99", "-Wall", "-Wextra", "-Werror", "-DSIM_YS_STATIC",
        *(f"-I{path}" for path in INCLUDES), *SOURCES, "-lm", "-lz", "-o", str(executable),
    )
    _command(command, timeout=60, stage="编译 C99 开关模型")
    return Prepared(executable, runtime, netlist, _actual_sample_rate(project), command)


def run_tone(prepared, *, frequency_hz, transfer, amplitude, settle_cycles, measure_cycles):
    """Measure one tone at the final DC operating point using the actual switching model."""
    if transfer not in TRANSFERS:
        raise ValueError("不支持的扫频注入和测量组合")
    if not math.isfinite(frequency_hz) or not 0 < frequency_hz < prepared.fs_hz / 2:
        raise ValueError(f"扰动频率须位于 0–{prepared.fs_hz / 2:g} Hz 开区间")
    if not math.isfinite(amplitude) or amplitude <= 0:
        raise ValueError("扰动幅值须为有限正数")
    if not 0 <= settle_cycles <= 1000 or not 1 <= measure_cycles <= 1000:
        raise ValueError("扫频周期数越界")
    output = _command(
        [*prepared.arguments(), "--fra-mode", transfer, "--fra-freq", str(frequency_hz),
         "--fra-amp", str(amplitude), "--fra-settle", str(settle_cycles), "--fra-meas", str(measure_cycles)],
        timeout=60, stage="运行 C99 单频注入",
    )
    return json.loads(output)


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _acceptance(project, result, wave, start_s, stop_s):
    metrics = result["metrics"]
    vout, il = wave["channels"]["vout_v"], wave["channels"]["il_a"]
    gate = wave["gate_pairs"][0] if wave["gate_pairs"] else {}
    metrics.update(
        mean_v=vout["window_mean"], ripple_v=vout["window_p2p"], peak_v=vout["full_max"],
        il_mean_a=il["window_mean"], il_p2p_a=il["window_p2p"],
        il_peak_a=max(abs(il["full_min"]), abs(il["full_max"])),
        window_start_ms=start_s * 1e3, window_stop_ms=stop_s * 1e3,
        switching_freq_hz=gate.get("switching_freq_hz", metrics["observed_switching_freq_hz"]),
        duty_h_mean=wave["channels"]["pwm_h"]["window_mean"],
        deadtime_red_ns=gate.get("min_deadtime_red_ns"), deadtime_fed_ns=gate.get("min_deadtime_fed_ns"),
        solver_health={
            "diag_steps": metrics["step_count"],
            "step_h_min_s": wave["channels"]["step_h_s"]["full_min"],
            "newton_iters_max": int(wave["channels"]["newton_iters"]["full_max"]),
            "rejected_total": metrics["rejected_steps"],
        },
    )
    calls = result["calls"]
    vref = project["params"]["vref_v"]
    measured_fs = metrics["switching_freq_hz"]
    peak = project["control"] == "peak_current"
    actuator = "dsp_dac_set_phys" if peak else "dsp_pwm_set_pcmd"
    checks = {
        "vout_within_1_percent": abs(metrics["mean_v"] - vref) <= .01 * vref,
        "pulse_frequency_matches_timebase": measured_fs is not None and
            math.isclose(measured_fs, metrics["fs_hz"], rel_tol=.02),
        "adc_interrupts_without_overrun": calls["workbench_adc_isr"] > 0 and metrics["adc_overruns"] == 0,
        "controller_updates_actuator": 0 < calls["workbench_adc_isr"] == calls["sim_pi_step"] == calls[actuator],
        "no_ost": not metrics["ost_latched"],
    }
    if project["topology"] == "sync_buck":
        dead = metrics["effective_dead_ns"]
        checks.update(
            no_gate_overlap=metrics["shoot_through_samples"] == 0 and gate["shoot_through_samples"] == 0,
            red_matches_timebase=metrics["deadtime_red_ns"] is not None and
                math.isclose(metrics["deadtime_red_ns"], dead, abs_tol=0.05),
            fed_matches_timebase=metrics["deadtime_fed_ns"] is not None and
                math.isclose(metrics["deadtime_fed_ns"], dead, abs_tol=0.05),
        )
    if peak:
        checks["cbc_cuts_gate_pulses"] = calls["cbc_pwm_cutoffs"] > 0
    return checks


def run_time(project, output_dir):
    """Run one closed-loop time-domain experiment and preserve actual metrics and WFS."""
    project = validate(project)
    output_dir = Path(output_dir).resolve()
    prepared = prepare(project, output_dir)
    wfs, analysis, trace = (output_dir / name for name in ("workbench.wfs", "analysis.json", "c-run.json"))
    raw = _command([*prepared.arguments(), "--wfs-out", str(wfs)], timeout=90, stage="运行 C99 时域模型")
    result = json.loads(raw)
    trace.write_text(raw, encoding="utf-8")

    stop_s = project["params"]["stop_ms"] * 1e-3
    start_s = stop_s - min(1e-3, stop_s * .2)
    gates = ["--gate-pair", "pwm_h,pwm_l"] if project["topology"] == "sync_buck" else []
    raw_analysis = _command(
        [sys.executable, str(ANALYZER), "--json", "--t-start", str(start_s),
         "--t-stop", str(stop_s), *gates, str(wfs)],
        timeout=30, stage="分析 WFS 波形",
    )
    check_vout_coverage(wfs, stop_s)
    wave = json.loads(raw_analysis)
    checks = _acceptance(project, result, wave, start_s, stop_s)
    result.update(
        domain="time", passed=all(checks.values()), checks=checks,
        artifacts={"wfs": wfs.name, "analysis": analysis.name, "trace": trace.name,
                   "netlist": prepared.netlist.name, "config": prepared.runtime.name},
        provenance={"build_command": prepared.build_command,
                    "source_sha256": {name: _sha256(ROOT / name) for name in (
                        *SOURCES, CONTROLLER.relative_to(ROOT).as_posix(),
                        ANALYZER.relative_to(ROOT).as_posix(), Path(__file__).relative_to(ROOT).as_posix(),
                    )},
                    "artifact_sha256": {path.name: _sha256(path) for path in
                                         (wfs, trace, prepared.netlist, prepared.runtime, prepared.executable)}},
    )
    _write_json(analysis, {"result": result, "waveforms": wave})
    return result
