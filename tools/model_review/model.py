"""The reviewed Buck profile, its units, and stable terminal names."""
import hashlib
import json
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "user_config/projects/buck_model_review"
SCHEMA = "sim_ys.model_review.v1"
DEFAULTS = json.loads((PROJECT / "01_sim_config.json").read_text(encoding="utf-8"))


def scalar(key, label, group, unit):
    return dict(key=key, label=label, group=group, unit=unit, default=DEFAULTS[key], min=0)


def choice(key, label, group, choices):
    return dict(key=key, label=label, group=group, unit="", default=DEFAULTS[key],
                options=[dict(value=value, label=name) for value, name in choices])


POWER = "电源与负载"
FILTER = "输出滤波"
DSP = "采样与 PWM"
CTRL = "电压控制器"
FIELDS = [
    choice("topology", "拓扑", POWER, [("sync_buck", "同步 Buck")]),
    scalar("vin_v", "输入电压", POWER, "V"),
    scalar("vref_v", "目标输出", POWER, "V"),
    scalar("r_start_ohm", "初始纯阻负载", POWER, "Ω"),
    scalar("r_end_ohm", "阶跃后纯阻负载", POWER, "Ω"),
    scalar("step_ms", "阶跃时刻", POWER, "ms"),
    scalar("stop_ms", "仿真时长", POWER, "ms"),
]
for prefix, group in [("qh", "高侧 MOSFET"), ("ql", "低侧 MOSFET")]:
    FIELDS.extend([
        scalar(prefix + "_ron_ohm", "RDS(on) 导通电阻", group, "Ω"),
        scalar(prefix + "_coss_pf", "Coss 漏源输出电容", group, "pF"),
        scalar(prefix + "_vf_v", "体二极管正向压降", group, "V"),
    ])
FIELDS.extend([
    scalar("l_uh", "电感 L", FILTER, "µH"),
    scalar("l_dcr_ohm", "电感串联 DCR", FILTER, "Ω"),
    scalar("c_uf", "输出电容 C", FILTER, "µF"),
    scalar("c_esr_ohm", "电容串联 ESR", FILTER, "Ω"),
    scalar("fs_khz", "PWM / ADC / 控制更新频率", DSP, "kHz"),
    scalar("adc_span_v", "电压 ADC 满量程", DSP, "V"),
    scalar("adc_acq_us", "ADC 采集窗口", DSP, "µs"),
    scalar("adc_conv_us", "ADC 转换延时", DSP, "µs"),
    scalar("isr_us", "ISR 执行延时", DSP, "µs"),
    scalar("dead_ns", "互补门极死区 RED / FED", DSP, "ns"),
    choice("controller", "电压环", CTRL, [("2p2z", "2P2Z · 100 kHz 模板"), ("pi", "离散 PI")]),
    scalar("duty_min", "占空比下限", CTRL, "pu"),
    scalar("duty_max", "占空比上限", CTRL, "pu"),
    scalar("kp", "PI 比例增益 Kp", CTRL, "pu/V"),
    scalar("ki", "PI 积分增益 Ki", CTRL, "pu/(V·s)"),
])
FIELD_KEYS = {f["key"] for f in FIELDS}
WIRING = [
    dict(net="VIN", ports=["Vin.+", "QH.D"]),
    dict(net="SW", ports=["QH.S", "QL.D", "Lf.p"]),
    dict(net="VOUT", ports=["Lf.n", "Cout.p", "Rload.p", "VoutSense.+"]),
    dict(net="0", ports=["Vin.−", "QL.S", "Cout.n", "Rload.n", "VoutSense.−"]),
    dict(net="GH", ports=["PWM0.A_H", "QH.G"]), dict(net="GL", ports=["PWM0.A_L", "QL.G"]),
    dict(net="VFB", ports=["VoutSense", "SOC0"]),
    dict(net="IL_SENSE", ports=["Lf.i (p → n)", "电流传感器", "SOC1 / COMP0"]),
]


def validate(config):
    if not isinstance(config, dict):
        raise ValueError("配置必须为 JSON 对象")
    unknown = sorted(config.keys() - FIELD_KEYS)
    missing = sorted(FIELD_KEYS - config.keys())
    if unknown or missing:
        raise ValueError(f"配置字段不匹配，多余 {unknown}，缺少 {missing}")
    clean = {}
    for field in FIELDS:
        key = field["key"]
        v = config[key]
        if "options" in field:
            if v not in [opt["value"] for opt in field["options"]]:
                raise ValueError(f"{field['label']} 尚未支持 {v!r}")
        else:
            if isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or v < 0:
                raise ValueError(f"{field['label']} 需要有限非负数，单位 {field['unit']}")
            v = float(v)
        clean[key] = v
    for k in ("vin_v", "vref_v", "r_start_ohm", "r_end_ohm", "l_uh", "c_uf",
              "fs_khz", "adc_span_v", "stop_ms", "qh_ron_ohm", "ql_ron_ohm", "qh_coss_pf", "ql_coss_pf"):
        if clean[k] <= 0:
            raise ValueError(f"{k} 必须大于零")
    if clean["vref_v"] >= clean["vin_v"] or clean["vref_v"] >= clean["adc_span_v"]:
        raise ValueError("Buck 输出目标须低于输入电压和电压反馈满量程")
    if not clean["duty_min"] < clean["duty_max"] <= 1:
        raise ValueError("应满足 0 ≤ 占空比下限 < 上限 ≤ 1")
    if clean["controller"] == "2p2z" and clean["fs_khz"] != 100:
        raise ValueError("本模板的 2P2Z 系数按 100 kHz 离散化")
    count_exact = 100000 / clean["fs_khz"]
    if not 0.5 <= count_exact < 2147483647.5:
        raise ValueError("所选 PWM 频率超出 200 MHz 上下计数时基的可表示范围")
    counts = math.floor(count_exact + .5)
    if not math.isfinite(clean["dead_ns"] / 5) or math.floor(clean["dead_ns"] / 5 + .5) >= counts:
        raise ValueError("量化后的死区必须短于计数器半周期")
    period_us = counts / 100
    if clean["adc_acq_us"] + clean["adc_conv_us"] >= period_us:
        raise ValueError("当前算例每周期触发一次 SOC；采集与转换总时间须小于一个周期")
    if clean["dead_ns"] * 0.002 >= period_us:
        raise ValueError("两个死区之和须小于一个开关周期")
    return clean


def fixed_settings():
    plant = (PROJECT / "03_user_plant.c").read_text(encoding="utf-8")
    params = dict(re.findall(r"static const double (\w+) = ([\d.eE+-]+);", plant))
    settings = [
        dict(label=label, value=float(params[key])*scale, unit=unit)
        for key, label, scale, unit in [
            ("pwm_clk_hz", "PWM 时基", 1e-6, "MHz"),
            ("softstart_time_s", "参考软启动", 1e3, "ms"),
            ("adc_il_span_a", "电流通道满量程", 1, "A"),
            ("ocp_limit_a", "锁存过流阈值", 1, "A"),
        ]
    ]
    return settings


def model_files():
    """Include the runner and model implementation actually reviewed by the client."""
    files = list(PROJECT.glob("0*.*"))
    for folder in ("core", "control", "devices", "peripherals", "include"):
        files.extend(f for f in (ROOT / folder).rglob("*") if f.suffix in {".c", ".h"})
    return sorted(set(files + [Path(__file__), Path(__file__).with_name("drawing.py"),
                               Path(__file__).with_name("session.py"),
                               Path(__file__).with_name("run_buck.py"), ROOT / "tools/analyze_wfs.py"]))


def fingerprint():
    h = hashlib.sha256()
    for f in model_files():
        h.update(f.relative_to(ROOT).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def revision(config, implementation):
    payload = [SCHEMA, config, WIRING, implementation]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
