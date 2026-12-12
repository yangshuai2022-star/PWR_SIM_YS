#!/usr/bin/env python3
"""Zero-dependency pre-flight validator for Step 1 (01_sim_config.json) & Step 2 (02_user_controller.h)."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

CONTROLLER_KINDS = frozenset({
    "pi", "pif", "pid", "pidf",
    "type_ii", "type_iii", "modified_pi",
    "lead", "lag", "1p1z", "2p2z", "3p3z",
})

_FS_RE = re.compile(r"^\s*#\s*define\s+USER_CTRL_FS_HZ\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\b", re.MULTILINE)


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _req_num(
    sec: dict[str, Any],
    sec_name: str,
    key: str,
    errors: list[str],
    *,
    gt: float | None = None,
    ge: float | None = None,
    lt: float | None = None,
    le: float | None = None,
    hint: str = "",
) -> float | None:
    path = f"{sec_name}.{key}"
    if key not in sec:
        errors.append(f"缺少必填参数 {path}" + (f"（{hint}）" if hint else ""))
        return None
    raw = sec[key]
    if not _is_num(raw):
        errors.append(f"{path} 必须是有限数值，当前为 {raw!r}")
        return None
    val = float(raw)
    if gt is not None and not (val > gt):
        errors.append(f"{path} = {val:g} 超出范围：要求 > {gt:g}" + (f"（{hint}）" if hint else ""))
        return None
    if ge is not None and not (val >= ge):
        errors.append(f"{path} = {val:g} 超出范围：要求 >= {ge:g}" + (f"（{hint}）" if hint else ""))
        return None
    if lt is not None and not (val < lt):
        errors.append(f"{path} = {val:g} 超出范围：要求 < {lt:g}" + (f"（{hint}）" if hint else ""))
        return None
    if le is not None and not (val <= le):
        errors.append(f"{path} = {val:g} 超出范围：要求 <= {le:g}" + (f"（{hint}）" if hint else ""))
        return None
    return val


def validate_config_dict(
    cfg: dict[str, Any],
    *,
    check_fra: bool = False,
    controller_h_path: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Validate 01_sim_config.json dict and optional 02_user_controller.h. Return (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(cfg, dict):
        return (["配置文件根节点必须是 JSON 对象"], [])

    pname = cfg.get("project_name")
    if not isinstance(pname, str) or not pname.strip():
        errors.append("project_name 必须是非空字符串（用于生成 out/<project_name>_<mode>.wfs）")

    mode = cfg.get("mode", "closed-loop")
    if mode not in ("open-loop", "closed-loop"):
        errors.append(f"mode = {mode!r} 无效：仅支持 'open-loop' 或 'closed-loop'")

    plant = cfg.get("plant")
    if not isinstance(plant, dict):
        errors.append("缺少必填对象 plant")
        plant = {}

    dsp = cfg.get("dsp_peripherals")
    if not isinstance(dsp, dict):
        errors.append("缺少必填对象 dsp_peripherals")
        dsp = {}

    sim = cfg.get("simulation")
    if not isinstance(sim, dict):
        errors.append("缺少必填对象 simulation")
        sim = {}

    # 1. plant.*
    vin = _req_num(plant, "plant", "vin_v", errors, gt=0.0, le=2000.0, hint="直流输入电压 [V]")
    vref = _req_num(plant, "plant", "vref_target_v", errors, gt=0.0, le=2000.0, hint="目标输出电压 [V]")
    _req_num(plant, "plant", "l_h", errors, gt=0.0, le=1.0, hint="功率电感 [H]")
    _req_num(plant, "plant", "r_l_ohm", errors, ge=0.0, le=100.0, hint="电感 DCR [Ω]")
    _req_num(plant, "plant", "c_out_f", errors, gt=0.0, le=1.0, hint="输出电容 [F]")
    _req_num(plant, "plant", "r_esr_ohm", errors, ge=0.0, le=10.0, hint="输出电容 ESR [Ω]")
    _req_num(plant, "plant", "r_load_init_ohm", errors, gt=0.0, le=1e6, hint="初始负载电阻 [Ω]")
    _req_num(plant, "plant", "r_load_step_ohm", errors, gt=0.0, le=1e6, hint="跳变后负载电阻 [Ω]")
    load_step_t = _req_num(plant, "plant", "load_step_t_s", errors, ge=0.0, hint="负载阶跃时刻 [s]")
    _req_num(plant, "plant", "coss_f", errors, ge=0.0, le=1e-6, hint="MOSFET Coss [F]")
    _req_num(plant, "plant", "mosfet_g_on_s", errors, gt=0.0, le=1e5, hint="导通电导 1/Rds(on) [S]")

    if vin is not None and vref is not None and vref >= vin:
        warnings.append(
            f"plant.vref_target_v ({vref:g} V) >= plant.vin_v ({vin:g} V)：若仍使用默认 Buck 降压拓扑，"
            "请确认降压工况或已在 03_user_plant.c 中更换为 Boost/升降压拓扑"
        )

    # 2. dsp_peripherals.*
    clk_hz = _req_num(dsp, "dsp_peripherals", "clk_hz", errors, ge=1e6, le=2e9, hint="PWM 时钟频率 [Hz]")
    f_sw_hz = _req_num(dsp, "dsp_peripherals", "f_sw_hz", errors, ge=1e3, le=5e6, hint="开关频率 [Hz]")
    red_ns = _req_num(dsp, "dsp_peripherals", "deadband_red_ns", errors, ge=0.0, le=10000.0, hint="上升沿死区 [ns]")
    fed_ns = _req_num(dsp, "dsp_peripherals", "deadband_fed_ns", errors, ge=0.0, le=10000.0, hint="下降沿死区 [ns]")
    isr_delay = _req_num(dsp, "dsp_peripherals", "isr_exec_delay_s", errors, ge=0.0, hint="ISR 计算延时 [s]")
    softstart = _req_num(dsp, "dsp_peripherals", "softstart_time_s", errors, ge=0.0, hint="软启动时间 [s]")
    ocp_a = _req_num(dsp, "dsp_peripherals", "ocp_limit_a", errors, gt=0.0, hint="硬件 OCP 阈值 [A]")
    vout_span = _req_num(dsp, "dsp_peripherals", "adc_vout_span_v", errors, gt=0.0, hint="Vout ADC 满量程 [V]")
    il_span = _req_num(dsp, "dsp_peripherals", "adc_il_span_a", errors, gt=0.0, hint="IL ADC 满量程 [A]")
    duty_min = _req_num(dsp, "dsp_peripherals", "duty_min", errors, ge=0.0, lt=1.0, hint="最小占空比 [pu]")
    duty_max = _req_num(dsp, "dsp_peripherals", "duty_max", errors, gt=0.0, le=1.0, hint="最大占空比 [pu]")
    ol_duty = _req_num(dsp, "dsp_peripherals", "open_loop_duty", errors, ge=0.0, le=1.0, hint="开环占空比 [pu]")

    if clk_hz is not None and f_sw_hz is not None:
        prd = clk_hz / (2.0 * f_sw_hz)
        if prd < 20.0:
            errors.append(
                f"PWM 计数周期 clk_hz/(2*f_sw_hz) = {prd:.2f} < 20：占空比与死区分辨率过低，"
                "请提高 dsp_peripherals.clk_hz 或降低 dsp_peripherals.f_sw_hz"
            )

    if f_sw_hz is not None:
        t_sw = 1.0 / f_sw_hz
        if red_ns is not None and fed_ns is not None:
            db_sum_s = (red_ns + fed_ns) * 1e-9
            if db_sum_s >= 0.4 * t_sw:
                errors.append(
                    f"死区总和 ({red_ns + fed_ns:g} ns) >= 40% 开关周期 ({0.4 * t_sw * 1e9:.1f} ns)，"
                    "有效占空比空间不足，请减小 deadband_red_ns/deadband_fed_ns 或降低 f_sw_hz"
                )
        if isr_delay is not None:
            if isr_delay >= max(0.0, t_sw - 0.5e-6):
                errors.append(
                    f"dsp_peripherals.isr_exec_delay_s ({isr_delay * 1e6:.2f} µs) 过大，"
                    f"加上 ADC 转换时间 (0.5 µs) 已接近或超过开关周期 ({t_sw * 1e6:.2f} µs)，将触发 ISR overruns"
                )
            elif isr_delay > 0.8 * t_sw:
                warnings.append(
                    f"dsp_peripherals.isr_exec_delay_s ({isr_delay * 1e6:.2f} µs) > 80% 开关周期 "
                    f"({t_sw * 1e6:.2f} µs)，实际中断裕度偏紧"
                )

    if vref is not None and vout_span is not None:
        if vref >= vout_span:
            errors.append(
                f"dsp_peripherals.adc_vout_span_v ({vout_span:g} V) 必须严格大于 plant.vref_target_v ({vref:g} V)，"
                "否则 ADC 将满码饱和，建议至少设 >= 1.2 * vref_target_v"
            )
        elif vout_span < 1.2 * vref:
            warnings.append(
                f"dsp_peripherals.adc_vout_span_v ({vout_span:g} V) < 1.2 * vref_target_v ({1.2 * vref:g} V)，"
                "启动过冲期间存在 ADC 削顶风险"
            )

    if ocp_a is not None and il_span is not None and ocp_a > il_span:
        errors.append(
            f"dsp_peripherals.ocp_limit_a ({ocp_a:g} A) > adc_il_span_a ({il_span:g} A)："
            "硬件 OCP 阈值超出电流采样 ADC 量程，请增大 adc_il_span_a 或调小 ocp_limit_a"
        )

    if duty_min is not None and duty_max is not None:
        if duty_min >= duty_max:
            errors.append(f"dsp_peripherals.duty_min ({duty_min:g}) 必须严格小于 duty_max ({duty_max:g})")
        elif ol_duty is not None and (ol_duty < duty_min or ol_duty > duty_max):
            errors.append(
                f"dsp_peripherals.open_loop_duty ({ol_duty:g}) 必须在 [{duty_min:g}, {duty_max:g}] 区间内"
            )

    # 3. simulation.*
    if not isinstance(sim.get("record_solver_steps", False), bool):
        errors.append("simulation.record_solver_steps 必须为布尔值")
    t_stop = _req_num(sim, "simulation", "t_stop_s", errors, gt=0.0, le=10.0, hint="总仿真时长 [s]")
    sw_start = _req_num(sim, "simulation", "steady_window_start_s", errors, ge=0.0, hint="稳态窗口起点 [s]")
    sw_stop = _req_num(sim, "simulation", "steady_window_stop_s", errors, gt=0.0, hint="稳态窗口终点 [s]")
    sample_dt = _req_num(sim, "simulation", "sample_period_s", errors, gt=0.0, hint="录波采样间隔 [s]")
    rtol = _req_num(sim, "simulation", "rtol", errors, ge=1e-9, le=1e-2, hint="求解器相对容差")
    max_step = _req_num(sim, "simulation", "max_step_s", errors, gt=0.0, hint="求解器最大步长 [s]")

    if sw_start is not None and sw_stop is not None and sw_start >= sw_stop:
        errors.append(
            f"simulation.steady_window_start_s ({sw_start:g}) 必须严格小于 steady_window_stop_s ({sw_stop:g})"
        )
    if sw_stop is not None and t_stop is not None and sw_stop > t_stop + 1e-12:
        errors.append(
            f"simulation.steady_window_stop_s ({sw_stop:g}) 不能超过 t_stop_s ({t_stop:g})"
        )
    if softstart is not None and t_stop is not None and softstart >= t_stop:
        warnings.append(
            f"dsp_peripherals.softstart_time_s ({softstart:g} s) >= simulation.t_stop_s ({t_stop:g} s)，"
            "仿真结束时仍未完成软启动"
        )
    if load_step_t is not None and sw_start is not None and sw_stop is not None:
        if sw_start <= load_step_t < sw_stop:
            warnings.append(
                f"plant.load_step_t_s ({load_step_t:g} s) 落在稳态统计窗口 "
                f"[{sw_start:g}, {sw_stop:g}] 内，稳态峰峰值指标会包含负载阶跃瞬态"
            )
    if f_sw_hz is not None:
        t_sw = 1.0 / f_sw_hz
        if sample_dt is not None and sample_dt > 0.25 * t_sw:
            warnings.append(
                f"simulation.sample_period_s ({sample_dt:g} s) > 0.25/f_sw_hz ({0.25 * t_sw:g} s)，"
                "单周期波形纹波采样较稀疏"
            )
        if max_step is not None and max_step > 0.5 * t_sw:
            warnings.append(
                f"simulation.max_step_s ({max_step:g} s) > 0.5/f_sw_hz ({0.5 * t_sw:g} s)，建议设 <= 0.2*T_sw"
            )
    if rtol is not None and (rtol < 1e-7 or rtol > 1e-4):
        warnings.append(f"simulation.rtol = {rtol:g}（推荐区间为 1e-6 ~ 1e-5）")

    # 4. fra.*
    fra = cfg.get("fra")
    if fra is not None:
        if not isinstance(fra, dict):
            errors.append("fra 节点若提供则必须是 JSON 对象")
            fra = {}
        fra_enabled = bool(fra.get("enabled", False))
        strict_fra = bool(check_fra or fra_enabled)

        fra_mode = fra.get("mode", "complete_loop")
        if fra_mode not in ("complete_loop", "plant"):
            errors.append(f"fra.mode = {fra_mode!r} 无效：仅支持 'complete_loop' 或 'plant'")

        f_start = _req_num(fra, "fra", "f_start_hz", errors, gt=0.0, hint="扫频起始频率 [Hz]") if (strict_fra or "f_start_hz" in fra) else None
        f_stop = _req_num(fra, "fra", "f_stop_hz", errors, gt=0.0, hint="扫频终止频率 [Hz]") if (strict_fra or "f_stop_hz" in fra) else None

        if f_start is not None and f_stop is not None and f_start >= f_stop:
            errors.append(f"fra.f_start_hz ({f_start:g} Hz) 必须严格小于 fra.f_stop_hz ({f_stop:g} Hz)")
        if f_stop is not None and f_sw_hz is not None and f_stop >= 0.5 * f_sw_hz:
            errors.append(
                f"fra.f_stop_hz ({f_stop:g} Hz) 必须严格小于奈奎斯特频率 f_sw_hz/2 ({0.5 * f_sw_hz:g} Hz)"
            )

        if strict_fra or "points" in fra:
            pts = fra.get("points")
            if not _is_int(pts):
                errors.append(f"fra.points 必须是整数，当前为 {pts!r}")
            elif pts < 5 or pts > 5000:
                errors.append(f"fra.points = {pts} 超出范围：要求整数 [5, 5000]（默认推荐 240）")
            elif pts < 60:
                warnings.append(f"fra.points = {pts} 偏少，高频区易出现相位步长告警；推荐 >= 200（默认 240）")

        if strict_fra or "amp" in fra:
            amp = _req_num(fra, "fra", "amp", errors, gt=0.0, le=0.25, hint="占空比扰动幅值 [pu]")
            if amp is not None and amp > 0.1:
                warnings.append(f"fra.amp = {amp:g} 偏大，易触发 PWM 限幅或大信号非线性（推荐 0.005~0.05）")

        for cyc_key, max_cyc in (("settle_cycles", 200), ("meas_cycles", 500)):
            if strict_fra or cyc_key in fra:
                cval = fra.get(cyc_key)
                if not _is_int(cval) or cval < 1 or cval > max_cyc:
                    errors.append(f"fra.{cyc_key} = {cval!r} 超出范围：要求整数 [1, {max_cyc}]")

        if strict_fra or "warm_t_stop_s" in fra:
            warm_t = _req_num(fra, "fra", "warm_t_stop_s", errors, gt=0.0, hint="热启动稳态快照时间 [s]")
            if warm_t is not None and softstart is not None and warm_t <= softstart:
                warnings.append(
                    f"fra.warm_t_stop_s ({warm_t:g} s) <= softstart_time_s ({softstart:g} s)，"
                    "热启动快照未进入稳态"
                )
            if warm_t is not None and load_step_t is not None and abs(warm_t - load_step_t) < 0.2e-3:
                warnings.append(
                    f"fra.warm_t_stop_s ({warm_t:g} s) 过于接近 load_step_t_s ({load_step_t:g} s)，"
                    "可能采集到负载跳变瞬态快照"
                )

        if "controller_kind" in fra:
            ckind = fra["controller_kind"]
            if ckind not in CONTROLLER_KINDS:
                errors.append(
                    f"fra.controller_kind = {ckind!r} 无效：支持 {', '.join(sorted(CONTROLLER_KINDS))}"
                )

        if "target_fc_hz" in fra:
            tfc = _req_num(fra, "fra", "target_fc_hz", errors, gt=0.0, hint="目标穿越频率 [Hz]")
            if tfc is not None and f_sw_hz is not None:
                if tfc >= 0.5 * f_sw_hz:
                    errors.append(
                        f"fra.target_fc_hz ({tfc:g} Hz) 必须小于奈奎斯特频率 f_sw_hz/2 ({0.5 * f_sw_hz:g} Hz)"
                    )
                elif tfc > 0.15 * f_sw_hz:
                    warnings.append(
                        f"fra.target_fc_hz ({tfc:g} Hz) > 0.15*f_sw_hz ({0.15 * f_sw_hz:g} Hz)，"
                        "数字控制延时可能限制可实现的相位裕度"
                    )

        if "target_pm_deg" in fra:
            _req_num(fra, "fra", "target_pm_deg", errors, ge=15.0, le=85.0, hint="目标相位裕度 [deg]")

    # 5. Cross-check Step 2 header USER_CTRL_FS_HZ
    if controller_h_path is not None and controller_h_path.is_file() and f_sw_hz is not None:
        hdr_text = controller_h_path.read_text(encoding="utf-8", errors="replace")
        m = _FS_RE.search(hdr_text)
        if m is None:
            errors.append(f"{controller_h_path.name} 缺少 `#define USER_CTRL_FS_HZ <频率>` 定义")
        else:
            ctrl_fs = float(m.group(1))
            if abs(ctrl_fs - f_sw_hz) / f_sw_hz > 1e-4:
                errors.append(
                    f"Step 2 {controller_h_path.name} 中 USER_CTRL_FS_HZ ({ctrl_fs:g} Hz) 与 "
                    f"Step 1 dsp_peripherals.f_sw_hz ({f_sw_hz:g} Hz) 不一致"
                )

    return errors, warnings


def validate_project_config(
    target: Path,
    *,
    check_fra: bool = False,
) -> tuple[list[str], list[str]]:
    """Validate a project directory or 01_sim_config.json path."""
    p = Path(target).expanduser().resolve()
    if p.is_dir():
        cfg_path = p / "01_sim_config.json"
        ctrl_h = p / "02_user_controller.h"
    else:
        cfg_path = p
        ctrl_h = p.parent / "02_user_controller.h"

    if not cfg_path.is_file():
        return ([f"未找到配置文件：{cfg_path}"], [])

    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return ([f"无法解析 JSON 文件 {cfg_path}: {exc}"], [])

    return validate_config_dict(
        cfg,
        check_fra=check_fra,
        controller_h_path=ctrl_h if ctrl_h.is_file() else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate SIM_YS user_config 01_sim_config.json & 02_user_controller.h."
    )
    parser.add_argument(
        "target",
        type=Path,
        help="Path to project directory (containing 01_sim_config.json) or directly to 01_sim_config.json.",
    )
    parser.add_argument(
        "--fra",
        action="store_true",
        help="Strictly validate fra.* fields even if fra.enabled is false.",
    )
    args = parser.parse_args(argv)

    errors, warnings = validate_project_config(args.target, check_fra=args.fra)
    for w in warnings:
        print(f"[WARNING] {w}", file=sys.stderr)
    for e in errors:
        print(f"[ERROR] {e}", file=sys.stderr)

    if errors:
        print(f"配置校验失败：共 {len(errors)} 项错误，{len(warnings)} 项告警。", file=sys.stderr)
        return 2

    print(f"配置校验通过：{args.target}（0 项错误，{len(warnings)} 项告警）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
