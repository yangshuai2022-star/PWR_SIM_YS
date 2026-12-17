"""Static review artifacts for a frozen customer C99 project."""

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from .project_drawing import LINE, SIGNAL, Svg, _wrap, diagram, source_anchor
from .workbench_io import write_json

CONFIG = "01_sim_config.json"
MODEL = "03_user_plant.c"
CONTROLLER = "02_user_controller.h"
# Audited source fingerprints gate topology and startup values for the original template.
TEMPLATE_MODEL_SHAS = {
    "c55d0e495c1635a4b1bba656c1596be368e6693e01e7e26c09ecc6a3fd46df31",
    "98a9728750a8c36dacfd6d9def17469a30f35603d25b86118ed0ffca32d40bf3",
    "76a59babaa5583e6089d14eb4a4d448da7a16312171569aa8e885aeb73ecdbc4",
    "82b92b0d46f5bd717a3c2bbb396da5d270b874248ee17f4af3e78b9760716746",
    "747c2ec881739f5de5f31e5370ab86920be87cf07101c7c84068913b852f8e1c",
}
TEMPLATE_CONTROLLER_SHA = "dfc51e5d27787369f0e92acafb514020c536f4085be8ae2e2ac237b098db252b"
IDENTIFIER = r"[A-Za-z_][A-Za-z_0-9]*"
C_LITERAL = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
CALLBACK_MEMBERS = (
    "eval_rhs_jac", "eval_plant_guards", "eval_mode", "eval_signals", "on_sample", "on_diag",
)
TEMPLATE_NETS = {
    "VIN": ("Vin.p", "QH.D"),
    "SW": ("QH.S", "QL.D", "L1.p"),
    "VOUT": ("L1.n", "C1.p", "R1.p"),
    "0": ("Vin.n", "QL.S", "C1.n", "R1.n"),
    "GH": ("PWM0.H", "QH.G"),
    "GL": ("PWM0.L", "QL.G"),
}
INITIAL_UNITS = {
    "t0_s": "s", "switch_node_v": "V", "inductor_current_a": "A",
    "capacitor_voltage_v": "V", "output_voltage_v": "V",
    "reference_before_timer_v": "V", "duty_command_pu": "pu", "load_ohm_at_t0": "Ω",
}
UNIT_SCALES = {
    "s": {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9},
    "V": {"V": 1.0, "mV": 1e-3, "uV": 1e-6, "kV": 1e3},
    "A": {"A": 1.0, "mA": 1e-3, "uA": 1e-6, "kA": 1e3},
    "pu": {"pu": 1.0, "p.u.": 1.0, "1": 1.0, "%": 1e-2},
    "Ω": {"Ω": 1.0, "ohm": 1.0, "mΩ": 1e-3, "kΩ": 1e3, "mohm": 1e-3, "kohm": 1e3},
}


def _digest(data):
    return sha256(data).hexdigest()


def _template_digest(data):
    return _digest(data.replace(b"\r\n", b"\n"))


def _read_snapshot(snapshot):
    data = {}
    for path in sorted(snapshot.rglob("*")):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(snapshot):
            continue
        data[path.relative_to(snapshot).as_posix()] = path.read_bytes()
    return data


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"{CONFIG} 包含重复字段 {key}")
        result[key] = value
    return result


def _read_config(raw):
    config = json.loads(raw, object_pairs_hook=_unique_keys)
    if not isinstance(config, dict):
        raise ValueError(f"{CONFIG} 的根节点必须是 JSON 对象")
    json.dumps(config, allow_nan=False)
    return config


def _mask_literals(data):
    return C_LITERAL.sub(lambda match: re.sub(r"[^\n]", " ", match[0]), data)


def _source_point(path, raw, data, offset):
    return {"path": path, "line": data.count("\n", 0, offset) + 1, "sha256": _digest(raw)}


def _definitions(fn, paths, files, texts, masked):
    pattern = re.compile(
        rf"^[ \t]*(?:{IDENTIFIER}[ \t\n]+)+(?:\*[ \t]*)*{re.escape(fn)}"
        rf"\s*\([^{{}};]*?\)\s*\{{", re.M
    )
    locations = []
    for path in paths:
        for match in pattern.finditer(masked[path]):
            stop = match.end()
            depth = 1
            for brace in re.finditer(r"[{}]", masked[path][stop:]):
                depth += 1 if brace[0] == "{" else -1
                if not depth:
                    stop += brace.end()
                    break
            excerpt = texts[path][match.start():stop].rstrip()
            lines = excerpt.splitlines()
            point = _source_point(path, files[path], texts[path], match.start())
            locations.append(dict(point, excerpt="\n".join(lines[:44]), truncated=len(lines) > 44))
    return locations


def _source_bindings(files, model, controller, binding, template):
    texts = {path: raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
             for path, raw in files.items() if Path(path).suffix.lower() in {".c", ".h"}}
    masked = {path: _mask_literals(data) for path, data in texts.items()}
    paths = list(masked)
    model_text = masked.get(model, "")
    roles = defaultdict(list)
    uses = defaultdict(list)

    def add(fn, role, match=None):
        if not isinstance(fn, str) or not re.fullmatch(IDENTIFIER, fn) or fn == "NULL":
            return
        if role not in roles[fn]:
            roles[fn].append(role)
        if match is not None:
            where = _source_point(model, files[model], texts[model], match.start())
            uses[fn].append(dict(where, role=role))

    step = binding.get("controller_function") or "USER_CTRL_Run"
    add(binding.get("model_function") or "plant_rhs_jac", "model.entry")
    add(step, "controller.step")
    add("main", "runner.entry")
    reset = binding.get("controller_reset")
    if not reset and step == "USER_CTRL_Run":
        reset = "USER_CTRL_Reset"
    if not reset and isinstance(step, str):
        stem = re.sub(r"_?(?:run|step|update)$", "", step, flags=re.I)
        wanted = re.compile(rf"\b({re.escape(stem)}_?(?:reset|init))\s*\(", re.I)
        candidates = {match[1] for match in wanted.finditer(model_text)}
        if len(candidates) == 1:
            reset = candidates.pop()
    add(reset, "controller.reset")
    for fn, role in ((step, "controller.call"), (reset, "controller.reset")):
        if isinstance(fn, str) and re.fullmatch(IDENTIFIER, fn):
            for match in re.finditer(rf"\b{re.escape(fn)}\s*\(", model_text):
                add(fn, role, match)
    for field in CALLBACK_MEMBERS:
        value = rf"(?:(?:\([^;{{}}]*?\))\s*\?\s*)?&?\s*({IDENTIFIER})"
        binding_pattern = rf"\.\s*{field}\s*=\s*{value}\s*[,}};:]"
        for match in re.finditer(binding_pattern, model_text):
            add(match[1], f"callback.{field}", match)
    for fn, role in (("dsp_adc_bind_int", "callback.adc_isr"), ("dsp_timer_config", "callback.timer_isr")):
        for match in re.finditer(rf"\b{fn}\s*\((?:[^,;()]*,){{4}}\s*({IDENTIFIER})\s*,", model_text):
            add(match[1], role, match)
    if template:
        add("default_user_cfg", "config.defaults")
        add("load_user_cfg", "config.load")
        add("current_rload", "plant.load")
    for declared in binding.get("code_bindings", []):
        add(declared["function"], "declared." + declared["role"])

    sources = {}
    for fn, fn_roles in roles.items():
        chosen = controller if any(role.startswith("controller.") for role in fn_roles) else model
        preferred = [chosen] if chosen in masked else []
        hits = _definitions(fn, preferred, files, texts, masked)
        if not hits:
            hits = _definitions(fn, [path for path in paths if path != chosen], files, texts, masked)
        location = hits[0] if len(hits) == 1 else {}
        status = "definition_found" if location else "ambiguous" if hits else "unresolved"
        sources[fn] = dict(location, function=fn, roles=fn_roles, status=status, references=uses[fn])
        if len(hits) > 1:
            sources[fn]["candidates"] = hits
    return sources


def _verified_topology(model, sources):
    rhs = sources["plant_rhs_jac"]
    return {
        "status": "source_verified", "id": "sync_buck", "label": "同步 Buck",
        "source": f"{model}:{rhs['line']} plant_rhs_jac 与 DSP 通道 0 绑定",
        "nets": [{"net": net, "ports": list(ports)} for net, ports in TEMPLATE_NETS.items()],
    }


def _topology_conflicts(verified, declared):
    if not declared:
        return []
    known = {port.casefold(): net for net, ports in TEMPLATE_NETS.items() for port in ports}
    reported = {port.casefold(): item["net"] for item in declared["nets"] for port in item["ports"]}
    conflicts = []
    if declared["id"] in {"async_boost", "async_buck"}:
        conflicts.append(f"申报拓扑 {declared['id']} 与源码拓扑 {verified['id']} 不一致")
    for a, b in combinations(sorted(known.keys() & reported.keys()), 2):
        if (known[a] == known[b]) != (reported[a] == reported[b]):
            conflicts.append(
                f"{a} ↔ {b} 接线冲突。源码网络 {known[a]} / {known[b]}，"
                f"申报网络 {reported[a]} / {reported[b]}。"
            )
    return conflicts


def _initial_conflicts(verified, declared):
    conflicts = []
    for item in declared:
        key, raw = item["name"], item["value"]
        unit = INITIAL_UNITS.get(key)
        given_unit = item["unit"]
        if item["status"] == "unknown" or not unit or not isinstance(given_unit, str):
            continue
        normalized = given_unit.strip().replace("µ", "u").replace("μ", "u").replace("Ω", "Ω")
        factor = UNIT_SCALES[unit].get(normalized)
        if factor is None or isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue
        expected = verified[key]
        if not math.isclose(raw * factor, expected, rel_tol=1e-12, abs_tol=0.0):
            conflicts.append(
                f"初始状态 {key} 不一致。源码生效值 {expected:g} {unit}，"
                f"申报值 {raw:g} {given_unit}，依据 {item['source']}。"
            )
    return conflicts


def _known_plant(path, files):
    raw = files.get(path, b"")
    if _template_digest(raw) not in TEMPLATE_MODEL_SHAS:
        return False
    library_headers = {
        "discrete_tf.h", "dsp_fra_probe.h", "dsp_subsystem.h",
        "mosfet_switch.h", "sim_json.h", "sim_ys_wfs.h",
    }
    return not any(Path(name).name in library_headers for name in files)


def _round_pwm(value):
    return math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5)


def _template_parameters(config, model_text):
    """Read defaults and JSON overrides from the audited plant source."""
    defaults = {field: float(value) for field, value in re.findall(
        rf"^    c\.({IDENTIFIER})\s*=\s*({NUMBER});", model_text, re.M
    )}
    fields = {"plant": {}, "dsp_peripherals": {}, "simulation": {}}
    names = {"plant": "plant", "periph": "dsp_peripherals", "sim": "simulation"}
    statuses = {}
    for section, key, field in re.findall(
        rf'sim_json_get_double\((plant|periph|sim), "({IDENTIFIER})", &cfg->({IDENTIFIER})\);',
        model_text,
    ):
        group = names[section]
        given = config.get(group)
        value = given.get(key) if isinstance(given, dict) else None
        numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
        fields[group][key] = value if numeric else defaults[field]
        statuses[f"{group}.{key}"] = CONFIG if numeric else "default_user_cfg"
    return fields, statuses


def _effective(config, model_text, known_controller):
    values, origins = _template_parameters(config, model_text)
    plant, dsp, sim = (values[k] for k in ("plant", "dsp_peripherals", "simulation"))
    clk = dsp["clk_hz"]
    f_sw = dsp["f_sw_hz"]
    prd = _round_pwm(clk / (2 * f_sw)) if f_sw > 0.0 and clk > 0.0 else 0
    count_ns = 1e9 / clk if clk > 0.0 else None
    red = _round_pwm(dsp["deadband_red_ns"] * 1e-9 * clk)
    fed = _round_pwm(dsp["deadband_fed_ns"] * 1e-9 * clk)
    mode = config.get("mode")
    mode = mode if mode in ("open-loop", "closed-loop") else "closed-loop"
    return {
        "status": "source_verified",
        "mode": mode,
        "parameter_origins": origins,
        "plant": plant,
        "pwm": {
            "module": 0, "clock_hz": clk, "requested_frequency_hz": f_sw,
            "count_mode": "DSP_COUNT_UP_DOWN", "tbprd": prd,
            "effective_frequency_hz": clk / (2 * prd) if prd > 0 else None,
            "load_event": "ZERO", "deadband_polarity": "DSP_DB_AHC",
            "red_counts": red, "fed_counts": fed,
            "red_ns": red * count_ns if count_ns else None,
            "fed_ns": fed * count_ns if count_ns else None,
            "initial_duty_pu": dsp["duty_min"], "duty_min_pu": dsp["duty_min"],
            "duty_max_pu": dsp["duty_max"], "open_loop_duty_pu": dsp["open_loop_duty"],
        },
        "adc": {
            "trigger": "PWM0.SOCA @ ZERO", "prescale": 1, "bits": 12,
            "full_scale_codes": 4096, "vref_v": 3.3, "acquisition_s": 0.0,
            "conversion_s": 0.5e-6,
            "soc0": {"signal": "SIG_VOUT", "span": dsp["adc_vout_span_v"], "unit": "V", "input": "physical"},
            "soc1": {"signal": "SIG_IL_SENSE", "span": dsp["adc_il_span_a"], "unit": "A", "input": "adc_pin_voltage"},
        },
        "isr": {
            "adc_interrupt": 0, "trigger": "EOC SOC1", "callback": "fast_adc_isr",
            "write_delay_s": dsp["isr_exec_delay_s"],
            "ref_timer_callback": "slow_timer_isr", "ref_timer_period_s": 10e-6,
            "softstart_s": dsp["softstart_time_s"],
        },
        "initial_conditions": {
            "t0_s": 0.0, "switch_node_v": 0.0, "inductor_current_a": 0.0,
            "capacitor_voltage_v": 0.0, "output_voltage_v": 0.0,
            "reference_before_timer_v": 0.0, "duty_command_pu": dsp["duty_min"],
            "controller_reset_state": {"d1": 0.0, "d2": 0.0, "y_prev": 0.0, "sat_prev": 0}
                if known_controller else None,
            "load_ohm_at_t0": plant["r_load_step_ohm"] if plant["load_step_t_s"] <= 0.0 else plant["r_load_init_ohm"],
        },
        "protection": {
            "threshold_a": dsp["ocp_limit_a"], "propagation_s": 35e-9,
            "hysteresis_v": 0.02, "action": "DSP_ACT_POST_DB_OST_OFF",
        },
        "simulation": dict(sim, atol_default=1e-6, switch_node_atol_v=1e-4),
        "controller": {
            "implementation": "template_2p2z" if known_controller else "customer_c",
            "activation": "USER_CTRL_Run" if mode == "closed-loop" else "open_loop_duty_ramp",
            "reset": "USER_CTRL_Reset",
            "design_sample_rate_hz": 100000.0 if known_controller else None,
            "output_unit": "pu",
        },
    }


def _template_source_points(path, raw, data):
    markers = {
        "config_loader": "static int load_user_cfg",
        "initial_conditions": "double x0[3]",
        "controller_reset": "USER_CTRL_Reset(&ctrl.user_state)",
        "plant_signal_bindings": "DspPlantInterface plant",
        "pwm_timing": "uint32_t prd =",
        "adc_soc0": "DspAdcSocConfig soc0",
        "adc_soc1": "DspAdcSocConfig soc1",
        "adc_isr": "dsp_adc_bind_int(&dsp",
        "controller_step": "u_ctrl = USER_CTRL_Run",
        "pwm_command": "dsp_pwm_set_pcmd(dsp, 0u, u_cmd)",
        "protection": "DspCompConfig cmp",
    }
    lines = data.splitlines()
    points = {}
    for label, marker in markers.items():
        point = _source_point(path, raw, data, data.index(marker))
        points[label] = dict(point, excerpt=lines[point["line"] - 1].strip())
    return points


def _mosfet_defaults(effective, source_points):
    root = Path(__file__).resolve().parents[2]
    values = {}
    for key, name, fn, field in (
        ("bleeder_g_s", "mosfet_switch.c", "sim_mosfet_default", "bleeder_g_s"),
        ("body_diode_vf_v", "diode_pwl.c", "sim_diode_pwl_default", "vf_v"),
    ):
        path = f"devices/power/{name}"
        raw = (root / path).read_bytes()
        data = raw.decode("utf-8")
        files, texts = {path: raw}, {path: data}
        (default,) = _definitions(fn, [path], files, texts, {path: _mask_literals(data)})
        pattern = rf"\.{field}\s*=\s*({NUMBER})(?:\s*/\s*({NUMBER}))?\s*,"
        match = re.search(pattern, default["excerpt"])
        if match is not None:
            values[key] = float(match[1]) / (float(match[2]) if match[2] else 1.0)
            point = _source_point(path, raw, data, data.index(match[0]))
            source_points[key] = dict(point, excerpt=match[0].rstrip(","), scope="sdk")
    conductance = effective["plant"]["mosfet_g_on_s"]
    if conductance > 0:
        values["rds_on_ohm"] = 1 / conductance
        if "bleeder_g_s" in values:
            values["channel_and_bleeder_on_ohm"] = 1 / (conductance + values["bleeder_g_s"])
    return values


def _circuit_svg(review):
    values = review["effective"]["plant"]
    mosfet = {"coss_pf": values["coss_f"] * 1e12}
    for key, source_key in (("ron_ohm", "rds_on_ohm"), ("vf_v", "body_diode_vf_v")):
        if source_key in values["mosfet"]:
            mosfet[key] = values["mosfet"][source_key]
    parts = [
        ("Vin", "vdc", {"p": "VIN", "n": "0"}, {"v": values["vin_v"]}),
        ("QH", "mosfet", {"D": "VIN", "G": "GH", "S": "SW"}, mosfet),
        ("QL", "mosfet", {"D": "SW", "G": "GL", "S": "0"}, mosfet),
        ("L1", "inductor", {"p": "SW", "n": "VOUT"},
         {"l_uh": values["l_h"] * 1e6, "dcr_ohm": values["r_l_ohm"]}),
        ("C1", "capacitor", {"p": "VOUT", "n": "0"},
         {"c_uf": values["c_out_f"] * 1e6, "esr_ohm": values["r_esr_ohm"]}),
        ("R1", "resistor", {"p": "VOUT", "n": "0"},
         {"ohm": review["effective"]["initial_conditions"]["load_ohm_at_t0"]}),
    ]
    closed = review["effective"]["mode"] == "closed-loop"
    implemented = review["effective"]["controller"]["implementation"]
    algorithm = "电压 2P2Z 补偿器" if implemented == "template_2p2z" else "用户 C 控制器"
    nodes = [
        ("sense", "功率级信号", "plant_signals"),
        ("adc", "PWM 触发 ADC", "main"),
        ("isr", "ADCINT0 采样读取", "fast_adc_isr"),
        ("control", algorithm if closed else "开环占空比斜坡", "USER_CTRL_Run" if closed else "fast_adc_isr"),
        ("pwm", "PWM 影子写入", "fast_adc_isr"),
        ("power", "功率级方程", "plant_rhs_jac"),
    ]
    edges = [
        ("sense", "adc", "VOUT、iL"),
        ("adc", "isr", "SOC1 EOC"),
        ("isr", "control", "Vref 与反馈" if closed else "启动计时"),
        ("control", "pwm", "占空比 [pu]"),
        ("pwm", "power", "ZERO 装载 · GH、GL"),
        ("pwm", "adc", "ZERO → SOCA"),
        ("power", "sense", "VOUT、iL"),
    ]
    svg = diagram({
        "name": review["identity"]["name"], "topology": "sync_buck",
        "elements": [dict(id=i, type=k, pins=p, params=v) for i, k, p, v in parts],
        "control_graph": {
            "nodes": [dict(id=i, label=l, fn=f) for i, l, f in nodes],
            "edges": [{"from": a, "to": b, "signal": s} for a, b, s in edges],
            "bindings": {"vout_p": "VOUT", "pwm_a": "GH", "pwm_b": "GL"},
        },
    })
    root = ET.fromstring(svg)
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    for link in root.iter("{http://www.w3.org/2000/svg}a"):
        fn = link.attrib.get("data-function", "")
        if fn.startswith("sim_ys_ckt_add_"):
            link.set("data-function", "plant_rhs_jac")
            link.set("href", "#" + source_anchor("plant_rhs_jac"))
    return ET.tostring(root, encoding="unicode")


def _declared_svg(topology):
    port_width, gap = 244, 22
    n_columns = 4
    row_heights = [58 + 30 * math.ceil(len(net["ports"]) / n_columns) for net in topology["nets"]]
    svg = Svg(104 + sum(row_heights), topology["label"])
    svg.text(28, 38, f"申报接线 · {topology['label']}", size=22, bold=True)
    svg.text(28, 64, f"资料来源 {topology['source']}", size=14)
    y = 90
    for net, height in zip(topology["nets"], row_heights):
        group = svg.add("g", data_net=net["net"])
        svg.add("title", group).text = f"{net['net']} · {', '.join(net['ports'])}"
        svg.rect(26, y, 1148, height - 10, fill="#f4faf8", stroke="#d5e3df", parent=group)
        svg.text(44, y + 25, net["net"], size=16, bold=True, parent=group)
        for i, port in enumerate(net["ports"]):
            x = 44 + (i % n_columns) * (port_width + gap)
            top = y + 38 + (i // n_columns) * 30
            svg.rect(x, top, port_width, 26, stroke="#d5e3df", parent=group)
            short = port if len(port) <= 29 else port[:28] + "…"
            item = svg.add("g", group)
            svg.add("title", item).text = port
            svg.text(x + 8, top + 18, short, size=12, parent=item)
        y += height
    return ET.tostring(svg.root, encoding="unicode")


def _control_svg(bindings, connections):
    roles = {}
    for item in bindings:
        roles.setdefault(item["function"], item["role"])
    endpoints = {edge[end] for edge in connections for end in ("from", "to")}
    if endpoints - roles.keys():
        missing = "、".join(sorted(endpoints - roles.keys()))
        raise ValueError(f"控制信号连线需要先登记函数 {missing}")
    indices = {fn: i for i, fn in enumerate(f for f in roles if f in endpoints)}
    pairs = [(indices[edge["from"]], indices[edge["to"]]) for edge in connections]
    uses = Counter(pairs)
    forward = [k for k, (i, j) in enumerate(pairs) if j > i and (j != i + 1 or uses[i, j] > 1)]
    feedback = [k for k, (i, j) in enumerate(pairs) if j <= i]
    top_routes = {edge: lane for lane, edge in enumerate(reversed(forward))}
    bottom_routes = {edge: lane for lane, edge in enumerate(feedback)}
    step, box_width, box_height = 286, 188, 88
    top = 98 + 44 * len(top_routes)
    bottom = top + box_height
    width = max(650, 64 + box_width + (len(indices) - 1) * step)
    height = bottom + 48 + 44 * len(bottom_routes)
    svg = Svg(height, "申报的控制信号图")
    svg.root.set("viewBox", f"0 0 {width} {height}")
    svg.root.set("width", str(width))
    svg.root.set("aria-label", "申报的控制信号图")
    svg.root.find("rect").set("width", str(width))
    svg.root.find("title").text = "申报的控制信号图"
    svg.text(32, 34, "控制信号图 · 客户申报", size=21, bold=True)

    def left(i):
        return 32 + i * step

    for k, (edge, (i, j)) in enumerate(zip(connections, pairs)):
        group = svg.add("g", data_from=edge["from"], data_to=edge["to"], data_signal=edge["signal"])
        svg.add("title", group).text = f"{edge['from']} → {edge['to']} · {edge['signal']}"
        direct = k not in top_routes and k not in bottom_routes
        if direct:
            x0, x1 = left(i) + box_width, left(j) - 3
            line_y = top + box_height / 2
            svg.path(f"M{x0} {line_y}H{x1}", stroke=SIGNAL, arrow=True, parent=group)
            label_width = 13
        else:
            returning = k in bottom_routes
            lane = bottom_routes[k] if returning else top_routes[k]
            x0 = left(i) + box_width * .73 - 3 * (lane % 6)
            x1 = left(j) + box_width * .25 + 3 * (lane % 6)
            attach = bottom if returning else top
            line_y = attach + (38 + 44 * lane) * (1 if returning else -1)
            arrow_y = attach + (3 if returning else -3)
            svg.path(f"M{x0} {attach}V{line_y}H{x1}V{arrow_y}", stroke=SIGNAL, arrow=True, parent=group)
            label_width = max(12, int(abs(x0 - x1) / 7))
        label = _wrap(edge["signal"], label_width)
        if len(label) > 2:
            label = [label[0], label[1][:-1] + "…"]
        for n, line in enumerate(reversed(label)):
            svg.text((x0 + x1) / 2, line_y - 7 - 14 * n, line, size=12, color=SIGNAL,
                     anchor="middle", parent=group)

    for fn, i in indices.items():
        node = svg.add("g", data_function=fn)
        svg.add("title", node).text = f"{roles[fn]} · {fn}()"
        x = left(i)
        svg.rect(x, top, box_width, box_height, fill="#f4faf8", stroke=LINE, rx=6, parent=node)
        for n, line in enumerate(_wrap(roles[fn], 23)[:2]):
            svg.text(x + 12, top + 25 + n * 16, line, size=14, bold=True, parent=node)
        for n, line in enumerate(_wrap(f"{fn}()", 24)[:2]):
            svg.text(x + 12, top + 62 + n * 14, line, size=12, mono=True, color=SIGNAL, parent=node)
    return ET.tostring(svg.root, encoding="unicode")


def _json_block(data):
    return "```json\n" + json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n```"


def _markdown(review):
    topology = review["topology"]
    lines = [
        f"# {review['identity']['name']} · 客户模型审阅",
        "", f"快照版本 `{review['revision']}`",
        "", "## 模型身份与接线", "",
    ]
    evidence = [topology]
    if review["declared_topology"] and topology["status"] == "source_verified":
        evidence.append(review["declared_topology"])
    for item in evidence:
        basis = {"source_verified": "源码确认", "declared": "客户申报", "unknown": "待核对"}[item["status"]]
        lines.extend((f"**{basis} · {item['label']}** · {item['source']}", ""))
        if item["nets"]:
            lines.extend(f"- `{row['net']}` → {', '.join(row['ports'])}" for row in item["nets"])
            lines.append("")
    for key in ("diagram", "declared_diagram"):
        if key in review["artifacts"]:
            lines.extend(("", f"![电路与接线]({review['artifacts'][key]})"))
    if review["conflicts"]:
        lines.extend(("", "### 申报与源码差异", ""))
        lines.extend(f"- {item}" for item in review["conflicts"])

    lines.extend(("", "## 源码绑定", "", "源码位置来自快照静态检索。实际执行证据由仿真记录给出。", ""))
    for fn, item in review["sources"].items():
        roles = "、".join(item["roles"])
        if item["status"] == "definition_found":
            lines.append(f"- `{fn}()` · {roles} · `{item['path']}:{item['line']}` · SHA-256 `{item['sha256']}`")
        elif item["status"] == "ambiguous":
            candidates = "、".join(f"`{loc['path']}:{loc['line']}`" for loc in item["candidates"])
            lines.append(f"- `{fn}()` · {roles} · 找到多个定义 {candidates}")
        else:
            lines.append(f"- `{fn}()` · {roles} · 快照中未定位定义")
    if "control_diagram" in review["artifacts"]:
        lines.extend(("", "## 申报的控制信号", "",
                      f"![申报的控制信号图]({review['artifacts']['control_diagram']})", ""))
        lines.extend(
            f"- `{edge['from']}()` → `{edge['to']}()` · {edge['signal']}"
            for edge in review["declared_control_connections"]
        )

    lines.extend(("", "## 配置文件", "", _json_block(review["config"])))
    lines.extend(("", "## 有效参数和初始条件", ""))
    if review["effective"]["status"] == "source_verified":
        lines.append(_json_block(review["effective"]))
        lines.append("")
        for label, point in review["effective_sources"].items():
            lines.append(f"- `{label}` · `{point['path']}:{point['line']}` · `{point['excerpt']}`")
    else:
        lines.append("该 C 模型的有效值及初始状态仍需沿源码和实际运行路径核对。")
    for key, title in (
        ("declared_initial_conditions", "申报初始条件"),
        ("declared_code_bindings", "申报源码绑定"),
        ("parameter_evidence", "参数填写依据"),
        ("materials", "客户资料索引"),
        ("open_questions", "待确认项"),
    ):
        if review[key]:
            lines.extend(("", f"## {title}", "", _json_block(review[key])))
    if review["notes"]:
        lines.extend(("", "## 审阅记录", ""))
        lines.extend(f"- {note}" for note in review["notes"])
    lines.extend(("", "## 快照文件", ""))
    lines.extend(f"- `{p}` · SHA-256 `{m['sha256']}`" for p, m in review["files"].items())
    return "\n".join(lines) + "\n"


def write_review(snapshot: Path, out: Path, binding: dict, revision: str) -> dict:
    """Describe the code and declared model without running customer code."""
    snapshot = snapshot.resolve()
    raw_files = _read_snapshot(snapshot)
    config = _read_config(raw_files[CONFIG])
    model = binding.get("model_source") or MODEL
    controller = binding.get("controller_source") or CONTROLLER
    template = _known_plant(model, raw_files)
    include_dirs = [Path(model).parent, Path("."), *map(Path, binding.get("include_dirs", []))]
    included = next((path for folder in include_dirs if (path := (folder / CONTROLLER).as_posix()) in raw_files), None)
    known_controller = _template_digest(raw_files.get(included, b"")) == TEMPLATE_CONTROLLER_SHA
    name = binding.get("name") or config.get("project_name") or snapshot.name
    if not isinstance(name, str):
        name = snapshot.name
    sources = _source_bindings(raw_files, model, controller, binding, template)
    declaration = binding.get("topology")
    declared = dict(declaration, status="declared") if declaration and declaration.get("nets") else None
    unknown = {"status": "unknown", "id": "", "label": "待核对拓扑",
               "source": "快照未匹配已审阅源码，资料中未提供申报网表", "nets": []}
    topology = _verified_topology(model, sources) if template else (declared or unknown)
    effective_sources = {}
    if template:
        model_text = raw_files[model].decode("utf-8")
        effective = _effective(config, model_text, known_controller)
        effective_sources = _template_source_points(model, raw_files[model], model_text)
        effective["plant"]["mosfet"] = _mosfet_defaults(effective, effective_sources)
        notes = [
            "初始状态对应原模板冷启动。运行记录可提供调用和波形证据。",
            "PWM0 ZERO 触发电压 SOC0 和电流 SOC1。SOC1 转换完成后进入 ADCINT0，读取两路采样值。",
            "模拟 ISR 在 EOC 执行回调，外设写入按配置延时提交到 PWM 影子寄存器，"
            "占空比在 PWM0 ZERO 装载后经互补死区输出 GH 和 GL。",
        ]
        if known_controller and effective["mode"] == "closed-loop":
            notes.append("原 2P2Z 补偿器用 Vref − Vout 计算占空比。电感电流参与独立比较器过流保护。")
        if controller != included and included in raw_files:
            notes.append(f"{model} 按相对包含路径读取 {included}，申报控制文件为 {controller}。")
        if config.get("fra") and isinstance(config["fra"], dict) and config["fra"].get("enabled"):
            notes.append("此审阅覆盖时域启动。配置中的 fra 段仅保留客户输入。")
    else:
        effective = dict.fromkeys(("initial_conditions", "plant", "pwm", "adc", "isr", "simulation", "controller"))
        effective["status"] = "unverified"
        notes = ["自定义模型展示配置、申报资料和可定位的源码。有效参数及状态以具体 C 实现为准。"]
    artifacts = {"review": "review.md", "review_json": "review.json"}
    initial = binding.get("initial_conditions") or []
    code_bindings = binding.get("code_bindings") or []
    control_connections = binding.get("control_connections") or []
    conflicts = []
    if template:
        conflicts.extend(_topology_conflicts(topology, declared))
        conflicts.extend(_initial_conflicts(effective["initial_conditions"], initial))
    blocking = list(conflicts)
    if template and controller != included:
        blocking.append(f"已选控制源码 {controller} 与模型实际包含的头文件 {included or '未在快照中找到'} 不一致")
    if template and binding.get("model_function") not in (None, "", "plant_rhs_jac"):
        blocking.append("已选模型函数与原模板实际绑定的 plant_rhs_jac 不一致")
    if template and known_controller and effective["mode"] == "closed-loop":
        if binding.get("controller_function") not in (None, "", "USER_CTRL_Run"):
            blocking.append("已选控制函数与原模板实际调用的 USER_CTRL_Run 不一致")
    review = {
        "schema": "sim_ys.customer-review.v1", "revision": revision,
        "identity": {"name": name, "kind": "step_by_step" if template else "customer_c",
                     "model_source": model, "controller_source": controller},
        "scenario": binding.get("scenario") or "",
        "output_signal": binding.get("output_signal") or "vout_v",
        "schematic_png": binding.get("schematic_png") or None,
        "config": config, "topology": topology, "declared_topology": declared,
        "effective": effective, "effective_sources": effective_sources, "sources": sources,
        "files": {p: {"sha256": _digest(raw)} for p, raw in raw_files.items()},
        "parameter_evidence": binding.get("parameter_evidence") or {},
        "declared_initial_conditions": initial,
        "declared_code_bindings": code_bindings,
        "declared_control_connections": control_connections,
        "materials": binding.get("materials") or [],
        "open_questions": binding.get("open_questions") or [],
        "conflicts": conflicts, "blocking_issues": blocking,
        "notes": notes, "artifacts": artifacts,
    }
    out.mkdir(parents=True, exist_ok=True)
    if template or declared:
        artifacts["diagram"] = "schematic.svg"
        svg = _circuit_svg(review) if template else _declared_svg(declared)
        (out / artifacts["diagram"]).write_text(svg, encoding="utf-8")
    if template and declared:
        artifacts["declared_diagram"] = "declared-schematic.svg"
        (out / artifacts["declared_diagram"]).write_text(_declared_svg(declared), encoding="utf-8")
    if control_connections:
        artifacts["control_diagram"] = "control.svg"
        (out / artifacts["control_diagram"]).write_text(
            _control_svg(code_bindings, control_connections), encoding="utf-8"
        )
    write_json(out / artifacts["review_json"], review)
    (out / artifacts["review"]).write_text(_markdown(review), encoding="utf-8")
    return review
