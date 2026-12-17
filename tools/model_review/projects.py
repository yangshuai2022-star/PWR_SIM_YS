"""Validated electrical and control contracts for portable workbench projects."""

import copy
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "sim_ys.workbench.v1"
PRESETS = {
    "buck_voltage": ("同步 Buck · 电压模式", "sync_buck", "voltage"),
    "buck_peak": ("同步 Buck · 峰值电流模式", "sync_buck", "peak_current"),
    "boost_voltage": ("非同步 Boost · 电压模式", "async_boost", "voltage"),
}
PARAMETERS = {
    "vref_v": ("目标输出电压", "V"),
    "fs_khz": ("开关与采样频率", "kHz"),
    "stop_ms": ("时域仿真时长", "ms"),
    "kp": ("电压 PI 比例增益", "pu/V"),
    "ki": ("电压 PI 积分增益", "pu/(V·s)"),
    "duty_min": ("最小占空比", "pu"),
    "duty_max": ("最大占空比", "pu"),
    "adc_acq_us": ("ADC 采集窗", "µs"),
    "adc_conv_us": ("ADC 转换延时", "µs"),
    "isr_us": ("ISR 执行延时", "µs"),
    "dead_ns": ("互补输出死区", "ns"),
    "adc_span_v": ("电压采样满量程", "V"),
    "il_span_a": ("电流采样满量程", "A"),
    "softstart_ms": ("软启动时长", "ms"),
    "peak_max_a": ("峰值电流指令上限", "A"),
    "slope_a_us": ("斜坡补偿", "A/µs"),
}
COMPONENTS = {
    "v": ("直流输入", "V"),
    "ron_ohm": ("导通电阻", "Ω"),
    "coss_pf": ("输出电容 Coss", "pF"),
    "vf_v": ("二极管正向压降", "V"),
    "l_uh": ("电感", "µH"),
    "dcr_ohm": ("电感串联电阻", "Ω"),
    "c_uf": ("输出电容", "µF"),
    "esr_ohm": ("电容串联电阻", "Ω"),
    "ohm": ("负载电阻", "Ω"),
}
TRANSFERS = ("duty_to_vout", "duty_to_il", "loop_gain")


def element(name, kind, pins, **params):
    return {"id": name, "type": kind, "pins": pins, "params": params}


def control_graph(topology, control):
    peak = control == "peak_current"
    nodes, edges = [], []

    def node(key, kind, label, fn):
        nodes.append(dict(id=key, kind=kind, label=label, fn=fn))

    def edge(start, end, signal):
        edges.append({"from": start, "to": end, "signal": signal})

    node("sense", "sensor", "输出电压与电感电流", "eval_sig_bus_from_vec")
    node("adc", "adc", "PWM 触发 ADC", "dsp_adc_config_soc")
    node("isr", "isr", "ADC 完成中断", "workbench_adc_isr")
    node("pi", "controller", "电压 PI", "sim_pi_step")
    edge("sense", "adc", "VOUT、iL")
    edge("adc", "isr", "EOC")
    edge("isr", "pi", "Vref − Vfb")
    if peak:
        node("dac", "dac", "峰值指令与补偿斜坡", "dsp_dac_set_phys")
        node("cmp", "comparator", "逐周期峰值电流比较", "dsp_comp_eval_guard")
        node("cbc", "trip", "逐周期关断 CBC", "br_apply_xbar")
        edge("pi", "dac", "Ipk [A]")
        edge("dac", "cmp", "比较阈值")
        edge("sense", "cmp", "iL")
        edge("cmp", "cbc", "越过阈值")
    node(
        "pwm",
        "modulator",
        "PWM 及驱动输出",
        "dsp_mod_begin_cycle" if peak else "dsp_pwm_set_pcmd",
    )
    edge("cbc" if peak else "pi", "pwm", "当周期复位" if peak else "占空比 D")
    node("gates", "plant", "功率开关门极", "dsp_ckt_gate_eval")
    edge("pwm", "gates", "GH、GL" if topology == "sync_buck" else "GH")
    edge("gates", "sense", "功率级 → VOUT、iL")
    edge("pwm", "adc", "ZERO → SOC")
    return dict(
        nodes=nodes,
        edges=edges,
        bindings=dict(
            vout_p="VOUT",
            vout_n="0",
            current_element="L1",
            pwm_a="GH",
            pwm_b="GL" if topology == "sync_buck" else None,
        ),
    )


def preset(preset_id, name=None):
    if preset_id not in PRESETS:
        raise ValueError("不支持的工程模板")
    title, topology, control = PRESETS[preset_id]
    buck = topology == "sync_buck"
    peak = control == "peak_current"
    mos = dict(ron_ohm=0.02, coss_pf=500.0, vf_v=0.8)
    parts = [element("Vin", "vdc", {"p": "VIN", "n": "0"}, v=48.0 if buck else 12.0)]
    if buck:
        parts.append(element("QH", "mosfet", {"D": "VIN", "G": "GH", "S": "SW"}, **mos))
    parts.append(
        element(
            "QL", "mosfet", {"D": "SW", "G": "GL" if buck else "GH", "S": "0"}, **mos
        )
    )
    if not buck:
        parts.append(
            element("D1", "diode", {"A": "SW", "K": "VOUT"}, vf_v=0.55, ron_ohm=0.02)
        )
    parts.extend(
        [
            element(
                "L1",
                "inductor",
                {"p": "SW" if buck else "VIN", "n": "VOUT" if buck else "SW"},
                l_uh=22.0 if buck else 47.0,
                dcr_ohm=0.02,
            ),
            element(
                "C1", "capacitor", {"p": "VOUT", "n": "0"}, c_uf=220.0, esr_ohm=0.025
            ),
            element(
                "R1", "resistor", {"p": "VOUT", "n": "0"}, ohm=2.4 if buck else 12.0
            ),
        ]
    )
    params = dict(
        vref_v=12.0 if buck else 24.0,
        fs_khz=100.0,
        stop_ms=15.0,
        kp=0.8 if peak else 0.006 if buck else 0.005,
        ki=1600.0 if peak else 25.0 if buck else 12.0,
        duty_min=0.02,
        duty_max=0.90,
        adc_acq_us=0.0,
        adc_conv_us=0.5,
        isr_us=5.0,
        dead_ns=50.0 if buck else 0.0,
        adc_span_v=24.0 if buck else 36.0,
        il_span_a=30.0,
        softstart_ms=2.0,
    )
    if peak:
        params.update(peak_max_a=16.0, slope_a_us=0.15)
    return dict(
        schema=SCHEMA,
        name=title if name is None else name,
        topology=topology,
        control=control,
        elements=parts,
        params=params,
        control_graph=control_graph(topology, control),
        analysis=dict(
            domain="time",
            transfer="duty_to_vout",
            f_start_hz=80.0,
            f_stop_hz=20000.0,
            points=32,
            amplitude=0.005,
            settle_cycles=6,
            measure_cycles=8,
        ),
    )


def fields(project):
    entries = []
    for key in project["params"]:
        label, unit = PARAMETERS[key]
        if project["control"] == "peak_current":
            unit = {"kp": "A/V", "ki": "A/(V·s)"}.get(key, unit)
        entries.append(dict(path=["params", key], label=label, unit=unit))
    for i, part in enumerate(project["elements"]):
        for key in part["params"]:
            label, unit = COMPONENTS[key]
            entries.append(
                dict(
                    path=["elements", i, "params", key],
                    label=part["id"] + " · " + label,
                    unit=unit,
                )
            )
    return entries


def validate_name(name):
    if (
        not isinstance(name, str)
        or not 1 <= len(name.strip()) <= 100
        or any(ord(c) < 32 for c in name)
    ):
        raise ValueError("工程名称须为 1–100 个可显示字符")
    return name.strip()


def _same_keys(obj, expected, label):
    if not isinstance(obj, dict) or set(obj) != set(expected):
        raise ValueError(f"{label}字段与当前工程格式不符")


def _number_map(actual, expected, label):
    _same_keys(actual, expected, label)
    for key, value in actual.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{label} {key} 需要有限的非负数")


def validate(project):
    if not isinstance(project, dict) or project.get("schema") != SCHEMA:
        raise ValueError("不支持的工程文件格式")
    project = copy.deepcopy(project)
    project["name"] = validate_name(project.get("name"))
    key = next(
        (
            k
            for k, (_, t, c) in PRESETS.items()
            if (t, c) == (project.get("topology"), project.get("control"))
        ),
        None,
    )
    if not key:
        raise ValueError("尚未注册该拓扑与控制方式的仿真适配器")
    template = preset(key)
    _same_keys(project, template, "工程")
    parts = project["elements"]
    if not isinstance(parts, list) or len(parts) != len(template["elements"]):
        raise ValueError("功率器件清单与所选拓扑不一致")
    by_id = {}
    for part in parts:
        _same_keys(part, ("id", "type", "pins", "params"), "器件")
        if not isinstance(part["id"], str) or part["id"] in by_id:
            raise ValueError("器件标号无效或重复")
        by_id[part["id"]] = part
    nets = {"0": "0"}
    for ref in template["elements"]:
        part = by_id.get(ref["id"])
        if (
            not part
            or part["type"] != ref["type"]
            or not isinstance(part["pins"], dict)
            or part["pins"].keys() != ref["pins"].keys()
        ):
            raise ValueError(f"{ref['id']} 端口与该模型的已支持接线不符，请核对原理图")
        for pin, role in ref["pins"].items():
            net = part["pins"][pin]
            if (
                not isinstance(net, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,31}", net)
                or net.lower() == "gnd"
                or nets.setdefault(role, net) != net
            ):
                raise ValueError(f"{part['id']}.{pin} 的网络与已支持的端口连接不符")
        _number_map(part["params"], ref["params"], part["id"])
        for k in part["params"]:
            if k not in ("esr_ohm", "dcr_ohm", "vf_v") and not part["params"][k] > 0:
                raise ValueError(f"{part['id']}.{k} 必须大于零")
    if len(set(nets.values())) != len(nets):
        raise ValueError("不同的电气网络被短接，请核对元件端口")
    bindings = template["control_graph"]["bindings"]
    for port in ("vout_p", "vout_n", "pwm_a", "pwm_b"):
        if bindings[port] is not None:
            bindings[port] = nets[bindings[port]]
    if project["control_graph"] != template["control_graph"]:
        raise ValueError("当前控制适配器的连接或函数绑定不匹配")
    p, a = project["params"], project["analysis"]
    _number_map(p, template["params"], "控制参数")
    vin = by_id["Vin"]["params"]["v"]
    if not 0 < p["vref_v"] < p["adc_span_v"] or p["il_span_a"] <= 0:
        raise ValueError("参考电压或 ADC 量程无效")
    if (key.startswith("buck") and vin <= p["vref_v"]) or (
        key == "boost_voltage" and vin >= p["vref_v"]
    ):
        raise ValueError("输入、输出电压与所选降压或升压工况不符")
    if not 0 <= p["duty_min"] < p["duty_max"] < 1 or not 1 <= p["fs_khz"] <= 1000:
        raise ValueError("检查占空比范围和开关频率（1–1000 kHz）")
    if not 0 < p["stop_ms"] <= 500 or not 0 <= p["softstart_ms"] < p["stop_ms"]:
        raise ValueError("启动时间须短于仿真时长，时长最大 500 ms")
    if p["adc_acq_us"] + p["adc_conv_us"] + p["isr_us"] >= 1000 / p["fs_khz"]:
        raise ValueError("每周期采集、转换和 ISR 必须在下一次更新前完成")
    if p["dead_ns"] >= 500000 / p["fs_khz"] or (
        key == "boost_voltage" and p["dead_ns"] != 0
    ):
        raise ValueError("互补死区设置与此拓扑或周期不符")
    if key == "buck_peak" and not 0 < p["peak_max_a"] <= p["il_span_a"]:
        raise ValueError("峰值电流指令范围与电流量程不符")
    _same_keys(a, template["analysis"], "分析")
    if a["domain"] not in ("time", "frequency") or a["transfer"] not in TRANSFERS:
        raise ValueError("未知的分析类型或注入/测量组合")
    _number_map(
        {k: v for k, v in a.items() if k not in ("domain", "transfer")},
        {
            k: v
            for k, v in template["analysis"].items()
            if k not in ("domain", "transfer")
        },
        "扫频",
    )
    if not (0 < a["f_start_hz"] < a["f_stop_hz"] and a["amplitude"] > 0):
        raise ValueError("扫频范围或扰动幅值无效")
    if a["domain"] == "frequency" and a["f_stop_hz"] >= 500 * p["fs_khz"]:
        raise ValueError("扫频上限须低于采样频率的一半")
    for k, lo, hi in [
        ("points", 2, 240),
        ("settle_cycles", 1, 64),
        ("measure_cycles", 2, 64),
    ]:
        if type(a[k]) != int or not lo <= a[k] <= hi:
            raise ValueError(f"{k} 需要 {lo}–{hi} 的整数")
    return project
