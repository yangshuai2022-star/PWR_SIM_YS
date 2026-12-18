#!/usr/bin/env python3
"""Guided per-topology parameter schema, SI unit parser, deterministic compiler, and confirmation card."""

from __future__ import annotations

import copy
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True)
class ParamSpec:
    key: str
    tier: str  # "core" | "topology" | "optional"
    unit: str
    kind: str  # "float" | "choice"
    label_zh: str
    label_en: str
    default_hint: str
    prompt_question: str
    aliases: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()
    group: str = ""


RECTIFIER_CHOICES = ("full_bridge_diode", "center_tapped_diode", "sync_rect")

_COMMON_LOAD_SPECS = (
    ParamSpec(
        key="iout_a",
        tier="core",
        unit="A",
        kind="float",
        label_zh="额定输出电流 Iout",
        label_en="Nominal output current",
        default_hint="From template Rload",
        prompt_question="额定输出电流是多少 (如 10A 或 4A)? 也可改填 pout_w 或 r_load_ohm",
        group="load",
    ),
    ParamSpec(
        key="pout_w",
        tier="core",
        unit="W",
        kind="float",
        label_zh="额定输出功率 Pout",
        label_en="Nominal output power",
        default_hint="From template Rload",
        prompt_question="额定输出功率是多少 (如 300W)? 也可改填 iout_a 或 r_load_ohm",
        group="load",
    ),
    ParamSpec(
        key="r_load_ohm",
        tier="optional",
        unit="ohm",
        kind="float",
        label_zh="等效负载电阻 Rload",
        label_en="Load resistance",
        default_hint="Template Rload",
        prompt_question="若已知等效纯阻负载，阻值是多少 (如 2ohm)?",
        group="load",
    ),
)

_XFMR_SPECS = (
    ParamSpec(
        key="np_turns",
        tier="topology",
        unit="turns",
        kind="float",
        label_zh="变压器原边匝数 Np",
        label_en="Transformer primary turns",
        default_hint="Derived from turns_ratio",
        prompt_question="变压器原边匝数 Np 是多少 (如 16)? 请与 ns_turns 成对提供，或直接提供 turns_ratio",
        group="turns",
    ),
    ParamSpec(
        key="ns_turns",
        tier="topology",
        unit="turns",
        kind="float",
        label_zh="变压器副边匝数 Ns",
        label_en="Transformer secondary turns",
        default_hint="Derived from turns_ratio",
        prompt_question="变压器副边匝数 Ns 是多少 (如 1，中心抽头指单边半绕组匝数)?",
        group="turns",
    ),
    ParamSpec(
        key="turns_ratio",
        tier="topology",
        unit="1",
        kind="float",
        label_zh="变压器匝比 Ns/Np",
        label_en="Transformer turns ratio (Ns/Np)",
        default_hint="Template T1.ratio",
        prompt_question="若直接按匝比 Ns/Np 给定，数值是多少 (如 0.0625 或 0.125)?",
        aliases=("ratio",),
        group="turns",
    ),
)

_RECTIFIER_SPEC = ParamSpec(
    key="rectifier_type",
    tier="topology",
    unit="mode",
    kind="choice",
    choices=RECTIFIER_CHOICES,
    label_zh="次级整流方式",
    label_en="Secondary rectification mode",
    default_hint="full_bridge_diode",
    prompt_question="次级采用哪种整流方式: full_bridge_diode (全桥二极管) / center_tapped_diode (中心抽头) / sync_rect (同步整流)?",
)

_SIM_RESOLUTION_SPECS = (
    ParamSpec("sample_period_s", "optional", "s", "float", "WFS 录波采样间隔", "Waveform sample period", "500 ns", "需要多高录波时间分辨率 (如 1ns / 100ps / 50ns)?"),
    ParamSpec("max_step_s", "optional", "s", "float", "求解器最大时间步长", "Max ODE time step", "auto", "求解器允许的最大连续时间步长 (如 1ns / 10ns)?"),
    ParamSpec("record_solver_steps", "optional", "bool", "choice", "是否记录求解器每步接受点", "Record every accepted solver step", "false", "是否开启 record_solver_steps (true/false)?", choices=("true", "false")),
)

TOPOLOGY_PARAM_SCHEMAS: dict[str, tuple[ParamSpec, ...]] = {
    "buck": (
        ParamSpec("vin_v", "core", "V", "float", "输入母线电压 Vin", "Input DC voltage", "48 V", "输入直流母线电压 Vin 是多少 (如 24V / 48V)?"),
        ParamSpec("vout_v", "core", "V", "float", "目标输出电压 Vout", "Target output voltage", "12 V", "目标输出电压 Vout 是多少 (必须小于 Vin)?"),
        _COMMON_LOAD_SPECS[0],
        _COMMON_LOAD_SPECS[1],
        _COMMON_LOAD_SPECS[2],
        ParamSpec("fsw_hz", "core", "Hz", "float", "开关频率 fsw", "Switching frequency", "100 kHz", "开关频率 fsw 是多少 (如 100kHz / 200kHz)?"),
        ParamSpec("l_h", "topology", "H", "float", "滤波电感 Lf", "Filter inductor", "22 uH", "主功率滤波电感 Lf 感值是多少 (如 10uH / 22uH)?"),
        ParamSpec("c_f", "topology", "F", "float", "输出电容 Cout", "Output capacitor", "220 uF", "输出电容 Cout 容值是多少 (如 220uF)?"),
        ParamSpec("deadtime_ns", "topology", "ns", "float", "上下管死区时间", "Complementary deadtime", "50 ns", "互补驱动死区时间是多少 (如 50ns / 60ns)?"),
        ParamSpec("r_l_ohm", "optional", "ohm", "float", "电感串联电阻 DCR", "Inductor DCR", "20 mohm", "电感直流电阻 DCR 是多少 (如 15mohm)?"),
        ParamSpec("esr_ohm", "optional", "ohm", "float", "输出电容 ESR", "Output capacitor ESR", "25 mohm", "输出电容等效串联电阻 ESR 是多少?"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "50e-9 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP PWM 时钟", "DSP PWM clock", "200 MHz", "DSP 定时器时钟频率是多少 (默认 200MHz)?"),
        ParamSpec("kp", "optional", "duty/V", "float", "电压环比例 Kp", "Voltage PI Kp", "auto-scaled", "是否指定电压环 Kp? 留空将按 Vin 自动缩放"),
        ParamSpec("ki", "optional", "duty/(V*s)", "float", "电压环积分 Ki", "Voltage PI Ki", "auto-scaled", "是否指定电压环 Ki? 留空将按 Vin 自动缩放"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真总时长", "Simulation duration", "0.6 ms", "仿真时长是多少 (如 0.6ms / 2ms)?"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "buck_pcmc": (
        ParamSpec("vin_v", "core", "V", "float", "输入母线电压 Vin", "Input DC voltage", "48 V", "输入直流母线电压 Vin 是多少 (如 24V / 48V)?"),
        ParamSpec("vout_v", "core", "V", "float", "目标输出电压 Vout", "Target output voltage", "12 V", "目标输出电压 Vout 是多少 (必须小于 Vin)?"),
        _COMMON_LOAD_SPECS[0],
        _COMMON_LOAD_SPECS[1],
        _COMMON_LOAD_SPECS[2],
        ParamSpec("fsw_hz", "core", "Hz", "float", "开关频率 fsw", "Switching frequency", "100 kHz", "开关频率 fsw 是多少 (如 100kHz / 200kHz)?"),
        ParamSpec("l_h", "topology", "H", "float", "滤波电感 Lf", "Filter inductor", "22 uH", "主功率滤波电感 Lf 感值是多少 (如 10uH / 22uH)?"),
        ParamSpec("c_f", "topology", "F", "float", "输出电容 Cout", "Output capacitor", "220 uF", "输出电容 Cout 容值是多少 (如 220uF)?"),
        ParamSpec("deadtime_ns", "topology", "ns", "float", "上下管死区时间", "Complementary deadtime", "50 ns", "互补驱动死区时间是多少 (如 50ns)?"),
        ParamSpec("sense_gain_v_per_a", "topology", "V/A", "float", "电流采样增益 Rsense*G", "Current sense gain", "0.2 V/A", "电流采样等效增益 (V/A, 默认 0.2 V/A)?"),
        ParamSpec("slope_v_per_s", "optional", "V/s", "float", "斜坡补偿斜率", "Slope compensation ramp", "auto (>=0.65*m2)", "斜坡补偿斜率 (V/s, 留空自动按 0.65*m2 计算)?"),
        ParamSpec("ocp_limit_a", "optional", "A", "float", "硬件 OST 过流阈值", "Hardware OST OCP limit", "auto (2.5*Iout)", "硬件比较器 OST 锁存过流阈值 (A)?"),
        ParamSpec("r_l_ohm", "optional", "ohm", "float", "电感 DCR", "Inductor DCR", "20 mohm", "电感直流电阻 DCR 是多少?"),
        ParamSpec("esr_ohm", "optional", "ohm", "float", "输出电容 ESR", "Output capacitor ESR", "25 mohm", "输出电容 ESR 是多少?"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "50e-9 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP PWM 时钟", "DSP PWM clock", "200 MHz", "DSP 定时器时钟频率 (默认 200MHz)?"),
        ParamSpec("kp", "optional", "V/V", "float", "外环比例 Kp", "Outer voltage PI Kp", "0.25", "PCMC 外环比例 Kp"),
        ParamSpec("ki", "optional", "V/(V*s)", "float", "外环积分 Ki", "Outer voltage PI Ki", "180.0", "PCMC 外环积分 Ki"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真总时长", "Simulation duration", "0.8 ms", "仿真时长是多少 (如 0.8ms / 2ms)?"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "boost": (
        ParamSpec("vin_v", "core", "V", "float", "输入电压 Vin", "Input DC voltage", "12 V", "输入电压 Vin 是多少 (如 12V / 24V)?"),
        ParamSpec("vout_v", "core", "V", "float", "目标输出电压 Vout", "Target output voltage", "24 V", "目标升压输出电压 Vout 是多少 (必须大于 Vin)?"),
        _COMMON_LOAD_SPECS[0],
        _COMMON_LOAD_SPECS[1],
        _COMMON_LOAD_SPECS[2],
        ParamSpec("fsw_hz", "core", "Hz", "float", "开关频率 fsw", "Switching frequency", "100 kHz", "开关频率 fsw 是多少 (如 100kHz / 150kHz)?"),
        ParamSpec("l_h", "topology", "H", "float", "升压电感 Lb", "Boost inductor", "100 uH", "升压电感 Lb 感值是多少 (如 100uH)?"),
        ParamSpec("c_f", "topology", "F", "float", "输出电容 Cout", "Output capacitor", "100 uF", "输出滤波电容 Cout 容值是多少 (如 100uF)?"),
        ParamSpec("vf_v", "topology", "V", "float", "续流二极管正向压降 Vf", "Freewheeling diode drop", "0.4 V", "续流二极管压降 Vf 是多少 (如 0.4V 肖特基 / 0.8V 快恢复)?"),
        ParamSpec("r_l_ohm", "optional", "ohm", "float", "电感 DCR", "Inductor DCR", "40 mohm", "升压电感串联电阻是多少?"),
        ParamSpec("esr_ohm", "optional", "ohm", "float", "输出电容 ESR", "Output capacitor ESR", "25 mohm", "输出电容 ESR 是多少?"),
        ParamSpec("deadtime_ns", "optional", "ns", "float", "死区时间 (非同步默认 0)", "Deadtime", "0 ns", "非同步 Boost 默认 0 ns"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "0 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP PWM 时钟", "DSP PWM clock", "200 MHz", "DSP 时钟频率 (默认 200MHz)"),
        ParamSpec("kp", "optional", "duty/V", "float", "电压环 Kp", "Voltage PI Kp", "auto-scaled", "电压环 Kp"),
        ParamSpec("ki", "optional", "duty/(V*s)", "float", "电压环 Ki", "Voltage PI Ki", "auto-scaled", "电压环 Ki"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "0.6 ms", "仿真时长"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "llc": (
        ParamSpec("vin_v", "core", "V", "float", "原边母线电压 Vin", "Primary DC bus voltage", "48 V", "LLC 原边母线电压 Vin 是多少 (如 48V 或 400V)?"),
        ParamSpec("vout_v", "core", "V", "float", "目标输出电压 Vout", "Nominal output voltage", "23 V", "预期输出电压 Vout 是多少 (开环用于计算负载与初始预充)?"),
        _COMMON_LOAD_SPECS[1],
        _COMMON_LOAD_SPECS[0],
        _COMMON_LOAD_SPECS[2],
        ParamSpec("fsw_hz", "core", "Hz", "float", "中心开关频率 fsw", "Nominal switching frequency", "100 kHz", "LLC 工作中心频率 fsw 是多少 (如 100kHz)?"),
        ParamSpec("lr_h", "topology", "H", "float", "谐振电感 Lr", "Resonant inductance Lr", "15 uH", "谐振电感 Lr 感值是多少 (如 15uH / 25uH)?", aliases=("l_h",)),
        ParamSpec("cr_f", "topology", "F", "float", "谐振电容 Cr", "Resonant capacitance Cr", "169 nF", "谐振电容 Cr 容值是多少 (如 169nF / 100nF)?"),
        ParamSpec("lm_h", "topology", "H", "float", "变压器励磁电感 Lm", "Magnetizing inductance Lm", "90 uH", "变压器励磁电感 Lm 是多少 (通常为 Lr 的 4~8 倍，如 90uH)?", aliases=("l_mag_h",)),
        *_XFMR_SPECS,
        _RECTIFIER_SPEC,
        ParamSpec("c_f", "topology", "F", "float", "输出电容 Cout", "Output capacitor", "47 uF", "次级输出电容 Cout 容值是多少 (如 47uF / 470uF)?"),
        ParamSpec("deadtime_ns", "topology", "ns", "float", "原边半桥死区时间", "Primary bridge deadtime", "100 ns", "原边开关死区时间是多少 (ZVS 常见 100ns~200ns)?"),
        ParamSpec("vf_v", "optional", "V", "float", "整流二极管压降 Vf", "Rectifier diode Vf", "0.4 V", "二极管正向压降 Vf 是多少 (默认 0.4V)?"),
        ParamSpec("sr_rdson_ohm", "optional", "ohm", "float", "同步整流 Rds(on)", "Sync rectifier Rds(on)", "2 mohm", "若选 sync_rect，单管导通电阻 Rds(on) 是多少 (如 2mohm)?"),
        ParamSpec("r_l_ohm", "optional", "ohm", "float", "谐振电感串联电阻", "Lr series resistance", "50 mohm", "谐振支路等效电阻是多少?"),
        ParamSpec("esr_ohm", "optional", "ohm", "float", "输出电容 ESR", "Cout ESR", "25 mohm", "输出电容 ESR 是多少?"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "100e-9 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP PFM 时钟", "DSP PFM clock", "200 MHz", "DSP 时钟频率 (默认 200MHz)"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "1 ms", "仿真时长 (如 1ms / 2ms)"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "psfb": (
        ParamSpec("vin_v", "core", "V", "float", "原边母线电压 Vin", "Primary DC bus voltage", "400 V", "PSFB 原边高压母线 Vin 是多少 (如 380V / 400V)?"),
        ParamSpec("vout_v", "core", "V", "float", "目标输出电压 Vout", "Target output voltage", "12 V", "PSFB 副边目标输出电压 Vout 是多少 (如 12V / 14V)?"),
        _COMMON_LOAD_SPECS[1],
        _COMMON_LOAD_SPECS[0],
        _COMMON_LOAD_SPECS[2],
        ParamSpec("fsw_hz", "core", "Hz", "float", "开关频率 fsw", "Switching frequency", "100 kHz", "PSFB 开关频率 fsw 是多少 (如 100kHz / 120kHz)?"),
        *_XFMR_SPECS,
        ParamSpec("l_shim_h", "topology", "H", "float", "原边移相/谐振电感 Lshim", "Primary shim/leakage inductance", "2 uH", "原边串联谐振/漏感 Lshim 是多少 (如 2uH)?", aliases=("lr_h",)),
        ParamSpec("lm_h", "topology", "H", "float", "变压器励磁电感 Lm", "Magnetizing inductance Lm", "1 mH", "变压器励磁电感 Lm 是多少 (如 1mH)?", aliases=("l_mag_h",)),
        _RECTIFIER_SPEC,
        ParamSpec("l_h", "topology", "H", "float", "副边输出滤波电感 Lout", "Output filter inductor Lout", "20 uH", "副边输出滤波电感 Lout 是多少 (如 20uH)?"),
        ParamSpec("c_f", "topology", "F", "float", "副边输出电容 Cout", "Output capacitor Cout", "2200 uF", "副边输出滤波电容 Cout 是多少 (如 2200uF)?"),
        ParamSpec("deadtime_ns", "topology", "ns", "float", "超前/滞后臂死区时间", "Bridge leg deadtime", "100 ns", "原边桥臂死区时间是多少 (如 80ns / 100ns)?"),
        ParamSpec("vf_v", "optional", "V", "float", "整流二极管压降 Vf", "Rectifier diode Vf", "0.05 V", "副边二极管压降 Vf 是多少?"),
        ParamSpec("sr_rdson_ohm", "optional", "ohm", "float", "同步整流 Rds(on)", "Sync rectifier Rds(on)", "1 mohm", "若选 sync_rect，单臂 Rds(on) 是多少 (如 1mohm)?"),
        ParamSpec("r_l_ohm", "optional", "ohm", "float", "输出电感 DCR", "Output inductor DCR", "2 mohm", "输出电感直流电阻是多少?"),
        ParamSpec("esr_ohm", "optional", "ohm", "float", "输出电容 ESR", "Cout ESR", "3 mohm", "输出电容 ESR 是多少?"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "100e-9 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP 移相时钟", "DSP PS clock", "200 MHz", "DSP 时钟频率 (默认 200MHz)"),
        ParamSpec("kp", "optional", "phase/V", "float", "移相环路 Kp", "Phase-shift PI Kp", "0.025", "移相电压环 Kp"),
        ParamSpec("ki", "optional", "phase/(V*s)", "float", "移相环路 Ki", "Phase-shift PI Ki", "7.0", "移相电压环 Ki"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "0.6 ms", "仿真时长"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "dab": (
        ParamSpec("vin_v", "core", "V", "float", "原边直流电压 Vin", "Primary DC voltage", "24 V", "DAB 原边直流端口电压 Vin 是多少 (如 24V / 48V)?"),
        ParamSpec("vout_v", "core", "V", "float", "副边预期电压 Vout", "Secondary DC voltage", "22.8 V", "DAB 副边输出端口预期电压 Vout 是多少?"),
        _COMMON_LOAD_SPECS[1],
        _COMMON_LOAD_SPECS[0],
        _COMMON_LOAD_SPECS[2],
        ParamSpec("fsw_hz", "core", "Hz", "float", "开关频率 fsw", "Switching frequency", "100 kHz", "DAB 开关频率 fsw 是多少 (如 100kHz / 150kHz)?"),
        ParamSpec("l_lk_h", "topology", "H", "float", "能量传输电感/漏感 Llk", "Transfer / leakage inductance", "10 uH", "DAB 原边能量传输电感 Llk 是多少 (如 10uH / 12uH)?", aliases=("l_h", "lr_h")),
        ParamSpec("lm_h", "topology", "H", "float", "变压器励磁电感 Lm", "Magnetizing inductance Lm", "250 uH", "变压器励磁电感 Lm 是多少 (如 250uH)?", aliases=("l_mag_h",)),
        *_XFMR_SPECS,
        ParamSpec("phase_shift_deg", "topology", "deg", "float", "原副边单移相角 φ", "SPS phase-shift angle", "36 deg", "原副边移相角 φ 是多少度 (如 30deg / 36deg)?"),
        ParamSpec("c_f", "topology", "F", "float", "输出电容 Cout", "Output capacitor Cout", "100 uF", "副边输出电容 Cout 是多少 (如 100uF)?"),
        ParamSpec("deadtime_ns", "topology", "ns", "float", "桥臂死区时间", "Bridge deadtime", "100 ns", "桥臂死区时间是多少 (如 80ns / 100ns)?"),
        ParamSpec("r_l_ohm", "optional", "ohm", "float", "传输电感电阻", "Llk series resistance", "35 mohm", "传输电感等效串联电阻是多少?"),
        ParamSpec("esr_ohm", "optional", "ohm", "float", "输出电容 ESR", "Cout ESR", "20 mohm", "输出电容 ESR 是多少?"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "100e-9 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP 移相时钟", "DSP PS clock", "200 MHz", "DSP 时钟频率 (默认 200MHz)"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "1 ms", "仿真时长"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "inverter3ph": (
        ParamSpec("vin_v", "core", "V", "float", "直流母线电压 Vdc", "DC bus voltage", "200 V", "三相逆变器直流母线电压 Vdc 是多少?"),
        ParamSpec("fsw_hz", "core", "Hz", "float", "PWM 载波频率 fsw", "PWM carrier frequency", "100 kHz", "三相逆变器 PWM 开关频率是多少?"),
        ParamSpec("deadtime_ns", "topology", "ns", "float", "桥臂死区时间", "Leg deadtime", "50 ns", "半桥死区时间是多少?"),
        ParamSpec("deadtime_s", "optional", "s", "float", "死区时间 (秒)", "Deadtime in seconds", "50e-9 s", "以秒为单位的死区时间"),
        ParamSpec("clock_hz", "optional", "Hz", "float", "DSP PWM 时钟", "DSP clock", "200 MHz", "DSP 定时器时钟频率"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "0.5 ms", "仿真时长"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "rectifier3ph": (
        ParamSpec("vin_v", "core", "V", "float", "相电压峰值 Vpeak", "Phase peak voltage", "325 V", "三相交流相电压峰值 Vpeak 是多少 (230Vrms 对应 325V)?"),
        ParamSpec("r_load_ohm", "topology", "ohm", "float", "直流负载电阻", "DC load resistance", "300 ohm", "直流侧负载电阻是多少?"),
        ParamSpec("c_f", "topology", "F", "float", "直流支撑电容", "DC link capacitor", "1 mF", "直流侧支撑电容是多少?"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "20 ms", "仿真时长 (50Hz 一工频周期为 20ms)"),
        *_SIM_RESOLUTION_SPECS,
    ),
    "thermal_rc": (
        ParamSpec("p_loss_w", "core", "W", "float", "器件总功耗 Ploss", "Power dissipation", "10 W", "半导体器件发热功耗 Ploss 是多少 (如 10W)?"),
        ParamSpec("t_amb_c", "core", "degC", "float", "环境温度 Tamb", "Ambient temperature", "25 degC", "环境/散热器参考温度是多少 (如 25degC)?"),
        ParamSpec("rth_jc", "topology", "K/W", "float", "结到壳热阻 Rth_jc", "Junction-to-case thermal resistance", "1.0 K/W", "结到壳热阻 Rth_jc 是多少 (K/W)?"),
        ParamSpec("rth_ca", "topology", "K/W", "float", "壳到环境热阻 Rth_ca", "Case-to-ambient thermal resistance", "1.0 K/W", "壳到环境热阻 Rth_ca 是多少 (K/W)?"),
        ParamSpec("cth_jc", "optional", "J/K", "float", "结热容 Cth_jc", "Junction thermal capacitance", "0.01 J/K", "结热容 Cth_jc 是多少 (J/K)?"),
        ParamSpec("cth_ca", "optional", "J/K", "float", "壳热容 Cth_ca", "Case thermal capacitance", "0.02 J/K", "壳热容 Cth_ca 是多少 (J/K)?"),
        ParamSpec("t_stop_s", "optional", "s", "float", "仿真时长", "Simulation duration", "0.3 s", "热瞬态仿真时长是多少?"),
        *_SIM_RESOLUTION_SPECS,
    ),
}

_SI_PREFIXES: dict[str, float] = {
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
}

_UNIT_TOKENS = (
    "degc",
    "ohm",
    "ohms",
    "turns",
    "turn",
    "deg",
    "k/w",
    "j/k",
    "hz",
    "ω",
    "s",
    "h",
    "f",
    "v",
    "a",
    "w",
    "c",
)

_NUM_SUFFIX_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*?)\s*$")


def _strip_known_unit(suffix: str, canonical_unit: str) -> tuple[str, float]:
    """Return remaining SI-prefix string and optional scale multiplier from unit token."""
    if not suffix:
        return "", 1.0
    lower = suffix.lower()
    # Direct exact unit match (no SI prefix)
    if lower in _UNIT_TOKENS:
        return "", 1.0
    # Check if suffix ends with a known unit after a 1-char SI prefix
    for unit in _UNIT_TOKENS:
        if lower.endswith(unit):
            prefix = suffix[: len(suffix) - len(unit)].strip()
            if not prefix:
                return "", 1.0
            if prefix in _SI_PREFIXES:
                return prefix, 1.0
    # Special case: canonical_unit is "ns", user wrote bare number or "us"/"ns"/"s"
    if len(suffix) == 1 and suffix in _SI_PREFIXES:
        return suffix, 1.0
    raise ValueError(f"Unrecognized unit suffix {suffix!r} (expected {canonical_unit})")


def parse_physical_value(raw: object, canonical_unit: str) -> float:
    """Parse float or SI-suffixed string (e.g. '200kHz', '10uH', '15mΩ', '60ns')."""
    if isinstance(raw, bool):
        raise ValueError(f"Boolean value {raw!r} is not valid for unit {canonical_unit}")
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"Non-finite value {raw!r} for unit {canonical_unit}")
        return val
    if not isinstance(raw, str):
        raise ValueError(f"Expected number or string for unit {canonical_unit}, got {type(raw).__name__}")
    match = _NUM_SUFFIX_RE.match(raw)
    if not match:
        raise ValueError(f"Cannot parse physical value {raw!r} (expected number + optional SI unit like {canonical_unit})")
    base = float(match.group(1))
    if not math.isfinite(base):
        raise ValueError(f"Non-finite value in {raw!r}")
    suffix = match.group(2)
    if not suffix:
        return base

    # Handle bare 'ms'/'us'/'ns' when canonical_unit == 'ns' vs 's'
    prefix, _ = _strip_known_unit(suffix, canonical_unit)
    mult = _SI_PREFIXES[prefix] if prefix else 1.0
    value = base * mult
    if canonical_unit == "ns":
        # If user supplied explicit unit like '60ns' or '0.06us', convert seconds -> ns
        lower = suffix.lower()
        if lower.endswith("s"):
            return value * 1e9
        if prefix:
            raise ValueError(f"Ambiguous prefix {suffix!r} for deadtime_ns; write '60ns' or bare '60'")
    return value


def _schema_index(kind: str) -> dict[str, ParamSpec]:
    if kind not in TOPOLOGY_PARAM_SCHEMAS:
        raise ValueError(f"Unknown topology {kind!r}. Available: {', '.join(sorted(TOPOLOGY_PARAM_SCHEMAS))}")
    return {spec.key: spec for spec in TOPOLOGY_PARAM_SCHEMAS[kind]}


def _alias_map(kind: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for spec in TOPOLOGY_PARAM_SCHEMAS[kind]:
        mapping[spec.key] = spec.key
        for alias in spec.aliases:
            mapping[alias] = spec.key
    return mapping


def describe_topology(kind: str) -> dict[str, Any]:
    """Return structured parameter guidance schema for one topology or all topologies."""
    if kind == "all":
        return {
            "schema": "sim_ys.topology_param_schema.v1",
            "topologies": {name: describe_topology(name) for name in sorted(TOPOLOGY_PARAM_SCHEMAS)},
        }
    specs = TOPOLOGY_PARAM_SCHEMAS.get(kind)
    if specs is None:
        raise ValueError(f"Unknown topology {kind!r}. Available: {', '.join(sorted(TOPOLOGY_PARAM_SCHEMAS))}")
    tiers: dict[str, list[dict[str, Any]]] = {"core": [], "topology": [], "optional": []}
    for spec in specs:
        entry: dict[str, Any] = {
            "key": spec.key,
            "unit": spec.unit,
            "kind": spec.kind,
            "label_zh": spec.label_zh,
            "label_en": spec.label_en,
            "default_hint": spec.default_hint,
            "prompt_question": spec.prompt_question,
        }
        if spec.aliases:
            entry["aliases"] = list(spec.aliases)
        if spec.choices:
            entry["choices"] = list(spec.choices)
        if spec.group:
            entry["group"] = spec.group
        tiers[spec.tier].append(entry)
    return {
        "schema": "sim_ys.topology_param_schema.v1",
        "topology": kind,
        "parameters": tiers,
    }


def parse_param_overrides(
    kind: str,
    set_items: list[str] | None = None,
    params_file: Path | None = None,
) -> dict[str, Any]:
    """Load, validate, and normalize parameter overrides from JSON and --set key=value items."""
    aliases = _alias_map(kind)
    spec_map = _schema_index(kind)
    merged: dict[str, Any] = {}

    def _ingest(raw_key: str, raw_val: Any) -> None:
        key_clean = raw_key.strip()
        if key_clean not in aliases:
            valid = ", ".join(spec_map.keys())
            raise ValueError(f"Unknown parameter {key_clean!r} for topology {kind!r}. Valid keys: {valid}")
        canon = aliases[key_clean]
        spec = spec_map[canon]
        if spec.kind == "choice":
            if isinstance(raw_val, bool) and spec.choices == ("true", "false"):
                sval = "true" if raw_val else "false"
            else:
                sval = str(raw_val).strip()
                if spec.choices == ("true", "false"):
                    sval = sval.lower()
            if sval not in spec.choices:
                raise ValueError(f"Invalid value {sval!r} for {canon}; expected one of: {', '.join(spec.choices)}")
            merged[canon] = sval
        else:
            merged[canon] = parse_physical_value(raw_val, spec.unit)

    if params_file is not None:
        try:
            loaded = json.loads(params_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot read --params file {params_file}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError(f"--params file {params_file} must contain a JSON object")
        for k, v in loaded.items():
            _ingest(str(k), v)

    for item in set_items or ():
        if "=" not in item:
            raise ValueError(f"Invalid --set argument {item!r}; expected KEY=VALUE")
        k, v = item.split("=", 1)
        _ingest(k, v)

    if "deadtime_ns" in merged and "deadtime_s" in merged:
        if abs(merged["deadtime_ns"] * 1e-9 - merged["deadtime_s"]) > 1e-12:
            raise ValueError("Conflicting deadtime_ns and deadtime_s provided; pass only one.")
    return merged


def _find_elem(netlist: dict[str, Any], name: str, etype: str | None = None) -> dict[str, Any]:
    elements = netlist.get("elements", [])
    for el in elements:
        if el.get("name") == name:
            return el
    if etype is not None:
        for el in elements:
            if el.get("type") == etype:
                return el
    raise ValueError(f"Required element {name!r} (type={etype}) not found in template netlist")


def _nice_span(min_span: float) -> float:
    targets = (5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0, 80.0, 100.0, 150.0, 200.0, 300.0, 500.0, 600.0, 800.0, 1000.0)
    for t in targets:
        if t >= min_span:
            return t
    return float(math.ceil(min_span / 100.0) * 100.0)


def _resolve_load(
    params: dict[str, Any],
    vout_v: float,
    default_r: float,
) -> tuple[float, str, str]:
    """Return (r_load_ohm, source_tag, formula_note)."""
    given = [k for k in ("r_load_ohm", "iout_a", "pout_w") if k in params]
    if not given:
        return float(default_r), "DEFAULT_ASSUMED", "template Rload"
    derived: dict[str, float] = {}
    if "r_load_ohm" in params:
        r = float(params["r_load_ohm"])
        if r <= 0:
            raise ValueError("r_load_ohm must be > 0")
        derived["r_load_ohm"] = r
    if "iout_a" in params:
        i = float(params["iout_a"])
        if i <= 0:
            raise ValueError("iout_a must be > 0")
        derived["iout_a"] = vout_v / i
    if "pout_w" in params:
        p = float(params["pout_w"])
        if p <= 0:
            raise ValueError("pout_w must be > 0")
        derived["pout_w"] = (vout_v * vout_v) / p
    vals = list(derived.values())
    if len(vals) > 1:
        lo, hi = min(vals), max(vals)
        if hi > 0 and (hi - lo) / hi > 0.01:
            raise ValueError(
                f"Contradictory load specs ({', '.join(given)}) imply Rload between {lo:.4g} and {hi:.4g} ohm"
            )
    if "r_load_ohm" in derived:
        return derived["r_load_ohm"], "USER_GIVEN", "direct r_load_ohm"
    if "iout_a" in derived:
        return derived["iout_a"], "COMPUTED", f"vout_v ({vout_v:g}) / iout_a ({params['iout_a']:g})"
    return derived["pout_w"], "COMPUTED", f"vout_v^2 / pout_w ({params['pout_w']:g})"


def _resolve_turns(params: dict[str, Any], default_ratio: float) -> tuple[float, str, str]:
    has_np = "np_turns" in params
    has_ns = "ns_turns" in params
    if has_np != has_ns:
        raise ValueError("Provide both np_turns and ns_turns, or set turns_ratio directly.")
    if has_np and has_ns:
        np_t = float(params["np_turns"])
        ns_t = float(params["ns_turns"])
        if np_t <= 0 or ns_t <= 0:
            raise ValueError("np_turns and ns_turns must both be > 0")
        computed = ns_t / np_t
        if "turns_ratio" in params:
            given = float(params["turns_ratio"])
            if abs(given - computed) / max(computed, 1e-12) > 0.01:
                raise ValueError(f"turns_ratio ({given:g}) disagrees with ns_turns/np_turns ({computed:g})")
        return computed, "COMPUTED", f"ns_turns ({ns_t:g}) / np_turns ({np_t:g})"
    if "turns_ratio" in params:
        ratio = float(params["turns_ratio"])
        if ratio <= 0:
            raise ValueError("turns_ratio must be > 0")
        return ratio, "USER_GIVEN", "direct turns_ratio"
    return float(default_ratio), "DEFAULT_ASSUMED", "template T1.ratio"


def _apply_dsp_timing(
    netlist: dict[str, Any],
    params: dict[str, Any],
    entries: list[dict[str, Any]],
    *,
    is_pfm: bool = False,
    split_ps_legs: bool = False,
) -> float:
    bindings = netlist["dsp_bindings"]
    mods = bindings["modulators"]
    mod = mods[0]

    clock_hz = float(params.get("clock_hz", bindings["clock_hz"]))
    if clock_hz <= 0:
        raise ValueError("clock_hz must be > 0")
    bindings["clock_hz"] = clock_hz
    entries.append({
        "param": "clock_hz",
        "target": "dsp_bindings.clock_hz",
        "value": clock_hz,
        "display": f"{clock_hz / 1e6:g} MHz",
        "unit": "Hz",
        "source": "USER_GIVEN" if "clock_hz" in params else "DEFAULT_ASSUMED",
        "formula": "direct input" if "clock_hz" in params else "template default",
    })

    count_mode = mod.get("count_mode", "up_down")
    divisor = 2.0 if count_mode == "up_down" else 1.0
    if is_pfm:
        cur_center = 0.5 * (float(mod["min_pwm_count"]) + float(mod["max_pwm_count"]))
        cur_fsw = float(bindings["clock_hz"]) / (divisor * cur_center)
    else:
        cur_fsw = float(bindings["clock_hz"]) / (divisor * float(mod["max_pwm_count"]))

    fsw_hz = float(params.get("fsw_hz", cur_fsw))
    if fsw_hz <= 0:
        raise ValueError("fsw_hz must be > 0")
    fsw_given = "fsw_hz" in params or "clock_hz" in params

    if is_pfm:
        center = int(round(clock_hz / (divisor * fsw_hz)))
        if center < 25:
            raise ValueError(f"fsw_hz={fsw_hz:g} Hz is too high for clock_hz={clock_hz:g} Hz (center count {center} < 25)")
        min_cnt = max(10, int(round(0.8 * center)))
        max_cnt = int(round(1.2 * center))
        for m in mods:
            m["min_pwm_count"] = min_cnt
            m["max_pwm_count"] = max_cnt
            m["init_pcmd"] = 0.5
        period_cnt = center
        entries.append({
            "param": "pfm_counts",
            "target": "dsp_bindings.modulators.0.[min,max]_pwm_count",
            "value": [min_cnt, max_cnt],
            "display": f"[{min_cnt}, {max_cnt}] (center {center})",
            "unit": "count",
            "source": "COMPUTED" if fsw_given else "DEFAULT_ASSUMED",
            "formula": f"round(clock_hz / ({divisor:g} * fsw_hz)) * [0.8, 1.2]",
        })
    else:
        prd_cnt = int(round(clock_hz / (divisor * fsw_hz)))
        if prd_cnt < 20:
            raise ValueError(f"fsw_hz={fsw_hz:g} Hz is too high for clock_hz={clock_hz:g} Hz (max_pwm_count={prd_cnt} < 20)")
        for m in mods:
            m["max_pwm_count"] = prd_cnt
        period_cnt = prd_cnt
        entries.append({
            "param": "max_pwm_count",
            "target": "dsp_bindings.modulators.0.max_pwm_count",
            "value": prd_cnt,
            "display": f"{prd_cnt} counts ({fsw_hz / 1e3:g} kHz)",
            "unit": "count",
            "source": "COMPUTED" if fsw_given else "DEFAULT_ASSUMED",
            "formula": f"round(clock_hz / ({divisor:g} * fsw_hz))",
        })

    # Ensure adequate waveform sampling resolution for higher switching frequencies
    sim = netlist.setdefault("simulation", {})
    req_dt = (1.0 / fsw_hz) / 20.0
    if float(sim.get("sample_period_s", req_dt)) > req_dt:
        sim["sample_period_s"] = float(f"{req_dt:.3e}")

    # Deadtime
    has_db = "deadtime_ns" in params or "deadtime_s" in params
    if has_db:
        db_s = float(params["deadtime_s"]) if "deadtime_s" in params else float(params["deadtime_ns"]) * 1e-9
        if db_s < 0:
            raise ValueError("Deadtime must be >= 0")
        db_counts = int(round(clock_hz * db_s))
        if db_counts >= period_cnt // 4:
            raise ValueError(
                f"Deadtime {db_s * 1e9:g} ns ({db_counts} counts) exceeds 25% of half-period ({period_cnt} counts)"
            )
        for m in mods:
            if split_ps_legs:
                m["red_counts_a"] = db_counts
                m["fed_counts_a"] = db_counts
                m["red_counts_b"] = db_counts
                m["fed_counts_b"] = db_counts
            else:
                m["red_counts"] = db_counts
                m["fed_counts"] = db_counts
        db_src = "COMPUTED"
        db_formula = "round(clock_hz * deadtime_s)"
    else:
        db_counts = int(mod.get("red_counts_a" if split_ps_legs else "red_counts", 0))
        db_src = "DEFAULT_ASSUMED"
        db_formula = "template default"
    entries.append({
        "param": "deadtime_counts",
        "target": "dsp_bindings.modulators.0.red_counts*" if split_ps_legs else "dsp_bindings.modulators.0.red_counts",
        "value": db_counts,
        "display": f"{db_counts} counts ({db_counts * 1e9 / clock_hz:g} ns)",
        "unit": "count",
        "source": db_src,
        "formula": db_formula,
    })
    return fsw_hz


def _apply_rectifier_mode(
    rect: dict[str, Any],
    params: dict[str, Any],
    entries: list[dict[str, Any]],
    warnings: list[str],
) -> float:
    mode = str(params.get("rectifier_type", "full_bridge_diode"))
    base_vf = float(rect.get("vf", 0.4))
    base_gon = float(rect.get("g_on", 50.0))

    if mode == "full_bridge_diode":
        vf = float(params.get("vf_v", base_vf))
        if vf < 0:
            raise ValueError("vf_v must be >= 0")
        rect["vf"] = vf
        src = "USER_GIVEN" if ("rectifier_type" in params or "vf_v" in params) else "DEFAULT_ASSUMED"
        entries.append({
            "param": "rectifier_type",
            "target": "elements.Rect",
            "value": mode,
            "display": f"full_bridge_diode (Vf={vf:g} V)",
            "unit": "mode",
            "source": src,
            "formula": "4-diode bridge",
        })
        return 2.0 * vf

    if mode == "center_tapped_diode":
        vf = float(params.get("vf_v", base_vf))
        if vf < 0:
            raise ValueError("vf_v must be >= 0")
        # diode_bridge conducts 2 diodes in series; halving vf & doubling g_on gives 1x diode drop
        rect["vf"] = round(0.5 * vf, 6)
        rect["g_on"] = round(2.0 * base_gon, 6)
        entries.append({
            "param": "rectifier_type",
            "target": "elements.Rect",
            "value": mode,
            "display": f"center_tapped_diode (1x Vf={vf:g} V eq.)",
            "unit": "mode",
            "source": "COMPUTED",
            "formula": "single-secondary 1-diode-drop equivalent (bridge vf=0.5*Vf, g_on=2*g_on)",
        })
        warnings.append(
            "center_tapped_diode is modeled as a single-secondary equivalent (1x diode drop, 1x R_on); "
            "ns_turns refers to one half-winding."
        )
        return vf

    # sync_rect
    if "sr_rdson_ohm" in params:
        rds = float(params["sr_rdson_ohm"])
        if rds <= 0:
            raise ValueError("sr_rdson_ohm must be > 0")
        gon = 1.0 / (2.0 * rds)
        formula = f"1 / (2 * sr_rdson_ohm={rds:g})"
    else:
        gon = 500.0
        formula = "ideal low-drop SR equivalent (g_on=500 S, vf=0.02 V)"
    rect["vf"] = 0.02
    rect["g_on"] = round(gon, 4)
    entries.append({
        "param": "rectifier_type",
        "target": "elements.Rect",
        "value": mode,
        "display": f"sync_rect (Vf=0.02 V, g_on={rect['g_on']:g} S)",
        "unit": "mode",
        "source": "COMPUTED",
        "formula": formula,
    })
    warnings.append(
        "sync_rect is modeled as low-drop synchronous conduction without separate SR gate deadtime or reverse-current blanking."
    )
    return 0.04


def _set_assertion_bounds(spec: dict[str, Any], vout_nom: float, tol_frac: float, min_p2p: float, p2p_frac: float) -> None:
    for item in spec.get("assertions", []):
        if item.get("metric") == "vout_mean" and item.get("op") == "between":
            item["min"] = round((1.0 - tol_frac) * vout_nom, 4)
            item["max"] = round((1.0 + tol_frac) * vout_nom, 4)
        elif item.get("metric") == "vout_p2p" and item.get("op") == "<=":
            item["limit"] = max(min_p2p, round(p2p_frac * vout_nom, 4))


def _sync_locked_hardware(spec: dict[str, Any], netlist: dict[str, Any]) -> None:
    locked = spec.get("locked_hardware")
    if not isinstance(locked, dict):
        return
    for path, meta in locked.items():
        if not isinstance(meta, dict):
            continue
        cur: Any = netlist
        ok = True
        for seg in path.split("."):
            if isinstance(cur, list) and seg.isdigit():
                idx = int(seg)
                if 0 <= idx < len(cur):
                    cur = cur[idx]
                else:
                    ok = False
                    break
            elif isinstance(cur, dict) and seg in cur:
                cur = cur[seg]
            else:
                ok = False
                break
        if ok and isinstance(cur, (int, float)) and not isinstance(cur, bool):
            meta["value"] = cur


def _ensure_tunable_bounds(spec: dict[str, Any], path: str, val: float) -> None:
    for item in spec.get("tunable_surface", []):
        if item.get("path") == path:
            lo = float(item.get("min", val))
            hi = float(item.get("max", val))
            if val < lo:
                item["min"] = float(f"{0.5 * val:.4g}")
            if val > hi:
                item["max"] = float(f"{2.0 * val:.4g}")


def _build_missing_guidance(kind: str, params: dict[str, Any]) -> list[dict[str, str]]:
    has_load = any(k in params for k in ("iout_a", "pout_w", "r_load_ohm"))
    has_turns_pair = "np_turns" in params and "ns_turns" in params
    has_ratio = "turns_ratio" in params
    missing: list[dict[str, str]] = []
    seen_groups: set[str] = set()
    for spec in TOPOLOGY_PARAM_SCHEMAS[kind]:
        if spec.tier not in ("core", "topology"):
            continue
        if spec.group == "load" and has_load:
            continue
        if spec.group == "turns" and (has_turns_pair or has_ratio):
            continue
        if spec.key in params:
            continue
        if spec.group in ("load", "turns") and spec.group in seen_groups:
            continue
        if spec.group:
            seen_groups.add(spec.group)
        missing.append({
            "key": spec.key,
            "tier": spec.tier,
            "unit": spec.unit,
            "label_zh": spec.label_zh,
            "default_hint": spec.default_hint,
            "prompt_question": spec.prompt_question,
        })
    return missing


def _apply_t_stop(netlist: dict[str, Any], spec: dict[str, Any], params: dict[str, Any]) -> None:
    if "t_stop_s" not in params:
        return
    t_stop = float(params["t_stop_s"])
    if t_stop <= 0:
        raise ValueError("t_stop_s must be > 0")
    netlist.setdefault("simulation", {})["t_stop_s"] = t_stop
    scenarios = spec.get("scenarios", [])
    if scenarios and isinstance(scenarios[0], dict):
        scenarios[0]["t_stop_s"] = t_stop
        steady = scenarios[0].get("steady_window_s")
        if isinstance(steady, list) and len(steady) == 2:
            if steady[1] > t_stop or steady[0] >= t_stop:
                scenarios[0]["steady_window_s"] = [round(0.67 * t_stop, 9), t_stop]


def _apply_sim_resolution(
    netlist: dict[str, Any],
    params: dict[str, Any],
    entries: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    sim = netlist.setdefault("simulation", {})
    if "sample_period_s" in params:
        dt = float(params["sample_period_s"])
        if dt <= 0:
            raise ValueError("sample_period_s must be > 0")
        sim["sample_period_s"] = dt
        entries.append({
            "param": "sample_period_s",
            "target": "simulation.sample_period_s",
            "value": dt,
            "display": f"{dt * 1e9:g} ns" if dt < 1e-6 else f"{dt * 1e6:g} us",
            "unit": "s",
            "source": "USER_GIVEN",
            "formula": "direct input",
        })
    if "max_step_s" in params:
        ms = float(params["max_step_s"])
        if ms <= 0:
            raise ValueError("max_step_s must be > 0")
        sim["max_step_s"] = ms
        entries.append({
            "param": "max_step_s",
            "target": "simulation.max_step_s",
            "value": ms,
            "display": f"{ms * 1e9:g} ns" if ms < 1e-6 else f"{ms * 1e6:g} us",
            "unit": "s",
            "source": "USER_GIVEN",
            "formula": "direct input",
        })
    if "record_solver_steps" in params:
        rec = str(params["record_solver_steps"]).lower() == "true"
        sim["record_solver_steps"] = rec
        entries.append({
            "param": "record_solver_steps",
            "target": "simulation.record_solver_steps",
            "value": rec,
            "display": "true" if rec else "false",
            "unit": "bool",
            "source": "USER_GIVEN",
            "formula": "direct input",
        })

    t_stop = sim.get("t_stop_s")
    dt_cur = sim.get("sample_period_s")
    if isinstance(t_stop, (int, float)) and isinstance(dt_cur, (int, float)) and dt_cur > 0:
        est_pts = float(t_stop) / float(dt_cur)
        if est_pts > 20_000_000:
            warnings.append(
                f"High-density capture estimate: {est_pts:,.0f} uniform samples "
                f"(t_stop_s={t_stop:g}s / sample_period_s={dt_cur:g}s); "
                "consider a shorter t_stop_s or checkpoint window capture for multi-ms runs."
            )


def compile_topology_params(
    kind: str,
    netlist: dict[str, Any],
    spec: dict[str, Any],
    raw_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile physical parameters into coupled netlist + sim_spec edits and return a Confirmation Card."""
    params = dict(raw_params or {})
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []

    if not params:
        # Never mutate template netlist/spec when no overrides are given.
        _record_baseline_entries(kind, netlist, entries)
        missing = _build_missing_guidance(kind, params)
        return _finalize_card(kind, False, entries, missing, warnings)

    # Validate positivity of common scalar inputs if present
    for pos_key in ("vin_v", "vout_v", "l_h", "c_f", "lr_h", "cr_f", "lm_h", "l_shim_h", "l_lk_h", "p_loss_w"):
        if pos_key in params and float(params[pos_key]) <= 0:
            raise ValueError(f"{pos_key} must be > 0 (got {params[pos_key]!r})")
    for nonneg_key in ("r_l_ohm", "esr_ohm"):
        if nonneg_key in params and float(params[nonneg_key]) < 0:
            raise ValueError(f"{nonneg_key} must be >= 0")

    if kind == "buck":
        _compile_buck(netlist, spec, params, entries)
    elif kind == "buck_pcmc":
        _compile_buck_pcmc(netlist, spec, params, entries)
    elif kind == "boost":
        _compile_boost(netlist, spec, params, entries)
    elif kind == "psfb":
        _compile_psfb(netlist, spec, params, entries, warnings)
    elif kind == "llc":
        _compile_llc(netlist, spec, params, entries, warnings)
    elif kind == "dab":
        _compile_dab(netlist, spec, params, entries)
    elif kind == "inverter3ph":
        vin_el = _find_elem(netlist, "Vdc", "vdc")
        if "vin_v" in params:
            vin_el["v"] = float(params["vin_v"])
        entries.append({"param": "vin_v", "target": "elements.Vdc.v", "value": vin_el["v"], "display": f"{vin_el['v']:g} V", "unit": "V",
                        "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"})
        _apply_dsp_timing(netlist, params, entries)
    elif kind == "rectifier3ph":
        for vname in ("Va", "Vb", "Vc"):
            vac = _find_elem(netlist, vname, "vac")
            if "vin_v" in params:
                vac["v_peak"] = float(params["vin_v"])
        rload = _find_elem(netlist, "Rload", "resistor")
        if "r_load_ohm" in params:
            rload["r"] = float(params["r_load_ohm"])
        cout = _find_elem(netlist, "Cout", "capacitor")
        if "c_f" in params:
            cout["c"] = float(params["c_f"])
        entries.append({"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload["r"], "display": f"{rload['r']:g} ohm", "unit": "ohm",
                        "source": "USER_GIVEN" if "r_load_ohm" in params else "DEFAULT_ASSUMED", "formula": "input"})
    elif kind == "thermal_rc":
        _compile_thermal_rc(netlist, params, entries)
    else:
        raise ValueError(f"Unsupported topology {kind!r}")

    _apply_t_stop(netlist, spec, params)
    _apply_sim_resolution(netlist, params, entries, warnings)
    _sync_locked_hardware(spec, netlist)
    missing = _build_missing_guidance(kind, params)
    return _finalize_card(kind, True, entries, missing, warnings)


def _record_baseline_entries(kind: str, netlist: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    if kind == "thermal_rc":
        iheat = _find_elem(netlist, "Iheat", "idc")
        vamb = _find_elem(netlist, "Vamb", "vdc")
        entries.append({"param": "p_loss_w", "target": "elements.Iheat.i", "value": iheat["i"], "display": f"{iheat['i']:g} W", "unit": "W", "source": "DEFAULT_ASSUMED", "formula": "template default"})
        entries.append({"param": "t_amb_c", "target": "elements.Vamb.v", "value": vamb["v"], "display": f"{vamb['v']:g} degC", "unit": "degC", "source": "DEFAULT_ASSUMED", "formula": "template default"})
        return
    if kind == "rectifier3ph":
        va = _find_elem(netlist, "Va", "vac")
        entries.append({"param": "vin_v", "target": "elements.Va..Vc.v_peak", "value": va["v_peak"], "display": f"{va['v_peak']:g} Vpeak", "unit": "V", "source": "DEFAULT_ASSUMED", "formula": "template default"})
        return
    vin_el = _find_elem(netlist, "Vin", "vdc") if any(e.get("name") == "Vin" for e in netlist.get("elements", [])) else _find_elem(netlist, "Vdc", "vdc")
    entries.append({"param": "vin_v", "target": f"elements.{vin_el['name']}.v", "value": vin_el["v"], "display": f"{vin_el['v']:g} V", "unit": "V", "source": "DEFAULT_ASSUMED", "formula": "template default"})
    ctrl = netlist.get("control")
    if isinstance(ctrl, dict) and "ref_v" in ctrl:
        entries.append({"param": "vout_v", "target": "control.ref_v", "value": ctrl["ref_v"], "display": f"{ctrl['ref_v']:g} V", "unit": "V", "source": "DEFAULT_ASSUMED", "formula": "template default"})


def _compile_buck(netlist: dict[str, Any], spec: dict[str, Any], params: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    vin_el = _find_elem(netlist, "Vin", "vdc")
    lf_el = _find_elem(netlist, "Lf", "inductor")
    cout_el = _find_elem(netlist, "Cout", "capacitor")
    rload_el = _find_elem(netlist, "Rload", "resistor")
    ctrl = netlist["control"]
    mod = netlist["dsp_bindings"]["modulators"][0]
    adc0 = netlist["dsp_bindings"]["adc"][0]

    old_vin = float(vin_el["v"])
    vin_v = float(params.get("vin_v", old_vin))
    vout_v = float(params.get("vout_v", ctrl["ref_v"]))
    if vout_v >= vin_v:
        raise ValueError(f"Buck requires vout_v ({vout_v:g} V) < vin_v ({vin_v:g} V); use topology 'boost' if stepping up.")

    r_load, load_src, load_formula = _resolve_load(params, vout_v, float(rload_el["r"]))
    i_load = vout_v / r_load

    vin_el["v"] = vin_v
    if "l_h" in params:
        lf_el["l"] = float(params["l_h"])
    if "r_l_ohm" in params:
        lf_el["r_ser"] = float(params["r_l_ohm"])
    lf_el["i_init"] = round(i_load, 6)

    if "c_f" in params:
        cout_el["c"] = float(params["c_f"])
    if "esr_ohm" in params:
        cout_el["r_esr"] = float(params["esr_ohm"])
    cout_el["v_init"] = vout_v
    rload_el["r"] = round(r_load, 6)

    ctrl["ref_v"] = vout_v
    ctrl["start_ref_v"] = vout_v
    if "kp" in params:
        ctrl["kp"] = float(params["kp"])
    elif "vin_v" in params and vin_v != old_vin:
        ctrl["kp"] = round(float(ctrl["kp"]) * (old_vin / vin_v), 8)
    if "ki" in params:
        ctrl["ki"] = float(params["ki"])
    elif "vin_v" in params and vin_v != old_vin:
        ctrl["ki"] = round(float(ctrl["ki"]) * (old_vin / vin_v), 8)
    _ensure_tunable_bounds(spec, "control.kp", float(ctrl["kp"]))
    _ensure_tunable_bounds(spec, "control.ki", float(ctrl["ki"]))

    d_nom = (vout_v + i_load * float(lf_el.get("r_ser", 0.0))) / vin_v
    mod["min_duty"] = min(float(mod.get("min_duty", 0.02)), max(0.005, round(0.5 * d_nom, 4)))
    mod["max_duty"] = max(float(mod.get("max_duty", 0.90)), min(0.96, round(d_nom + 0.15, 4)))
    mod["init_pcmd"] = round(min(max(d_nom, float(mod["min_duty"])), float(mod["max_duty"])), 6)

    if "vout_v" in params:
        adc0["phys_span"] = _nice_span(max(1.8 * vout_v, 10.0))

    _apply_dsp_timing(netlist, params, entries)
    _set_assertion_bounds(spec, vout_v, 0.03, 0.25, 0.03)

    entries.extend([
        {"param": "vin_v", "target": "elements.Vin.v", "value": vin_v, "display": f"{vin_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "vout_v", "target": "control.ref_v", "value": vout_v, "display": f"{vout_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vout_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload_el["r"], "display": f"{rload_el['r']:g} ohm ({i_load:g} A)", "unit": "ohm",
         "source": load_src, "formula": load_formula},
        {"param": "l_h", "target": "elements.Lf.l", "value": lf_el["l"], "display": f"{lf_el['l'] * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "l_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "c_f", "target": "elements.Cout.c", "value": cout_el["c"], "display": f"{cout_el['c'] * 1e6:g} uF", "unit": "F",
         "source": "USER_GIVEN" if "c_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "adc_phys_span", "target": "dsp_bindings.adc.0.phys_span", "value": adc0["phys_span"], "display": f"{adc0['phys_span']:g} V", "unit": "V",
         "source": "COMPUTED" if "vout_v" in params else "DEFAULT_ASSUMED", "formula": "nice_span(max(1.8*vout_v, 10))"},
        {"param": "init_pcmd", "target": "dsp_bindings.modulators.0.init_pcmd", "value": mod["init_pcmd"], "display": f"{mod['init_pcmd']:.4f}", "unit": "duty",
         "source": "COMPUTED", "formula": "(vout_v + i_load*r_ser) / vin_v"},
    ])


def _compile_buck_pcmc(netlist: dict[str, Any], spec: dict[str, Any], params: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    vin_el = _find_elem(netlist, "Vin", "vdc")
    lf_el = _find_elem(netlist, "Lf", "inductor")
    cout_el = _find_elem(netlist, "Cout", "capacitor")
    rload_el = _find_elem(netlist, "Rload", "resistor")
    ctrl = netlist["control"]
    adc0 = netlist["dsp_bindings"]["adc"][0]
    adc1 = netlist["dsp_bindings"]["adc"][1]
    dac0 = netlist["dsp_bindings"]["dac"][0]
    comp1 = netlist["dsp_bindings"]["comp"][1]
    sig1 = next(s for s in netlist["signals"] if s["sig_id"] == 1)

    vin_v = float(params.get("vin_v", vin_el["v"]))
    vout_v = float(params.get("vout_v", ctrl["ref_v"]))
    if vout_v >= vin_v:
        raise ValueError(f"Buck PCMC requires vout_v ({vout_v:g} V) < vin_v ({vin_v:g} V).")

    r_load, load_src, load_formula = _resolve_load(params, vout_v, float(rload_el["r"]))
    i_load = vout_v / r_load

    vin_el["v"] = vin_v
    if "l_h" in params:
        lf_el["l"] = float(params["l_h"])
    if "r_l_ohm" in params:
        lf_el["r_ser"] = float(params["r_l_ohm"])
    lf_el["i_init"] = round(i_load, 6)

    if "c_f" in params:
        cout_el["c"] = float(params["c_f"])
    if "esr_ohm" in params:
        cout_el["r_esr"] = float(params["esr_ohm"])
    cout_el["v_init"] = vout_v
    rload_el["r"] = round(r_load, 6)

    fsw_hz = _apply_dsp_timing(netlist, params, entries)
    l_val = float(lf_el["l"])
    d_nom = (vout_v + i_load * float(lf_el.get("r_ser", 0.0))) / vin_v
    di_pp = max(0.05, vout_v * (1.0 - d_nom) / (l_val * fsw_hz))
    i_peak_nom = i_load + 0.5 * di_pp

    if "sense_gain_v_per_a" in params:
        sense_gain = float(params["sense_gain_v_per_a"])
        if sense_gain <= 0:
            raise ValueError("sense_gain_v_per_a must be > 0")
    else:
        sense_gain = float(sig1.get("gain", 0.2))
        if i_peak_nom * sense_gain > 2.2:
            sense_gain = round(1.5 / i_peak_nom, 4)
    sig1["gain"] = sense_gain

    m2_v_per_s = (vout_v / l_val) * sense_gain
    slope = float(params["slope_v_per_s"]) if "slope_v_per_s" in params else round(max(0.65 * m2_v_per_s, 1000.0), 1)
    if slope < 0:
        raise ValueError("slope_v_per_s must be >= 0")
    t_on_nom = d_nom / fsw_hz
    v_dac_init = min(max(i_peak_nom * sense_gain + slope * t_on_nom, 0.15), 2.8)
    dac0["slope_v_per_s"] = slope
    dac0["init_v"] = round(v_dac_init, 4)

    ocp_a = float(params["ocp_limit_a"]) if "ocp_limit_a" in params else round(max(2.5 * i_load, i_peak_nom * 1.8), 2)
    comp1["fixed_v"] = round(min(3.2, max(ocp_a * sense_gain, v_dac_init + 0.4)), 4)

    ctrl["ref_v"] = vout_v
    ctrl["start_ref_v"] = vout_v
    ctrl["u_min"] = 0.1
    ctrl["u_max"] = round(min(3.1, max(2.8, comp1["fixed_v"] - 0.1)), 4)
    if "kp" in params:
        ctrl["kp"] = float(params["kp"])
    if "ki" in params:
        ctrl["ki"] = float(params["ki"])
    _ensure_tunable_bounds(spec, "control.kp", float(ctrl["kp"]))
    _ensure_tunable_bounds(spec, "control.ki", float(ctrl["ki"]))

    adc0["phys_span"] = _nice_span(max(1.8 * vout_v, 10.0))
    adc1["phys_span"] = _nice_span(max(2.5 * i_peak_nom, 5.0))
    _set_assertion_bounds(spec, vout_v, 0.03, 0.25, 0.03)

    entries.extend([
        {"param": "vin_v", "target": "elements.Vin.v", "value": vin_v, "display": f"{vin_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "vout_v", "target": "control.ref_v", "value": vout_v, "display": f"{vout_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vout_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload_el["r"], "display": f"{rload_el['r']:g} ohm ({i_load:g} A)", "unit": "ohm",
         "source": load_src, "formula": load_formula},
        {"param": "l_h", "target": "elements.Lf.l", "value": l_val, "display": f"{l_val * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "l_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "c_f", "target": "elements.Cout.c", "value": cout_el["c"], "display": f"{cout_el['c'] * 1e6:g} uF", "unit": "F",
         "source": "USER_GIVEN" if "c_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "sense_gain_v_per_a", "target": "signals.1.gain", "value": sense_gain, "display": f"{sense_gain:g} V/A", "unit": "V/A",
         "source": "USER_GIVEN" if "sense_gain_v_per_a" in params else "COMPUTED", "formula": "current sense scaling"},
        {"param": "slope_v_per_s", "target": "dsp_bindings.dac.0.slope_v_per_s", "value": slope, "display": f"{slope / 1e3:.1f} kV/s", "unit": "V/s",
         "source": "USER_GIVEN" if "slope_v_per_s" in params else "COMPUTED", "formula": "0.65 * (Vout / Lf) * sense_gain"},
        {"param": "dac_init_v", "target": "dsp_bindings.dac.0.init_v", "value": dac0["init_v"], "display": f"{dac0['init_v']:.3f} V", "unit": "V",
         "source": "COMPUTED", "formula": "i_peak * sense_gain + slope * t_on"},
    ])


def _compile_boost(netlist: dict[str, Any], spec: dict[str, Any], params: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    vin_el = _find_elem(netlist, "Vin", "vdc")
    lb_el = _find_elem(netlist, "Lb", "sat_inductor")
    d1_el = _find_elem(netlist, "D1", "diode")
    cout_el = _find_elem(netlist, "Cout", "capacitor")
    rload_el = _find_elem(netlist, "Rload", "resistor")
    ctrl = netlist["control"]
    mod = netlist["dsp_bindings"]["modulators"][0]
    adc0 = netlist["dsp_bindings"]["adc"][0]

    old_vout = float(ctrl["ref_v"])
    vin_v = float(params.get("vin_v", vin_el["v"]))
    vout_v = float(params.get("vout_v", old_vout))
    if vout_v <= vin_v:
        raise ValueError(f"Boost requires vout_v ({vout_v:g} V) > vin_v ({vin_v:g} V); use topology 'buck' if stepping down.")

    vf_v = float(params.get("vf_v", d1_el.get("vf", 0.4)))
    if vf_v < 0:
        raise ValueError("vf_v must be >= 0")
    d1_el["vf"] = vf_v

    d_nom = 1.0 - vin_v / (vout_v + vf_v)
    if d_nom >= 0.88:
        raise ValueError(f"Boost duty cycle {d_nom:.3f} >= 0.88 is impractical for Vin={vin_v:g}V, Vout={vout_v:g}V.")

    r_load, load_src, load_formula = _resolve_load(params, vout_v, float(rload_el["r"]))
    i_out = vout_v / r_load
    i_in = i_out * ((vout_v + vf_v) / vin_v)

    vin_el["v"] = vin_v
    if "l_h" in params:
        l_val = float(params["l_h"])
        lb_el["l0"] = l_val
        lb_el["l_sat"] = round(0.6 * l_val, 9)
    if "r_l_ohm" in params:
        lb_el["r_ser"] = float(params["r_l_ohm"])
    lb_el["i_sat"] = max(float(lb_el.get("i_sat", 6.0)), round(2.5 * i_in, 3))
    lb_el["i_init"] = round(i_in, 6)

    if "c_f" in params:
        cout_el["c"] = float(params["c_f"])
    if "esr_ohm" in params:
        cout_el["r_esr"] = float(params["esr_ohm"])
    cout_el["v_init"] = vout_v
    rload_el["r"] = round(r_load, 6)

    ctrl["ref_v"] = vout_v
    ctrl["start_ref_v"] = vout_v
    if "kp" in params:
        ctrl["kp"] = float(params["kp"])
    elif "vout_v" in params and vout_v != old_vout:
        ctrl["kp"] = round(float(ctrl["kp"]) * (old_vout / vout_v), 8)
    if "ki" in params:
        ctrl["ki"] = float(params["ki"])
    elif "vout_v" in params and vout_v != old_vout:
        ctrl["ki"] = round(float(ctrl["ki"]) * (old_vout / vout_v), 8)
    _ensure_tunable_bounds(spec, "control.kp", float(ctrl["kp"]))
    _ensure_tunable_bounds(spec, "control.ki", float(ctrl["ki"]))

    mod["max_duty"] = max(float(mod.get("max_duty", 0.75)), min(0.90, round(d_nom + 0.15, 4)))
    mod["init_pcmd"] = round(min(max(d_nom, 0.05), float(mod["max_duty"])), 6)

    if "vout_v" in params:
        adc0["phys_span"] = _nice_span(1.7 * vout_v)

    _apply_dsp_timing(netlist, params, entries)
    _set_assertion_bounds(spec, vout_v, 0.03, 0.30, 0.03)

    entries.extend([
        {"param": "vin_v", "target": "elements.Vin.v", "value": vin_v, "display": f"{vin_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "vout_v", "target": "control.ref_v", "value": vout_v, "display": f"{vout_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vout_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload_el["r"], "display": f"{rload_el['r']:g} ohm ({i_out:g} A)", "unit": "ohm",
         "source": load_src, "formula": load_formula},
        {"param": "l_h", "target": "elements.Lb.l0", "value": lb_el["l0"], "display": f"{lb_el['l0'] * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "l_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "c_f", "target": "elements.Cout.c", "value": cout_el["c"], "display": f"{cout_el['c'] * 1e6:g} uF", "unit": "F",
         "source": "USER_GIVEN" if "c_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "adc_phys_span", "target": "dsp_bindings.adc.0.phys_span", "value": adc0["phys_span"], "display": f"{adc0['phys_span']:g} V", "unit": "V",
         "source": "COMPUTED" if "vout_v" in params else "DEFAULT_ASSUMED", "formula": "nice_span(1.7 * vout_v)"},
        {"param": "init_pcmd", "target": "dsp_bindings.modulators.0.init_pcmd", "value": mod["init_pcmd"], "display": f"{mod['init_pcmd']:.4f}", "unit": "duty",
         "source": "COMPUTED", "formula": "1 - vin_v / (vout_v + vf_v)"},
    ])


def _compile_psfb(
    netlist: dict[str, Any],
    spec: dict[str, Any],
    params: dict[str, Any],
    entries: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    vin_el = _find_elem(netlist, "Vin", "vdc")
    lshim_el = _find_elem(netlist, "Lshim", "inductor")
    xfmr_el = _find_elem(netlist, "T1", "transformer")
    rect_el = _find_elem(netlist, "Rect", "diode_bridge")
    lout_el = _find_elem(netlist, "Lout", "inductor")
    cout_el = _find_elem(netlist, "Cout", "capacitor")
    rload_el = _find_elem(netlist, "Rload", "resistor")
    ctrl = netlist["control"]
    mod = netlist["dsp_bindings"]["modulators"][0]
    adc0 = netlist["dsp_bindings"]["adc"][0]

    vin_v = float(params.get("vin_v", vin_el["v"]))
    vout_v = float(params.get("vout_v", ctrl["ref_v"]))
    ratio, ratio_src, ratio_formula = _resolve_turns(params, float(xfmr_el["ratio"]))
    v_sec_ideal = vin_v * ratio
    if vout_v >= 0.92 * v_sec_ideal:
        raise ValueError(
            f"PSFB vout_v ({vout_v:g} V) exceeds 92% of ideal secondary voltage ({v_sec_ideal:g} V); "
            "increase turns_ratio (ns_turns/np_turns) or vin_v."
        )

    r_load, load_src, load_formula = _resolve_load(params, vout_v, float(rload_el["r"]))
    i_out = vout_v / r_load

    vin_el["v"] = vin_v
    xfmr_el["ratio"] = ratio
    if "lm_h" in params:
        xfmr_el["l_mag"] = float(params["lm_h"])
    if "l_shim_h" in params:
        lshim_el["l"] = float(params["l_shim_h"])
    if "l_h" in params:
        lout_el["l"] = float(params["l_h"])
    if "r_l_ohm" in params:
        lout_el["r_ser"] = float(params["r_l_ohm"])
    lout_el["i_init"] = round(i_out, 6)
    if "c_f" in params:
        cout_el["c"] = float(params["c_f"])
    if "esr_ohm" in params:
        cout_el["r_esr"] = float(params["esr_ohm"])
    cout_el["v_init"] = vout_v
    rload_el["r"] = round(r_load, 6)

    v_drop = _apply_rectifier_mode(rect_el, params, entries, warnings)

    ctrl["ref_v"] = vout_v
    ctrl["start_ref_v"] = vout_v
    if "kp" in params:
        ctrl["kp"] = float(params["kp"])
    if "ki" in params:
        ctrl["ki"] = float(params["ki"])
    _ensure_tunable_bounds(spec, "control.kp", float(ctrl["kp"]))
    _ensure_tunable_bounds(spec, "control.ki", float(ctrl["ki"]))

    d_eff = (vout_v + v_drop) / max(v_sec_ideal, 1e-6)
    mod["init_pcmd"] = round(min(max(d_eff, 0.05), 0.90), 6)
    if "vout_v" in params:
        adc0["phys_span"] = _nice_span(1.7 * vout_v)

    _apply_dsp_timing(netlist, params, entries, split_ps_legs=True)
    _set_assertion_bounds(spec, vout_v, 0.04, 0.50, 0.05)

    entries.extend([
        {"param": "vin_v", "target": "elements.Vin.v", "value": vin_v, "display": f"{vin_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "vout_v", "target": "control.ref_v", "value": vout_v, "display": f"{vout_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vout_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "turns_ratio", "target": "elements.T1.ratio", "value": ratio, "display": f"{ratio:g}", "unit": "1",
         "source": ratio_src, "formula": ratio_formula},
        {"param": "l_shim_h", "target": "elements.Lshim.l", "value": lshim_el["l"], "display": f"{lshim_el['l'] * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "l_shim_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "lm_h", "target": "elements.T1.l_mag", "value": xfmr_el["l_mag"], "display": f"{xfmr_el['l_mag'] * 1e3:g} mH", "unit": "H",
         "source": "USER_GIVEN" if "lm_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "l_h", "target": "elements.Lout.l", "value": lout_el["l"], "display": f"{lout_el['l'] * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "l_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "c_f", "target": "elements.Cout.c", "value": cout_el["c"], "display": f"{cout_el['c'] * 1e6:g} uF", "unit": "F",
         "source": "USER_GIVEN" if "c_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload_el["r"], "display": f"{rload_el['r']:g} ohm ({i_out:g} A)", "unit": "ohm",
         "source": load_src, "formula": load_formula},
        {"param": "init_pcmd", "target": "dsp_bindings.modulators.0.init_pcmd", "value": mod["init_pcmd"], "display": f"{mod['init_pcmd']:.4f}", "unit": "phase",
         "source": "COMPUTED", "formula": "(vout_v + v_drop) / (vin_v * turns_ratio)"},
    ])


def _compile_llc(
    netlist: dict[str, Any],
    spec: dict[str, Any],
    params: dict[str, Any],
    entries: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    vin_el = _find_elem(netlist, "Vin", "vdc")
    cr_el = _find_elem(netlist, "Cr", "capacitor")
    lr_el = _find_elem(netlist, "Lr", "inductor")
    xfmr_el = _find_elem(netlist, "T1", "transformer")
    rect_el = _find_elem(netlist, "Rect", "diode_bridge")
    cout_el = _find_elem(netlist, "Cout", "capacitor")
    rload_el = _find_elem(netlist, "Rload", "resistor")

    vin_v = float(params.get("vin_v", vin_el["v"]))
    ratio, ratio_src, ratio_formula = _resolve_turns(params, float(xfmr_el["ratio"]))
    v_drop = _apply_rectifier_mode(rect_el, params, entries, warnings)

    # Half-bridge LLC DC gain at series resonance is ~0.5 * Vin * ratio
    vout_est = max(1.0, 0.5 * vin_v * ratio - v_drop)
    vout_nom = float(params.get("vout_v", vout_est))
    r_load, load_src, load_formula = _resolve_load(params, vout_nom, float(rload_el["r"]))

    vin_el["v"] = vin_v
    if "cr_f" in params:
        cr_el["c"] = float(params["cr_f"])
    cr_el["v_init"] = round(0.5 * vin_v, 4)
    if "lr_h" in params:
        lr_el["l"] = float(params["lr_h"])
    if "r_l_ohm" in params:
        lr_el["r_ser"] = float(params["r_l_ohm"])
    xfmr_el["ratio"] = ratio
    if "lm_h" in params:
        xfmr_el["l_mag"] = float(params["lm_h"])
    if "c_f" in params:
        cout_el["c"] = float(params["c_f"])
    if "esr_ohm" in params:
        cout_el["r_esr"] = float(params["esr_ohm"])
    cout_el["v_init"] = round(vout_nom, 4)
    rload_el["r"] = round(r_load, 6)
    ctrl = netlist.get("control")
    if isinstance(ctrl, dict) and ctrl.get("kind") == "voltage_pfm_pi":
        ctrl["ref_v"] = round(vout_nom, 4)
        ctrl["start_ref_v"] = round(vout_nom, 4)
        if "kp" in params:
            ctrl["kp"] = float(params["kp"])
        if "ki" in params:
            ctrl["ki"] = float(params["ki"])
        _ensure_tunable_bounds(spec, "control.kp", float(ctrl["kp"]))
        _ensure_tunable_bounds(spec, "control.ki", float(ctrl["ki"]))
    adcs = (netlist.get("dsp_bindings") or {}).get("adc") or []
    if adcs:
        adcs[0]["phys_span"] = _nice_span(max(1.8 * vout_nom, 10.0))

    fsw_hz = _apply_dsp_timing(netlist, params, entries, is_pfm=True)
    lr_val = float(lr_el["l"])
    cr_val = float(cr_el["c"])
    lm_val = float(xfmr_el["l_mag"])
    f_r_hz = 1.0 / (2.0 * math.pi * math.sqrt(lr_val * cr_val))
    ln_ratio = lm_val / lr_val
    if fsw_hz < 0.4 * f_r_hz or fsw_hz > 2.5 * f_r_hz:
        warnings.append(
            f"LLC fsw_hz ({fsw_hz / 1e3:.2f} kHz) is far from series resonance f_r ({f_r_hz / 1e3:.2f} kHz); verify resonant tank Lr/Cr."
        )

    _set_assertion_bounds(spec, vout_nom, 0.12, 0.35, 0.05)

    entries.extend([
        {"param": "vin_v", "target": "elements.Vin.v", "value": vin_v, "display": f"{vin_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "turns_ratio", "target": "elements.T1.ratio", "value": ratio, "display": f"{ratio:g}", "unit": "1",
         "source": ratio_src, "formula": ratio_formula},
        {"param": "lr_h", "target": "elements.Lr.l", "value": lr_val, "display": f"{lr_val * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "lr_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "cr_f", "target": "elements.Cr.c", "value": cr_val, "display": f"{cr_val * 1e9:g} nF", "unit": "F",
         "source": "USER_GIVEN" if "cr_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "lm_h", "target": "elements.T1.l_mag", "value": lm_val, "display": f"{lm_val * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "lm_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "f_r_hz", "target": "derived.resonant_freq", "value": round(f_r_hz, 2), "display": f"{f_r_hz / 1e3:.2f} kHz", "unit": "Hz",
         "source": "COMPUTED", "formula": "1 / (2 * pi * sqrt(Lr * Cr))"},
        {"param": "ln_ratio", "target": "derived.inductance_ratio", "value": round(ln_ratio, 3), "display": f"{ln_ratio:.2f}", "unit": "1",
         "source": "COMPUTED", "formula": "Lm / Lr"},
        {"param": "c_f", "target": "elements.Cout.c", "value": cout_el["c"], "display": f"{cout_el['c'] * 1e6:g} uF", "unit": "F",
         "source": "USER_GIVEN" if "c_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload_el["r"], "display": f"{rload_el['r']:g} ohm", "unit": "ohm",
         "source": load_src, "formula": load_formula},
    ])


def _compile_dab(netlist: dict[str, Any], spec: dict[str, Any], params: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    vin_el = _find_elem(netlist, "Vin", "vdc")
    llk_el = _find_elem(netlist, "Llk", "inductor")
    xfmr_el = _find_elem(netlist, "T1", "coupled_inductor")
    cout_el = _find_elem(netlist, "Cout", "capacitor")
    rload_el = _find_elem(netlist, "Rload", "resistor")
    mod = netlist["dsp_bindings"]["modulators"][0]

    vin_v = float(params.get("vin_v", vin_el["v"]))
    ratio, ratio_src, ratio_formula = _resolve_turns(params, float(xfmr_el["ratio"]))
    vout_nom = float(params.get("vout_v", 0.95 * vin_v * ratio))
    r_load, load_src, load_formula = _resolve_load(params, vout_nom, float(rload_el["r"]))

    vin_el["v"] = vin_v
    if "l_lk_h" in params:
        llk_el["l"] = float(params["l_lk_h"])
    if "r_l_ohm" in params:
        llk_el["r_ser"] = float(params["r_l_ohm"])
    xfmr_el["ratio"] = ratio
    if "lm_h" in params:
        xfmr_el["l_mag"] = float(params["lm_h"])
    if "c_f" in params:
        cout_el["c"] = float(params["c_f"])
    if "esr_ohm" in params:
        cout_el["r_esr"] = float(params["esr_ohm"])
    cout_el["v_init"] = round(vout_nom, 4)
    rload_el["r"] = round(r_load, 6)
    ctrl = netlist.get("control")
    if isinstance(ctrl, dict) and ctrl.get("kind") == "voltage_ps_pi":
        ctrl["ref_v"] = round(vout_nom, 4)
        ctrl["start_ref_v"] = round(vout_nom, 4)
        if "kp" in params:
            ctrl["kp"] = float(params["kp"])
        if "ki" in params:
            ctrl["ki"] = float(params["ki"])
        _ensure_tunable_bounds(spec, "control.kp", float(ctrl["kp"]))
        _ensure_tunable_bounds(spec, "control.ki", float(ctrl["ki"]))
    adcs = (netlist.get("dsp_bindings") or {}).get("adc") or []
    if adcs:
        adcs[0]["phys_span"] = _nice_span(max(1.8 * vout_nom, 10.0))

    if "phase_shift_deg" in params:
        deg = float(params["phase_shift_deg"])
        if not (0.0 < deg < 90.0):
            raise ValueError(f"phase_shift_deg must be in (0, 90), got {deg:g}")
        max_ps = max(float(mod.get("max_phase_shift", 0.25)), deg / 360.0 + 0.05)
        mod["max_phase_shift"] = round(min(max_ps, 0.5), 4)
        mod["init_pcmd"] = round((deg / 360.0) / float(mod["max_phase_shift"]), 6)

    _apply_dsp_timing(netlist, params, entries)
    _set_assertion_bounds(spec, vout_nom, 0.12, 0.50, 0.05)

    entries.extend([
        {"param": "vin_v", "target": "elements.Vin.v", "value": vin_v, "display": f"{vin_v:g} V", "unit": "V",
         "source": "USER_GIVEN" if "vin_v" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "turns_ratio", "target": "elements.T1.ratio", "value": ratio, "display": f"{ratio:g}", "unit": "1",
         "source": ratio_src, "formula": ratio_formula},
        {"param": "l_lk_h", "target": "elements.Llk.l", "value": llk_el["l"], "display": f"{llk_el['l'] * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "l_lk_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "lm_h", "target": "elements.T1.l_mag", "value": xfmr_el["l_mag"], "display": f"{xfmr_el['l_mag'] * 1e6:g} uH", "unit": "H",
         "source": "USER_GIVEN" if "lm_h" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "c_f", "target": "elements.Cout.c", "value": cout_el["c"], "display": f"{cout_el['c'] * 1e6:g} uF", "unit": "F",
         "source": "USER_GIVEN" if "c_f" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "r_load_ohm", "target": "elements.Rload.r", "value": rload_el["r"], "display": f"{rload_el['r']:g} ohm", "unit": "ohm",
         "source": load_src, "formula": load_formula},
    ])


def _compile_thermal_rc(netlist: dict[str, Any], params: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    vamb = _find_elem(netlist, "Vamb", "vdc")
    iheat = _find_elem(netlist, "Iheat", "idc")
    rjc = _find_elem(netlist, "Rjc", "resistor")
    rca = _find_elem(netlist, "Rca", "resistor")
    cjc = _find_elem(netlist, "Cjc", "capacitor")
    cca = _find_elem(netlist, "Cca", "capacitor")
    if "p_loss_w" in params:
        iheat["i"] = float(params["p_loss_w"])
    if "t_amb_c" in params:
        t_amb = float(params["t_amb_c"])
        vamb["v"] = t_amb
        cjc["v_init"] = t_amb
        cca["v_init"] = t_amb
    if "rth_jc" in params:
        rjc["r"] = float(params["rth_jc"])
    if "rth_ca" in params:
        rca["r"] = float(params["rth_ca"])
    if "cth_jc" in params:
        cjc["c"] = float(params["cth_jc"])
    if "cth_ca" in params:
        cca["c"] = float(params["cth_ca"])
    tj_steady = float(vamb["v"]) + float(iheat["i"]) * (float(rjc["r"]) + float(rca["r"]))
    entries.extend([
        {"param": "p_loss_w", "target": "elements.Iheat.i", "value": iheat["i"], "display": f"{iheat['i']:g} W", "unit": "W",
         "source": "USER_GIVEN" if "p_loss_w" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "t_amb_c", "target": "elements.Vamb.v", "value": vamb["v"], "display": f"{vamb['v']:g} degC", "unit": "degC",
         "source": "USER_GIVEN" if "t_amb_c" in params else "DEFAULT_ASSUMED", "formula": "input"},
        {"param": "tj_steady_est", "target": "derived.tj_steady", "value": round(tj_steady, 3), "display": f"{tj_steady:g} degC", "unit": "degC",
         "source": "COMPUTED", "formula": "t_amb_c + p_loss_w * (rth_jc + rth_ca)"},
    ])


def _finalize_card(
    kind: str,
    modified: bool,
    entries: list[dict[str, Any]],
    missing_recommended: list[dict[str, str]],
    warnings: list[str],
) -> dict[str, Any]:
    counts = {"USER_GIVEN": 0, "COMPUTED": 0, "DEFAULT_ASSUMED": 0}
    for entry in entries:
        src = entry.get("source", "DEFAULT_ASSUMED")
        if src in counts:
            counts[src] += 1
    return {
        "schema": "sim_ys.param_confirmation.v1",
        "topology": kind,
        "modified": modified,
        "summary": {
            "user_given": counts["USER_GIVEN"],
            "computed": counts["COMPUTED"],
            "default_assumed": counts["DEFAULT_ASSUMED"],
            "missing_recommended": len(missing_recommended),
        },
        "entries": entries,
        "missing_recommended": missing_recommended,
        "warnings": warnings,
    }


def render_confirmation_markdown(card: dict[str, Any], svg_rel: str | None = None) -> str:
    """Render a 10-second human sign-off Markdown card with provenance & missing-parameter guidance."""
    lines = [
        f"# 参数导入确认卡（{card['topology']}）",
        "",
        f"- 摘要：`USER_GIVEN={card['summary']['user_given']}` · `COMPUTED={card['summary']['computed']}` · `DEFAULT_ASSUMED={card['summary']['default_assumed']}`",
    ]
    if svg_rel:
        lines.append(f"- 拓扑原理图回显：[`{svg_rel}`]({svg_rel})")
    lines.extend([
        "",
        "## 参数与寄存器映射对照表",
        "",
        "| 参数 | 映射字段 | 当前值 | 来源 | 推导 / 说明 |",
        "| --- | --- | --- | --- | --- |",
    ])
    for e in card.get("entries", []):
        lines.append(
            f"| `{e['param']}` | `{e['target']}` | `{e['display']}` | `{e['source']}` | {e.get('formula', '')} |"
        )
    missing = card.get("missing_recommended", [])
    if missing:
        lines.extend([
            "",
            "## 待确认参数引导（Missing Recommended Parameters）",
            "",
            "以下关键拓扑参数当前沿用模板默认值，建议向工程师确认后通过 `--set key=value` 补全：",
            "",
            "| 参数 Key (`--set`) | 层级 | 默认参考 | 建议询问工程师的问题 |",
            "| --- | --- | --- | --- |",
        ])
        for m in missing:
            lines.append(
                f"| `{m['key']}` | `{m['tier']}` | `{m['default_hint']}` | {m['prompt_question']} |"
            )
    warnings = card.get("warnings", [])
    if warnings:
        lines.extend(["", "## 建模边界与注意事项", ""])
        for w in warnings:
            lines.append(f"- {w}")
    return "\n".join(lines) + "\n"
