"""Self-contained customer review page for a frozen, agent-prepared intake."""

import base64
import html
import json

from .customer_intake import blocking_items

STATUS = {
    "observed": "资料已给出",
    "derived": "Agent 推算",
    "default": "沿用模板",
    "unknown": "待补信息",
    "source_verified": "已核对模型源码",
    "declared": "Agent 按资料申报",
}
NAMES = {
    "vin_v": "输入电压",
    "vref_target_v": "目标输出",
    "l_h": "电感",
    "r_l_ohm": "电感串联电阻",
    "c_out_f": "输出电容",
    "r_esr_ohm": "电容串联电阻",
    "r_load_init_ohm": "初始负载",
    "r_load_step_ohm": "阶跃后负载",
    "load_step_t_s": "负载切换时刻",
    "coss_f": "MOS 输出电容",
    "mosfet_g_on_s": "MOS 导通电导",
    "f_sw_hz": "开关频率",
    "clk_hz": "PWM 时基",
    "adc_vout_span_v": "电压采样量程",
    "adc_il_span_a": "电流采样量程",
    "ocp_limit_a": "过流阈值",
    "isr_exec_delay_s": "中断执行延时",
    "deadband_red_ns": "上升沿死区",
    "deadband_fed_ns": "下降沿死区",
    "softstart_time_s": "软启动时间",
    "t_stop_s": "仿真结束时间",
    "duty_min": "最小占空比",
    "duty_max": "最大占空比",
    "switch_node_v": "开关节点电压",
    "inductor_current_a": "电感电流",
    "capacitor_voltage_v": "输出电容电压",
    "reference_before_timer_v": "控制器参考电压起点",
    "output_voltage_v": "输出端电压",
    "duty_command_pu": "PWM 初始占空比",
    "load_ohm_at_t0": "初始负载",
    "t0_s": "起始时间",
    "controller_reset_state": "控制器复位状态",
}
GROUPS = {
    "plant": "功率电路",
    "dsp_peripherals": "数字控制与保护",
    "simulation": "仿真条件",
    "fra": "频域配置",
    "initial_conditions": "启动状态",
    "pwm": "PWM",
    "adc": "ADC",
    "isr": "ISR",
    "controller": "控制器",
}


def esc(x):
    return html.escape(str(x), quote=True)


def value(v):
    if v is None:
        return "未核实"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def flatten(obj, prefix=""):
    for k, v in obj.items():
        path = prefix + "." + k if prefix else k
        if isinstance(v, dict) and v:
            yield from flatten(v, path)
        else:
            yield path, v


def quantity(key, v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return value(v)
    if key in {"duty_min", "duty_max", "open_loop_duty"} or key.endswith("_pu"):
        return f"{100 * v:g} %"
    if key == "mosfet_g_on_s":
        return f"{v:g} S"
    unit = {
        "s": "s",
        "f": "F",
        "h": "H",
        "hz": "Hz",
        "v": "V",
        "a": "A",
        "ohm": "Ω",
        "ns": "ns",
    }.get(key.rsplit("_", 1)[-1])
    if key == "load_ohm_at_t0":
        unit = "Ω"
    if not unit:
        return value(v)
    if v and unit != "ns":
        for factor, prefix in (
            (1e6, "M"),
            (1e3, "k"),
            (1, ""),
            (1e-3, "m"),
            (1e-6, "µ"),
            (1e-9, "n"),
            (1e-12, "p"),
        ):
            if abs(v) >= factor:
                return f"{v / factor:g} {prefix}{unit}"
    return f"{v:g} {unit}"


def table(head, rows):
    return (
        '<div class="scroll"><table><thead><tr>'
        + "".join("<th>" + esc(x) + "</th>" for x in head)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join("<td>" + cell + "</td>" for cell in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def section(title, body):
    return "<section><h2>" + esc(title) + "</h2>" + body + "</section>"


def inline_svg(out, filename, label):
    if not filename or not (out / filename).is_file():
        return ""
    encoded = base64.b64encode((out / filename).read_bytes()).decode("ascii")
    return (
        '<img alt="' + esc(label) + '" src="data:image/svg+xml;base64,' + encoded + '">'
    )


def write_page(out, review, binding):
    config = review["config"]
    topo = review["topology"]
    name = binding["name"]
    blocks = []
    questions = blocking_items(review, binding)
    if questions:
        blocks.append(
            section(
                "请先核对这些问题",
                "<ul>"
                + "".join("<li>" + esc(v) + "</li>" for v in questions)
                + "</ul>",
            )
        )
    ts = topo.get("status", "unknown")
    desc = (
        "<p>"
        + esc(topo.get("label") or "拓扑待核对")
        + " · "
        + esc(STATUS.get(ts, ts))
        + "</p>"
    )
    desc += inline_svg(out, review["artifacts"].get("diagram"), "当前模型接线")
    if binding.get("schematic_png"):
        path = out / "snapshot" / binding["schematic_png"]
        image = base64.b64encode(path.read_bytes()).decode("ascii")
        desc += (
            "<details open><summary>客户提供的原理图 · "
            + esc(binding["schematic_png"])
            + '</summary><img alt="客户原理图" src="data:image/png;base64,'
            + image
            + '"></details>'
        )
    if topo.get("nets"):
        desc += table(
            ["网络", "相连端口"],
            [(esc(n["net"]), esc("、".join(n["ports"]))) for n in topo["nets"]],
        )
    if topo.get("source"):
        desc += "<p>依据 · " + esc(value(topo["source"])) + "</p>"
    declared = review.get("declared_topology")
    if declared and ts == "source_verified":
        desc += (
            "<details><summary>查看 Agent 从资料中读出的接线</summary><p>"
            + esc(declared["source"])
            + "</p>"
            + table(
                ["网络", "器件端口"],
                [(esc(n["net"]), esc("、".join(n["ports"]))) for n in declared["nets"]],
            )
            + "</details>"
        )
    blocks.append(section("这次模拟的电路", desc))
    controls = []
    for b in binding["code_bindings"]:
        controls.append(
            tuple(
                esc(b[k]) for k in ("role", "function", "inputs", "outputs", "source")
            )
        )
    body = (
        table(["作用", "函数", "输入", "输出", "Agent 引用的依据"], controls)
        if controls
        else ""
    )
    body = (
        inline_svg(
            out, review["artifacts"].get("control_diagram"), "按资料接入的控制信号"
        )
        + body
    )
    funcs = review.get("sources", {})
    for fn, s in funcs.items():
        where = str(s.get("path") or "未定位") + (
            ":" + str(s["line"]) if s.get("line") else ""
        )
        roles = "、".join(s.get("roles", []))
        body += (
            "<details><summary><code>"
            + esc(fn)
            + "</code> · "
            + esc(roles)
            + " · "
            + esc(where)
            + "</summary><pre>"
            + esc(s.get("excerpt") or "未定位到函数定义")
            + "</pre></details>"
        )
    blocks.append(
        section(
            "接入了哪些代码",
            body
            + "<p>以上为送审时定位的绑定。运行记录会另列实际进入的函数及次数。</p>",
        )
    )
    entries = review.get("effective", {})
    ini = binding.get("initial_conditions", [])
    body = (
        table(
            ["Agent 申报的初始状态", "值", "单位", "依据类别", "依据"],
            [
                (
                    esc(NAMES.get(i["name"], i["name"])),
                    esc(value(i["value"])),
                    esc(i["unit"]),
                    esc(STATUS.get(i["status"], i["status"])),
                    esc(i["source"]),
                )
                for i in ini
            ],
        )
        if ini
        else ""
    )
    if entries.get("initial_conditions"):
        body += (
            "<details><summary>核对模型源码中的启动值</summary>"
            + table(
                ["设置", "生效值"],
                [
                    (esc(NAMES.get(k, k)), esc(quantity(k, v)))
                    for k, v in entries["initial_conditions"].items()
                    if v is not None
                ],
            )
            + "</details>"
        )
    elif not body:
        body = (
            "<p>当前资料不足以核实模型内部的启动状态，请 Agent 核对模型初始化函数。</p>"
        )
    blocks.append(section("仿真从什么状态开始", body))
    ev = binding["parameter_evidence"]
    groups = {}
    for field, v in flatten(config):
        if field.startswith("$"):
            continue
        parts = field.split(".")
        group = parts[0] if len(parts) > 1 else "工程"
        e = ev.get(field, {})
        row = (
            esc(NAMES.get(parts[-1], parts[-1])) + "<small>" + esc(field) + "</small>",
            esc(quantity(parts[-1], v)),
            esc(STATUS.get(e.get("status"), "配置已填，来源未标注")),
            esc(e.get("source", "")),
        )
        groups.setdefault(group, []).append(row)
    blocks.append(
        section(
            "Agent 填入的参数及依据",
            "".join(
                "<details"
                + (" open" if k == "plant" else "")
                + "><summary>"
                + esc(GROUPS.get(k, k))
                + "</summary>"
                + table(
                    ["参数", "配置值", "依据类别", "来源或计算过程"],
                    rows,
                )
                + "</details>"
                for k, rows in groups.items()
            ),
        )
    )
    if entries.get("status") == "source_verified":
        values = []
        for group in ("pwm", "adc", "isr", "controller", "protection", "simulation"):
            for k, v in flatten(entries.get(group) or {}):
                if v is not None:
                    values.append(
                        (
                            esc(GROUPS.get(group, group)),
                            esc(k),
                            esc(quantity(k.rsplit(".", 1)[-1], v)),
                        )
                    )
        blocks.append(
            section(
                "实际生效的外设与控制设置",
                "<details><summary>展开采样、控制和保护明细</summary>"
                + table(["模块", "源码设置", "生效值"], values)
                + "</details>",
            )
        )
    if binding["materials"]:
        blocks.append(
            section(
                "Agent 使用的资料",
                table(
                    ["编号", "资料", "位置"],
                    [
                        tuple(esc(m[k]) for k in ("id", "label", "location"))
                        for m in binding["materials"]
                    ],
                ),
            )
        )
    if review.get("notes"):
        blocks.append(
            section(
                "模型说明",
                "<ul>"
                + "".join("<li>" + esc(value(v)) + "</li>" for v in review["notes"])
                + "</ul>",
            )
        )
    rev = review["revision"]
    head = (
        "核对后，在对话中告诉 Agent“按此版本运行”。"
        if not questions
        else "请把以上待补项一次回复给 Agent，更新后的接线和参数会展示在同一模板中。"
    )
    page = (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'"><title>"""
        + esc(name)
        + """ · 模型送审</title><style>
*{box-sizing:border-box}body{margin:0;color:#18343a;background:#f7faf9;font:16px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}main,header>div{max-width:1160px;margin:auto;padding:18px 24px}header,section{background:white;border-bottom:1px solid #dbe6e3}header{color:#126b61}h1{font-size:clamp(24px,4vw,40px);margin:18px 0 6px}h2{font-size:20px;margin:0 0 12px}p{margin:8px 0;overflow-wrap:anywhere}section{padding:22px;margin:18px 0;border:1px solid #dbe6e3;border-radius:6px}img{display:block;width:100%;height:auto}details{margin:9px 0}summary{cursor:pointer;color:#15675e;overflow-wrap:anywhere}td,th{text-align:left;vertical-align:top;padding:8px 12px;border-bottom:1px solid #e1eae7}th{font-size:14px;background:#f2f7f5}.scroll{width:100%;overflow:auto}table{width:100%;border-collapse:collapse}small{display:block;color:#506464;font:12px/1.5 monospace}pre{padding:12px;background:#f4f7f6;overflow:auto}code{overflow-wrap:anywhere}footer{margin:22px 0;color:#496066}</style><header><div><strong>SIM_YS</strong>　模型工作台 / 客户工程送审</div></header><main><h1>"""
        + esc(name)
        + """</h1><p>"""
        + (esc(binding["scenario"]) + "</p><p>" if binding["scenario"] else "")
        + esc(head)
        + "　本次观察通道 <code>"
        + esc(binding["output_signal"])
        + "</code>"
        + """</p><p><small>送审版本 """
        + esc(rev)
        + """</small></p>"""
        + "".join(blocks)
        + "</main></html>"
    )
    (out / "review.html").write_text(page, encoding="utf-8")


def catalog_page(directory):
    rows = []
    for entry in sorted(
        directory.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True
    ):
        if len(entry.stem) != 64 or any(
            c not in "abcdef0123456789" for c in entry.stem
        ):
            continue
        info = json.loads(entry.read_text())
        rows.append(
            '<li><a href="/customer-reviews/'
            + entry.stem
            + '">'
            + esc(info["name"])
            + "</a> <small>"
            + entry.stem[:12]
            + "</small></li>"
        )
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>客户模型送审 · SIM_YS</title><style>body{max-width:850px;margin:6vh auto;padding:22px;color:#19373b;font:17px/1.8 system-ui}a{color:#09675e}li{border-bottom:1px solid #dbe6e2;padding:8px}small{color:#52666a}</style>"
        '<a href="/">SIM_YS 模型工作台</a><h1>客户模型送审</h1>'
        + (
            "<ul>" + "".join(rows) + "</ul>"
            if rows
            else "<p>客户 Agent 发布审阅页后，可以在这里核对接线、源码和初始参数。</p>"
        )
        + "</html>"
    )
