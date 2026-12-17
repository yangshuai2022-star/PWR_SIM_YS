"""Render the validated project netlist and control graph as an SVG."""

import re
import unicodedata
from collections import defaultdict
from xml.etree import ElementTree as ET

INK = "#19343b"
MUTED = "#4d6469"
SIGNAL = "#08766a"
LINE = "#d5e3df"
SANS = "system-ui, PingFang SC, Microsoft YaHei, sans-serif"
MONO = "Menlo, Consolas, monospace"
WIDTH = 1200
SPECS = {
    "vdc": (("v", "", "V"),),
    "mosfet": (("ron_ohm", "RDS(on)", "Ω"), ("coss_pf", "Coss", "pF"), ("vf_v", "Vf", "V")),
    "diode": (("vf_v", "Vf", "V"), ("ron_ohm", "Ron", "Ω")),
    "inductor": (("l_uh", "L", "µH"), ("dcr_ohm", "DCR", "Ω")),
    "capacitor": (("c_uf", "C", "µF"), ("esr_ohm", "ESR", "Ω")),
    "resistor": (("ohm", "R", "Ω"),),
}
BUCK_PLACEMENT = {
    "Vin": (118, 225), "QH": (355, 151), "QL": (355, 293), "L1": (658, 222),
    "C1": (875, 291), "R1": (1075, 291),
}
BOOST_PLACEMENT = {
    "Vin": (118, 275), "L1": (314, 216), "QL": (471, 298),
    "D1": (654, 216), "C1": (875, 298), "R1": (1075, 298),
}
BUCK_RAILS = (
    (91, ("Vin.p", "QH.D")),
    (222, ("QH.S", "QL.D", "L1.p")),
    (222, ("L1.n", "C1.p", "R1.p")),
    (371, ("Vin.n", "QL.S", "C1.n", "R1.n")),
)
BOOST_RAILS = (
    (216, ("Vin.p", "L1.p")),
    (216, ("L1.n", "QL.D", "D1.A")),
    (216, ("D1.K", "C1.p", "R1.p")),
    (371, ("Vin.n", "QL.S", "C1.n", "R1.n")),
)


def source_anchor(function):
    return "source-" + re.sub(r"[^A-Za-z0-9_-]", "-", function)


class Svg:
    def __init__(self, height, name):
        self.root = ET.Element("svg", {
            "xmlns": "http://www.w3.org/2000/svg", "viewBox": f"0 0 {WIDTH} {height}",
            "width": str(WIDTH), "height": str(height), "role": "img",
            "aria-label": f"{name} · 功率回路与数字控制图", "lang": "zh-CN",
        })
        self.rect(0, 0, WIDTH, height, fill="white", stroke="none", rx=0)
        self.add("title").text = f"{name} · 功率回路与数字控制图"
        defs = self.add("defs")
        marker = self.add("marker", defs, id="control-arrow", viewBox="0 0 9 10",
                          refX=8, refY=5, markerWidth=9, markerHeight=10,
                          markerUnits="userSpaceOnUse", orient="auto")
        self.add("path", marker, d="M0 0L9 5L0 10Z", fill=SIGNAL)
        style = self.add("style")
        style.text = "a[data-function]:hover rect, a[data-function]:focus-visible rect { stroke:#08766a; stroke-width:2; }"

    def add(self, tag, parent=None, **attrs):
        parent = self.root if parent is None else parent
        return ET.SubElement(parent, tag, {key.replace("_", "-"): str(value) for key, value in attrs.items()})

    def text(self, x, y, value, *, size=15, color=INK, anchor="start", mono=False, bold=False, parent=None):
        self.add("text", parent, x=x, y=y, fill=color, font_size=size, text_anchor=anchor,
                 font_family=MONO if mono else SANS, font_weight=650 if bold else 400).text = str(value)

    def path(self, d, *, parent=None, stroke=INK, fill="none", width=2, arrow=False, dash=None):
        line = self.add("path", parent, d=d, stroke=stroke, fill=fill, stroke_width=width,
                        stroke_linecap="round", stroke_linejoin="round")
        if arrow:
            line.set("marker-end", "url(#control-arrow)")
        if dash:
            line.set("stroke-dasharray", dash)

    def rect(self, x, y, width, height, *, fill="white", stroke=INK, rx=4, parent=None):
        self.add("rect", parent, x=x, y=y, width=width, height=height, rx=rx,
                 fill=fill, stroke=stroke, stroke_width=1.5)

    def circle(self, x, y, radius, *, fill=INK, stroke="none", parent=None):
        self.add("circle", parent, cx=x, cy=y, r=radius, fill=fill, stroke=stroke, stroke_width=2)


def _parts(element):
    params = element["params"]
    for key, label, unit in SPECS[element["type"]]:
        if key in params:
            quantity = f"{params[key]:.5g} {unit}"
            yield f"{label} {quantity}" if label else quantity


def _source(svg, element, parent):
    svg.circle(0, 0, 24, fill="white", stroke=INK, parent=parent)
    svg.path("M0 -50V-24 M0 24V50 M-6 -9H6 M0 -15V-3 M-6 9H6", parent=parent)
    svg.text(-41, 3, element["id"], anchor="end", bold=True, parent=parent)
    for value in _parts(element):
        svg.text(-41, 24, value, anchor="end", size=13, color=MUTED, parent=parent)
    return {"p": (0, -50), "n": (0, 50)}


def _mosfet(svg, element, parent):
    svg.path("M0 -50V-22H-12 M0 50V22H-12 M-12 -22V-11 M-12 -6V6 M-12 11V22"
             " M-12 0H0V22 M-4 -3L-9 0 -4 3 M-25 -22V22 M-72 0H-25", parent=parent)
    svg.path("M0 -46H53V-8 M44 -8H62 M53 10V46H0", parent=parent)
    svg.path("M44 10L53 -8 62 10Z", fill="white", parent=parent)
    svg.path("M53 -46H98V-5 M86 -5H110 M86 5H110 M98 5V46H53", parent=parent)
    for x in (0, 53):
        for y in (-46, 46):
            svg.circle(x, y, 2.8, parent=parent)
    for x, y, label in [(8, -24, "D"), (8, 32, "S"), (-45, -9, "G")]:
        svg.text(x, y, label, size=11, color=MUTED, mono=True, parent=parent)
    svg.text(122, -18, f"{element['id']}  NMOS", bold=True, parent=parent)
    for i, value in enumerate(_parts(element)):
        svg.text(122, 2 + i * 17, value, size=12, color=MUTED, parent=parent)
    return {"D": (0, -50), "G": (-72, 0), "S": (0, 50)}


def _diode(svg, element, parent):
    svg.path("M-63 0H-12 M13 0H63 M13 -13V13", parent=parent)
    svg.path("M-12 -12L13 0 -12 12Z", fill="white", parent=parent)
    svg.text(-33, -9, "A", size=11, color=MUTED, mono=True, parent=parent)
    svg.text(30, -9, "K", size=11, color=MUTED, mono=True, parent=parent)
    svg.text(0, -43, element["id"], anchor="middle", bold=True, parent=parent)
    svg.text(0, -24, "  ·  ".join(_parts(element)), size=12, anchor="middle", color=MUTED, parent=parent)
    return {"A": (-63, 0), "K": (63, 0)}


def _inductor(svg, element, parent):
    svg.path("M-81 0H-56 a14 14 0 0 1 28 0 a14 14 0 0 1 28 0 a14 14 0 0 1 28 0"
             " a14 14 0 0 1 28 0H81", parent=parent)
    svg.text(0, -42, element["id"], anchor="middle", bold=True, parent=parent)
    svg.text(0, -24, "  ·  ".join(_parts(element)), size=12, anchor="middle", color=MUTED, parent=parent)
    return {"p": (-81, 0), "n": (81, 0)}


def _vertical(svg, element, parent):
    if element["type"] == "capacitor":
        svg.path("M0 -51V-6 M-15 -6H15 M-15 6H15 M0 6V51", parent=parent)
    else:
        svg.path("M0 -51V-22 M0 22V51", parent=parent)
        svg.rect(-8, -22, 16, 44, rx=0, parent=parent)
    svg.text(25, -15, element["id"], bold=True, parent=parent)
    for i, value in enumerate(_parts(element)):
        svg.text(25, 4 + i * 17, value, size=12, color=MUTED, parent=parent)
    return {"p": (0, -51), "n": (0, 51)}


SYMBOLS = {
    "vdc": _source, "mosfet": _mosfet, "diode": _diode,
    "inductor": _inductor, "capacitor": _vertical, "resistor": _vertical,
}


def _net_groups(elements):
    groups = defaultdict(list)
    for part in elements:
        for pin, net in part["pins"].items():
            groups[net].append(f"{part['id']}.{pin}")
    return groups


def _power_layout(project, groups):
    buck = project["topology"] == "sync_buck"
    placement = BUCK_PLACEMENT if buck else BOOST_PLACEMENT
    rails = BUCK_RAILS if buck else BOOST_RAILS
    if set(placement) != {part["id"] for part in project["elements"]}:
        return None
    actual = {frozenset(ports) for ports in groups.values() if len(ports) > 1}
    if actual != {frozenset(ports) for _, ports in rails}:
        return None
    return placement, {frozenset(ports): y for y, ports in rails}


def _symbol(svg, element, x, y):
    function = "sim_ys_ckt_add_" + element["type"]
    link = svg.add("a", href=f"#{source_anchor(function)}", data_function=function)
    group = svg.add("g", link, data_element=element["id"], data_type=element["type"],
                    transform=f"translate({x} {y})")
    pins = " · ".join(f"{pin}={net}" for pin, net in element["pins"].items())
    svg.add("title", group).text = f"{element['id']} · {pins}"
    points = SYMBOLS[element["type"]](svg, element, group)
    return {f"{element['id']}.{key}": (x + dx, y + dy) for key, (dx, dy) in points.items()}


def _net_label(svg, group, x, y, net, *, anchor="start", signal=False):
    svg.text(x, y, net, size=13, color=SIGNAL if signal else INK, mono=True,
             bold=True, anchor=anchor, parent=group)


def _rail(svg, net, points, y, group):
    x0 = min(x for x, _ in points)
    x1 = max(x for x, _ in points)
    svg.path(f"M{x0} {y}H{x1}", parent=group)
    by_x = defaultdict(list)
    for x, pin_y in points:
        by_x[x].append(pin_y)
    for x, pin_y in by_x.items():
        svg.path(f"M{x} {min(y, *pin_y)}V{max(y, *pin_y)}", parent=group)
        branches = int(x > x0) + int(x < x1) + int(min(pin_y) < y) + int(max(pin_y) > y)
        if branches > 2:
            svg.circle(x, y, 3.2, parent=group)
    if net == "0":
        x = x0 + 115
        svg.path(f"M{x} {y}v8 m-10 0h20 m-16 5h12 m-9 5h6", parent=group)
        svg.circle(x, y, 3.2, parent=group)
        _net_label(svg, group, x + 17, y + 15, net)
    else:
        if net == "SW" and x0 in by_x and len(by_x[x0]) > 1:
            label_x = x0 + 27
        else:
            label_x = (x0 + x1) / 2
        _net_label(svg, group, label_x, y - 10, net)


def _named_port(svg, net, point, group, dx, dy, *, signal=False):
    x, y = point
    x1, y1 = x + dx, y + dy
    color = SIGNAL if signal else INK
    svg.path(f"M{x} {y}L{x1} {y1}", parent=group, stroke=color, dash="4 3" if signal else None)
    svg.circle(x1, y1, 2.7, fill="white", stroke=color, parent=group)
    _net_label(svg, group, x1 - 6 if dx < 0 else x1 + 6, y1 + 5, net,
               anchor="end" if dx < 0 else "start", signal=signal)


def _power(svg, project, groups, layout):
    svg.text(28, 36, "功率回路", size=22, bold=True)
    svg.text(WIDTH - 28, 36, "NMOS 体二极管 S → D", size=13, color=MUTED, anchor="end")
    points = {}
    if layout:
        placement, rail_y = layout
        for part in project["elements"]:
            points.update(_symbol(svg, part, *placement[part["id"]]))
    else:
        rail_y = {}
        for i, part in enumerate(project["elements"]):
            x, y = 170 + i % 3 * 394, 145 + i // 3 * 174
            points.update(_symbol(svg, part, x, y))

    for net, ports in groups.items():
        group = svg.add("g", data_net=net)
        svg.add("title", group).text = f"{net} · {', '.join(ports)}"
        key = frozenset(ports)
        if key in rail_y:
            _rail(svg, net, [points[port] for port in ports], rail_y[key], group)
            continue
        for port in ports:
            part, pin = port.rsplit(".", 1)
            component = next(item for item in project["elements"] if item["id"] == part)
            if pin == "G" or component["type"] in {"inductor", "diode"}:
                dx = 33 if pin in {"n", "K"} else -33
                _named_port(svg, net, points[port], group, dx, 0, signal=pin == "G")
            else:
                _named_port(svg, net, points[port], group, 0, -15 if pin in {"D", "p"} else 15)


def _text_width(value):
    return sum(2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1 for char in value)


def _wrap(value, width):
    lines, current = [], ""
    for char in value:
        if current and _text_width(current + char) > width:
            lines.append(current.rstrip())
            current = ""
        if current or char != " ":
            current += char
    if current:
        lines.append(current.rstrip())
    return lines


def _control(svg, graph, top):
    svg.path(f"M28 {top}H{WIDTH - 28}", stroke=LINE, width=1)
    svg.text(28, top + 35, "数字控制与反馈", size=22, bold=True)
    nodes = graph["nodes"]
    edges = graph["edges"]
    if not nodes:
        return
    indexes = {node["id"]: i for i, node in enumerate(nodes)}
    step = (WIDTH - 54) / len(nodes)
    box = step - 23
    side_edges = [edge for edge in edges if indexes[edge["to"]] != indexes[edge["from"]] + 1]
    forward_edges = [edge for edge in side_edges if indexes[edge["from"]] < indexes[edge["to"]]]
    return_edges = [edge for edge in side_edges if indexes[edge["from"]] >= indexes[edge["to"]]]
    top_y = top + 99 + len(forward_edges) * 29
    box_h = 96
    mid_y = top_y + 42

    def left(index):
        return 30 + index * step

    bindings = graph["bindings"]
    nets = {"VOUT": bindings["vout_p"], "GH": bindings["pwm_a"], "GL": bindings["pwm_b"]}
    for edge in edges:
        i, j = indexes[edge["from"]], indexes[edge["to"]]
        signal = re.sub(r"\b(?:VOUT|GH|GL)\b", lambda match: nets[match.group()] or match.group(),
                        edge["signal"])
        group = svg.add("g", data_from=edge["from"], data_to=edge["to"], data_signal=signal)
        svg.add("title", group).text = signal
        if j == i + 1:
            x0, x1 = left(i) + box, left(j)
            center = (x0 + x1) / 2
            svg.path(f"M{x0} {mid_y}H{x1 - 2}", stroke=SIGNAL, arrow=True, parent=group)
            for k, line in enumerate(reversed(_wrap(signal, max(10, int(step / 6.5))))):
                svg.text(center, top_y - 11 - k * 13, line, anchor="middle", size=11, color=SIGNAL, parent=group)
            continue
        forward = i < j
        route = forward_edges if forward else return_edges
        offset = route.index(edge)
        start_x = left(i) + box * 0.66
        end_x = left(j) + box * 0.30
        box_y = top_y if forward else top_y + box_h
        y = (top_y - 35 - offset * 29) if forward else (box_y + 40 + offset * 29)
        arrow_y = box_y - 2 if forward else box_y + 2
        svg.path(f"M{start_x} {box_y}V{y}H{end_x}V{arrow_y}", stroke=SIGNAL, arrow=True,
                 dash=None if forward else "5 4", parent=group)
        svg.text((start_x + end_x) / 2, y - 6, signal, anchor="middle", size=11,
                 color=SIGNAL, parent=group)

    for i, node in enumerate(nodes):
        name = node.get("fn")
        args = {"href": f"#{source_anchor(name)}", "data_function": name} if name else {}
        group = svg.add("a" if name else "g", **args, data_control=node["id"])
        if name:
            svg.add("title", group).text = f"{node['label']} · {name}()"
        x = left(i)
        svg.rect(x, top_y, box, box_h, fill="#f4faf8", stroke=LINE, rx=6, parent=group)
        size = min(15, (box - 16) / 7)
        for k, line in enumerate(_wrap(node["label"], max(6, int((box - 18) / (size / 1.7))))):
            svg.text(x + 10, top_y + 25 + k * 17, line, size=size, bold=True, parent=group)
        if name:
            for k, line in enumerate(_wrap(f"{name}()", int((box - 18) / 6.2))):
                svg.text(x + 10, top_y + 65 + k * 14, line, size=10.5, color=SIGNAL, mono=True, parent=group)


def diagram(project):
    """Draw named-pin electrical connectivity and actual controller bindings."""
    groups = _net_groups(project["elements"])
    layout = _power_layout(project, groups)
    top = 425 if layout else 85 + ((len(project["elements"]) + 2) // 3) * 174
    graph = project["control_graph"]
    indexes = {node["id"]: i for i, node in enumerate(graph["nodes"])}
    bent = sum(indexes[edge["to"]] != indexes[edge["from"]] + 1 for edge in graph["edges"])
    svg = Svg(top + 255 + bent * 29, project["name"])
    _power(svg, project, groups, layout)
    _control(svg, graph, top)
    return ET.tostring(svg.root, encoding="unicode")
