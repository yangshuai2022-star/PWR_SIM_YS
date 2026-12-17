"""Render the synchronous Buck review as an inline or standalone SVG."""

import math
from xml.etree import ElementTree as ET

INK = "#19323c"
MUTED = "#46616b"
SIGNAL = "#006f70"
BORDER = "#c9d8da"
PANEL = "#f4f9f9"
SANS = "PingFang SC, Hiragino Sans GB, Noto Sans CJK SC, sans-serif"
MONO = "Menlo, Consolas, monospace"


def _number(value):
    return f"{value:.5g}"


def _quantity(value, unit):
    return f"{_number(value)} {unit}"


class _Svg:
    def __init__(self, wiring):
        self.root = ET.Element("svg", {
            "xmlns": "http://www.w3.org/2000/svg",
            "viewBox": "0 0 1440 1080", "width": "1440", "height": "1080",
            "lang": "zh-CN", "aria-label": "同步 Buck 功率回路、端口连接、数字控制环和采样时序"
        })
        self.ports = {row["net"]: " · ".join(row["ports"]) for row in wiring}
        self.el("rect", x=0, y=0, width=1440, height=1080, fill="white")
        style = self.el("style")
        style.text = (
            "svg a[data-function] {cursor:pointer} "
            "svg a[data-function]:focus, svg a[data-function]:hover "
            "{outline:2px solid #006f70;outline-offset:2px}"
        )
        defs = self.el("defs")
        for name, color in [("signal", SIGNAL), ("power", INK), ("axis", MUTED)]:
            arrow = self.el("marker", defs, id=f"buck-arrow-{name}", viewBox="0 0 9 10",
                            refX=8, refY=5, markerWidth=9, markerHeight=10,
                            markerUnits="userSpaceOnUse", orient="auto")
            self.el("path", arrow, d="M0 0L9 5L0 10Z", fill=color)

    def el(self, tag, parent=None, **attr):
        parent = self.root if parent is None else parent
        return ET.SubElement(parent, tag, {
            key.replace("_", "-"): str(value) for key, value in attr.items()
        })

    def text(self, x, y, label, *, size=17, color=INK, weight=400,
             anchor="start", mono=False, parent=None):
        self.el("text", parent, x=x, y=y, fill=color, font_family=MONO if mono else SANS,
                font_size=size, font_weight=weight, text_anchor=anchor).text = label

    def line(self, path, *, color=INK, width=2, dash=None, arrow=None, parent=None):
        item = self.el("path", parent, d=path, fill="none", stroke=color,
                       stroke_width=width, stroke_linecap="round", stroke_linejoin="round")
        if dash is not None:
            item.set("stroke-dasharray", dash)
        if arrow is not None:
            item.set("marker-end", f"url(#buck-arrow-{arrow})")

    def rect(self, x, y, width, height, *, fill=PANEL, stroke=BORDER, parent=None):
        self.el("rect", parent, x=x, y=y, width=width, height=height, rx=6,
                fill=fill, stroke=stroke, stroke_width=1.2)

    def dot(self, x, y, *, radius=3.4, color=INK):
        self.el("circle", cx=x, cy=y, r=radius, fill=color)

    def net(self, x, y, name, *, anchor="start", signal=False):
        group = self.el("g", data_net=name)
        if name in self.ports:
            self.el("title", group).text = f"{name} · {self.ports[name]}"
        self.text(x, y, name, size=15, color=SIGNAL if signal else INK, weight=600,
                  anchor=anchor, mono=True, parent=group)

    def source(self, name, parent=None):
        link = self.el("a", parent, href=f"#source-{name}", data_function=name)
        self.el("title", link).text = f"查看 {name}() 源码"
        return link

    def function(self, x, y, name, *, size=15, parent=None):
        self.text(x, y, f"{name}()", size=size, color=SIGNAL, weight=550, mono=True, parent=parent)


def _mos_cell(svg, cfg, part, mid_y):
    """Place drain at the top and source at the bottom of each NMOS cell."""
    top = mid_y - 53
    bottom = mid_y + 52
    svg.line(f"M245 {top}H379 M245 {bottom}H379")
    for x in (245, 304):
        svg.dot(x, top)
        svg.dot(x, bottom)
    svg.line(f"M245 {top}v32h-13 M245 {bottom}v-32h-13")
    svg.line(f"M232 {mid_y-21}v12 m0 5v9 m0 5v12 M219 {mid_y-20}v40")
    svg.line(f"M232 {mid_y}h13v20 m-7 -23 -5 3 5 3")
    svg.text(254, mid_y - 28, "D", size=13, color=MUTED, mono=True)
    svg.text(254, mid_y + 39, "S", size=13, color=MUTED, mono=True)

    gate = "GH" if part == "qh" else "GL"
    svg.line(f"M169 {mid_y}H219", color=SIGNAL, arrow="signal")
    svg.net(161, mid_y + 5, gate, anchor="end", signal=True)
    svg.text(199, mid_y - 44, f"{part.upper()}  NMOS", size=16, weight=650, anchor="end")
    resistance = _quantity(cfg[f"{part}_ron_ohm"] * 1000, "mΩ")
    svg.text(199, mid_y - 23, f"RDS(on) {resistance}",
             size=13, color=MUTED, anchor="end")

    svg.line(f"M304 {top}V{mid_y-10}m-10 0h20 m-10 25V{bottom}")
    svg.el("path", d=f"M294 {mid_y+15}l10 -22 10 22z",
           fill="white", stroke=INK, stroke_width=2, stroke_linejoin="round")
    svg.text(320, mid_y - 7, "S → D", size=12, color=MUTED)
    svg.text(319, mid_y + 20, f"Vf {_quantity(cfg[f'{part}_vf_v'], 'V')}",
             size=10.5, color=MUTED)
    svg.line(f"M379 {top}V{mid_y-4}m-12 0h24 m-24 8h24 M379 {mid_y+4}V{bottom}")
    svg.text(395, mid_y - 7, "Coss", size=12, color=MUTED)
    svg.text(395, mid_y + 12, _quantity(cfg[f"{part}_coss_pf"], "pF"), size=12, color=MUTED)


def _power(svg, cfg):
    svg.text(55, 114, "功率回路", size=25, weight=650)
    svg.text(873, 114, "体二极管标注正向电流 S → D", size=15, color=MUTED, anchor="end")

    # Drain/source terminals share the same external nets as Coss and the diode.
    svg.line("M86 285V154H245V177 M86 333V472H792 M245 282V333 M245 438V472")
    svg.el("circle", cx=86, cy=309, r=24, fill="white", stroke=INK, stroke_width=2)
    svg.line("M80 299H92 M86 293V305 M80 319H92")
    svg.net(130, 146, "VIN")
    svg.text(121, 314, _quantity(cfg["vin_v"], "V"), size=17, weight=600)
    _mos_cell(svg, cfg, "qh", 230)
    _mos_cell(svg, cfg, "ql", 386)

    svg.line("M245 309H449")
    svg.dot(245, 309)
    svg.net(402, 298, "SW", anchor="middle")
    svg.line("M449 309a14 14 0 0 1 28 0a14 14 0 0 1 28 0"
             "a14 14 0 0 1 28 0a14 14 0 0 1 28 0H575")
    svg.el("rect", x=575, y=300, width=62, height=18, fill="white", stroke=INK, stroke_width=2)
    svg.line("M637 309H792")
    svg.text(505, 278, f"Lf {_quantity(cfg['l_uh'], 'µH')}", size=16, weight=600, anchor="middle")
    svg.text(606, 278, f"DCR {_quantity(cfg['l_dcr_ohm'] * 1000, 'mΩ')}",
             size=15, color=MUTED, anchor="middle")
    svg.line("M475 341H550", arrow="power")
    svg.text(510, 365, "iL", size=15, weight=600, anchor="middle", mono=True)
    svg.line("M511 374V398H550", color=SIGNAL, dash="4 5", arrow="signal")
    svg.net(558, 403, "IL_SENSE", signal=True)

    svg.net(702, 295, "VOUT")
    svg.line("M753 309V249H826", color=SIGNAL, dash="4 5", arrow="signal")
    svg.dot(753, 309)
    svg.net(833, 254, "VFB", signal=True)
    svg.line("M691 309V340 M691 370V411 m-13 0h26 m-26 8h26 M691 419V472")
    svg.el("rect", x=683, y=340, width=16, height=30, fill="white", stroke=INK, stroke_width=2)
    svg.text(708, 353, "ESR", size=13, color=MUTED)
    svg.text(708, 371, _quantity(cfg["c_esr_ohm"] * 1000, "mΩ"), size=14, color=MUTED)
    svg.text(708, 415, "Cout", size=15, weight=600)
    svg.text(708, 435, _quantity(cfg["c_uf"], "µF"), size=15)
    svg.line("M792 309V366 M792 407V472")
    svg.el("rect", x=784, y=366, width=16, height=41, fill="white", stroke=INK, stroke_width=2)
    svg.text(809, 371, "Rload", size=15, weight=600)
    svg.text(809, 393, f"{_number(cfg['r_start_ohm'])} → {_quantity(cfg['r_end_ohm'], 'Ω')}", size=14)
    svg.text(809, 413, f"t = {_quantity(cfg['step_ms'], 'ms')}", size=13, color=MUTED)
    for x, y in [(691, 309), (691, 472), (245, 472)]:
        svg.dot(x, y)
    svg.line("M245 472v8 m-11 0h22 m-18 5h14 m-11 5h8")
    svg.net(263, 491, "0")

    for x, name, label in [(55, "plant_rhs_jac", "状态方程"),
                           (458, "plant_signals", "仿真传感信号")]:
        link = svg.source(name)
        svg.rect(x, 513, 393, 37, parent=link)
        svg.function(x + 12, 537, name, parent=link)
        svg.text(x + 380, 537, label, size=14, color=MUTED, anchor="end", parent=link)


def _connections(svg, cfg):
    svg.text(937, 114, "端口连接", size=25, weight=650)
    svg.rect(934, 138, 452, 412, fill="white")
    svg.text(951, 169, "网名", size=15, weight=650)
    svg.text(1044, 169, "连接端口", size=15, weight=650)
    signal_nets = {"GH", "GL", "VFB", "IL_SENSE"}
    for index, (net, ports) in enumerate(svg.ports.items()):
        y = 204 + index * 37
        svg.line(f"M950 {y-22}H1371", color=BORDER, width=1)
        svg.text(951, y, net, size=14, color=SIGNAL if net in signal_nets else INK,
                 mono=True, weight=650)
        svg.text(1044, y, ports, size=14, color=MUTED)

    svg.rect(950, 502, 421, 33)
    svg.text(963, 524, f"仿真时长 {_quantity(cfg['stop_ms'], 'ms')}", size=14, color=INK)
    svg.text(1358, 524, f"设定频率 {_quantity(cfg['fs_khz'], 'kHz')}",
             size=14, color=INK, anchor="end")


def _control(svg, cfg):
    svg.text(55, 604, "数字控制环", size=25, weight=650)
    svg.text(1385, 604, "电压负反馈 · PWM0 同步采样",
             size=15, color=MUTED, anchor="end")
    svg.net(55, 669, "VFB", signal=True)
    svg.net(55, 732, "IL_SENSE", signal=True)
    svg.line("M55 684H141", color=SIGNAL, arrow="signal")
    svg.line("M55 743H141", color=SIGNAL, arrow="signal")
    adc = svg.source("dsp_adc_read_phys")
    svg.rect(146, 644, 233, 119, parent=adc)
    svg.text(161, 673, "ADC 采样与量化", size=19, weight=650, parent=adc)
    svg.text(161, 696, f"SOC0 · 12 位 · 0–{_quantity(cfg['adc_span_v'], 'V')}",
             size=15, color=MUTED, parent=adc)
    svg.text(161, 719, "SOC1 · 电流采样", size=15, color=MUTED, parent=adc)
    svg.function(161, 744, "dsp_adc_read_phys", size=13, parent=adc)
    svg.line("M379 697H409", color=SIGNAL, arrow="signal")

    svg.el("circle", cx=433, cy=697, r=20, fill="white", stroke=SIGNAL, stroke_width=2)
    svg.text(425, 698, "−", size=12, color=SIGNAL, anchor="end")
    svg.text(433, 689, "+", size=12, color=SIGNAL, anchor="middle")
    svg.text(441, 705, "Σ", size=15, weight=600, anchor="middle")
    svg.text(433, 635, f"VREF 目标 {_quantity(cfg['vref_v'], 'V')}",
             size=15, color=MUTED, anchor="middle")
    svg.line("M433 642V673", color=SIGNAL, arrow="signal")
    svg.line("M454 697H503", color=SIGNAL, arrow="signal")
    svg.text(480, 685, "e [V]", size=13, color=MUTED, anchor="middle", mono=True)

    is_pi = cfg["controller"] == "pi"
    name = "sim_pi_step" if is_pi else "USER_CTRL_Run"
    ctrl = svg.source(name)
    svg.rect(508, 644, 262, 119, parent=ctrl)
    svg.text(523, 673, "离散 PI" if is_pi else "2P2Z 补偿器 H(z)", size=19, weight=650, parent=ctrl)
    if is_pi:
        svg.text(523, 697, f"Kp {_quantity(cfg['kp'], 'pu/V')}", size=14, color=MUTED, parent=ctrl)
        svg.text(523, 719, f"Ki {_quantity(cfg['ki'], 'pu/(V·s)')}", size=14, color=MUTED, parent=ctrl)
    else:
        svg.text(523, 707, "100 kHz 模板系数", size=15, color=MUTED, parent=ctrl)
    svg.function(523, 745, name, parent=ctrl)
    svg.line("M771 697H800", color=SIGNAL, arrow="signal")

    limits = svg.source(name)
    svg.rect(804, 644, 188, 119, parent=limits)
    svg.text(819, 673, "占空比限幅", size=19, weight=650, parent=limits)
    svg.text(819, 707, f"{_number(cfg['duty_min'])} ≤ D ≤ {_number(cfg['duty_max'])}",
             size=15, color=MUTED, parent=limits)
    svg.line("M821 741h16l23 -14h16", color=SIGNAL, width=1.6, parent=limits)
    svg.line("M993 697H1022", color=SIGNAL, arrow="signal")

    pwm = svg.source("dsp_pwm_set_pcmd")
    svg.rect(1026, 644, 275, 119, parent=pwm)
    svg.text(1041, 673, "PWM0 与互补死区", size=19, weight=650, parent=pwm)
    svg.text(1041, 707, f"ZERO 装载 · RED / FED {_quantity(cfg['dead_ns'], 'ns')}",
             size=15, color=MUTED, parent=pwm)
    svg.function(1041, 745, "dsp_pwm_set_pcmd", parent=pwm)
    svg.line("M1301 697H1328 V674H1350", color=SIGNAL, arrow="signal")
    svg.line("M1328 697V720H1350", color=SIGNAL, arrow="signal")
    svg.dot(1328, 697, color=SIGNAL)
    svg.net(1359, 679, "GH", signal=True)
    svg.net(1359, 725, "GL", signal=True)

    svg.line("M267 763V806H501", color=SIGNAL, dash="4 5", arrow="signal")
    svg.text(280, 794, "SOC1 EOC → ADCINT0", size=15, color=MUTED)
    isr = svg.source("fast_adc_isr")
    svg.rect(508, 786, 262, 37, parent=isr)
    svg.function(523, 810, "fast_adc_isr", parent=isr)
    svg.line("M642 785V767", color=SIGNAL, dash="4 5", arrow="signal")


def _timing(svg, cfg):
    clock_hz = 200e6
    prd = math.floor(clock_hz / (2000 * cfg["fs_khz"]) + 0.5)
    period_us = 2e6 * prd / clock_hz
    acquisition_us = cfg["adc_acq_us"]
    conversion_us = cfg["adc_conv_us"]
    delay_us = cfg["isr_us"]
    eoc_us = acquisition_us + conversion_us
    shadow_us = eoc_us + delay_us

    # ISR commit wins a simultaneous event at a later ZERO, after the initial trigger.
    load_us = period_us * max(1, math.ceil((shadow_us - 1e-9) / period_us))
    svg.text(55, 886, "采样到占空比生效的时序", size=25, weight=650)
    svg.text(1385, 886, f"周期 {_quantity(period_us, 'µs')} · TBPRD {prd:,} · 由配置推导",
             size=15, color=MUTED, anchor="end")
    stages = [
        (0, "ZERO 触发 SOC0 / SOC1", f"采集 {_quantity(acquisition_us, 'µs')} · 转换 {_quantity(conversion_us, 'µs')}"),
        (eoc_us, "SOC1 EOC 触发 ADCINT0", "执行 fast_adc_isr()"),
        (shadow_us, "提交 PWM 影子占空比", f"ISR 写入延时 {_quantity(delay_us, 'µs')}"),
        (load_us, "ZERO 装载影子值", "有效占空比进入互补 PWM"),
    ]
    x1, x2, y = 66, 1374, 933
    svg.line(f"M{x1} {y}H{x2+8}", color=MUTED, width=1.3, arrow="axis")
    for index, (time, title, detail) in enumerate(stages):
        x = x1 + (x2 - x1) * time / load_us
        svg.line(f"M{x:.2f} {y-7}v14", color=SIGNAL, width=2)
        left = 55 + index * 337
        svg.rect(left, 958, 319, 87, fill="white")
        svg.text(left + 13, 982, _quantity(time, "µs"), size=16, color=SIGNAL, weight=650, mono=True)
        svg.text(left + 13, 1007, title, size=16, weight=600)
        svg.text(left + 13, 1028, detail, size=14, color=MUTED)


def diagram(config, wiring):
    """Draw the power and control bindings for the reviewed configuration."""
    svg = _Svg(wiring)
    svg.text(55, 52, "同步 Buck · 模型审查", size=36, weight=650)
    svg.line("M55 76H1385 M906 96V550 M55 568H1385 M55 849H1385",
             color=BORDER, width=1.15)
    _power(svg, config)
    _connections(svg, config)
    _control(svg, config)
    _timing(svg, config)
    return ET.tostring(svg.root, encoding="unicode")
