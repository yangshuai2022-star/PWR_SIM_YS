#!/usr/bin/env python3
"""Draw a labeled-net schematic from a SIM_YS MNA netlist using only the stdlib."""

from __future__ import annotations

import argparse
import json
import math
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

SYMBOLS = {
    "r": "resistor", "c": "capacitor", "l": "inductor",
    "coupled_inductor": "transformer",
}
VALUES = {
    "v": "V", "v_peak": "V", "v_low": "V", "v_high": "V",
    "i": "A", "r": "Ω", "r_init": "Ω", "r_step": "Ω", "r_ser": "Ω", "r_esr": "Ω",
    "r_mag": "Ω", "r_out": "Ω", "c": "F", "l": "H", "l0": "H", "l_sat": "H",
    "l_mag": "H", "i_sat": "A", "i_init": "A", "v_init": "V", "vf": "V", "body_vf": "V",
    "g_on": "S", "g_off": "S", "bleeder_g": "S", "body_g_on": "S", "body_g_off": "S",
    "coss_f": "F", "freq_hz": "Hz", "phase_rad": "rad", "power_w": "W", "v_min": "V",
    "t_step_s": "s", "t_delay_s": "s", "period_s": "s", "on_time_s": "s",
    "ratio": "", "gain": "",
}
TERMINALS = {
    "diode": ("a", "k"),
    "mosfet": ("d", "s"),
    "transformer": ("p_pos", "p_neg", "s_pos", "s_neg"),
    "diode_bridge": ("ac_p", "ac_n", "dc_p", "dc_n"),
    "halfbridge": ("dc_p", "sw", "dc_n"),
    "vcvs": ("out_p", "out_n", "ctrl_p", "ctrl_n"),
}
STYLES = """
text { fill: #132238; font-size: 13px; font-family: ui-sans-serif, system-ui, sans-serif }
.title { font-size: 25px; font-weight: 700 }
.heading { font-size: 16px; font-weight: 700 }
.part { font-size: 15px; font-weight: 700 }
.note, .value { fill: #385067; font-size: 12px }
.net { fill: #145d60; font-size: 12px; font-family: ui-monospace, monospace; font-weight: 600 }
.gate { fill: #754296; font-size: 12px; font-weight: 600 }
.card { fill: white; stroke: #c5d0dc }
.wire { fill: none; stroke: #22374d; stroke-width: 1.8; stroke-linecap: round;
        stroke-linejoin: round }
.pin { fill: #145d60 }
"""


def si(value: float, unit: str) -> str:
    if not unit or value == 0:
        return f"{value:.5g} {unit}".strip()
    scale = math.floor(math.log10(abs(value)) / 3)
    prefixes = {-5: "f", -4: "p", -3: "n", -2: "µ", -1: "m",
                0: "", 1: "k", 2: "M", 3: "G", 4: "T"}
    if scale not in prefixes:
        return f"{value:.5g} {unit}"
    return f"{value / 10.0**(3 * scale):.5g} {prefixes[scale]}{unit}"


def add(parent: ET.Element, tag: str, **attrs: object) -> ET.Element:
    return ET.SubElement(parent, tag, {key.replace("_", "-"): str(value) for key, value in attrs.items()})


def label(parent: ET.Element, x: int, y: int, value: str, cls: str = "", anchor: str = "start") -> None:
    add(parent, "text", x=x, y=y, text_anchor=anchor, **{"class": cls}).text = value


def stroke(parent: ET.Element, d: str) -> None:
    add(parent, "path", d=d, **{"class": "wire"})


def terminal(parent: ET.Element, x: int, y: int, text: str, left: bool) -> None:
    add(parent, "circle", cx=x, cy=y, r=3, **{"class": "pin"})
    label(parent, x - 7 if left else x + 7, y + 4, text, "net", "end" if left else "start")


def two_pin_symbol(parent: ET.Element, kind: str) -> None:
    stroke(parent, "M-60 0H-23 M23 0H60")
    if kind in {"resistor", "resistor_step", "cpl"}:
        stroke(parent, "M-23 0h5l4 -7 6 14 6 -14 6 14 6 -14 6 14 4 -7h3")
    elif kind == "capacitor":
        stroke(parent, "M-23 0h17 m0 -14v28 M6 -14v28 M6 0h17")
    elif kind in {"inductor", "sat_inductor"}:
        stroke(parent, "M-23 0h3a5 7 0 0 1 10 0 5 7 0 0 1 10 0 5 7 0 0 1 10 0 5 7 0 0 1 10 0h3")
        if kind == "sat_inductor":
            stroke(parent, "M-18 -13h36")
    elif kind == "diode":
        stroke(parent, "M-23 0h12 M-11 -10L9 0 -11 10Z M9 -11v22 M9 0h14")
    elif kind == "mosfet":
        stroke(parent, "M-23 0h10v-11H-2 M13 0v-11H2 M13 0h10 M-11 -6h22 M0 -6v-9")
        stroke(parent, "M-13 0v10h5 M-8 5v10 M2 5L-8 10 2 15Z M2 10h11V0")
        label(parent, 0, 27, "D ← body diode ← S", "note", "middle")
    else:
        add(parent, "circle", cx=0, cy=0, r=15, **{"class": "wire"})
        stroke(parent, "M-23 0h8 M15 0h8")
        label(parent, 0, 4, {"vdc": "+ −", "vac": "~", "idc": "→", "vpulse": "⎍"}.get(kind, kind),
              "note", "middle")


def gate_name(item: dict, mods: dict, pin: str | None = None) -> str:
    ch = item.get("mod_ch", 0)
    pin = pin or item.get("pin", "A_H")
    pin = {"H": "A_H", "L": "A_L"}.get(pin, pin)
    return f"{mods.get(ch, 'DSP')} {ch} / {pin}"


def network_symbol(parent: ET.Element, item: dict, mods: dict) -> None:
    kind = SYMBOLS.get(item["type"], item["type"])
    if kind == "transformer":
        stroke(parent, "M-60 -20h27v3a8 5 0 0 1 0 10 8 5 0 0 1 0 10 8 5 0 0 1 0 10v7h-27"
                       " M60 -20h-27v3a8 5 0 0 0 0 10 8 5 0 0 0 0 10 8 5 0 0 0 0 10v7h27"
                       " M-4 -20v40 M4 -20v40")
        for x, y, key, port in [(-60, -20, "p_pos", "P+"), (-60, 20, "p_neg", "P−"),
                                (60, -20, "s_pos", "S+"), (60, 20, "s_neg", "S−")]:
            dot_y = -15 if x < 0 or item.get("ratio", 1) > 0 else 15
            if y == -20:
                add(parent, "circle", cx=-18 if x < 0 else 18, cy=dot_y, r=2.5, **{"class": "pin"})
            terminal(parent, x, y, f"{item[key]}  {port}" if x < 0 else f"{port}  {item[key]}", x < 0)
    elif kind == "halfbridge":
        stroke(parent, "M-60 -22h47 M13 -22h20V0h27 M33 0v22H13 M-13 22h-47")
        stroke(parent, "M-13 -22l23 -7 M-13 22l23 -7")
        stroke(parent, "M-22 -22v12h16 M-6 -14v8 M6 -14l-12 4 12 4Z M6 -10h16v-12"
                       " M-22 22V10h16 M-6 6l12 4 -12 4Z M6 6v8 M6 10h16v12")
        for y, pin, port in [(-22, "A_H", "DC+"), (22, "A_L", "DC−")]:
            label(parent, 0, -36 if y < 0 else 40, gate_name(item, mods, pin), "gate", "middle")
            terminal(parent, -60, y, f"{item['dc_p' if y < 0 else 'dc_n']}  {port}", True)
        terminal(parent, 60, 0, f"SW  {item['sw']}", False)
    elif kind in {"diode_bridge", "vcvs"}:
        stroke(parent, "M-60 -17h22 M-60 17h22 M38 -17h22 M38 17h22")
        add(parent, "rect", x=-38, y=-28, width=76, height=56, rx=4, **{"class": "wire"})
        label(parent, 0, 4, "AC → DC" if kind == "diode_bridge" else "VCVS", "note", "middle")
        ports = ("AC1", "AC2", "DC+", "DC−") if kind == "diode_bridge" else ("OUT+", "OUT−", "IN+", "IN−")
        for x, y, key, port in zip((-60, -60, 60, 60), (-17, 17, -17, 17), TERMINALS[kind], ports):
            terminal(parent, x, y, f"{item[key]}  {port}" if x < 0 else f"{port}  {item[key]}", x < 0)
    else:
        two_pin_symbol(parent, kind)
        left, right = TERMINALS.get(kind, ("p", "n"))
        ports = {"diode": ("A", "K"), "mosfet": ("D", "S")}
        a, b = ports.get(kind, ("+", "−"))
        terminal(parent, -60, 0, f"{item[left]}  {a}", True)
        terminal(parent, 60, 0, f"{b}  {item[right]}", False)
        if kind == "mosfet":
            label(parent, 0, -22, gate_name(item, mods), "gate", "middle")


def parameter_lines(item: dict, width: int) -> list[str]:
    values = [f"{key} = {si(item[key], unit)}" for key, unit in VALUES.items() if key in item]
    if "coss_table" in item:
        values.append(f"Coss Q(V) table · {len(item['coss_table'])} points")
    lines: list[str] = []
    for value in values:
        if lines and len(lines[-1]) + len(value) + 3 <= width:
            lines[-1] += " · " + value
        else:
            lines.append(value)
    return lines


def source_text(item: dict, mods: dict) -> str:
    kind = item["kind"]
    if kind == "node_v":
        return f"V({item['p']}, {item.get('n', '0')})"
    if kind == "elem_i":
        return f"I({item['elem']})"
    if kind == "gate":
        return gate_name(item, mods)
    if kind == "adc_phys":
        return f"ADC SOC {item.get('soc_id', 0)} ({item.get('unit', 'physical units')})"
    if kind == "mod_duty":
        return f"{mods.get(item.get('mod_ch', 0), 'DSP')} {item.get('mod_ch', 0)} duty"
    raise ValueError(f"Unknown signal/probe kind {kind!r}")


def render(netlist: dict) -> ET.Element:
    if netlist.get("schema") != "sim_ys.mna_netlist.v1":
        raise ValueError("Expected schema sim_ys.mna_netlist.v1")
    elements = netlist["elements"]
    if not elements:
        raise ValueError("Expected at least one element")
    binding = netlist.get("dsp_bindings", {})
    mods = {item["mod_ch"]: item["kind"].upper() for item in binding.get("modulators", [])}
    longest_net = max(len(item[key]) for item in elements
                      for key in TERMINALS.get(SYMBOLS.get(item["type"], item["type"]), ("p", "n")))
    card_w = max(370, 196 + 16 * longest_net)
    columns = min(len(elements), 2)
    margin, gap = 24, 16
    width = 2 * margin + columns * card_w + (columns - 1) * gap
    root = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", role="img", width=str(width))
    title = netlist.get("name", "MNA schematic")
    add(root, "title").text = title
    add(root, "style").text = STYLES
    canvas = add(root, "rect", width=width, fill="#f1f5f9")
    y = 37
    for line in textwrap.wrap(title, max(20, (width - 2 * margin) // 15)):
        label(root, margin, y, line, "title")
        y += 29
    label(root, margin, y, "Matching node labels share an electrical connection.", "note")
    y += 16

    for start in range(0, len(elements), columns):
        row_height = 0
        for col, item in enumerate(elements[start:start + columns]):
            x = margin + col * (card_w + gap)
            card = add(root, "g", transform=f"translate({x} {y})")
            params = parameter_lines(item, (card_w - 28) // 7)
            title_lines = textwrap.wrap(f"{item.get('name') or 'Element'}  ·  {item['type']}", (card_w - 28) // 8)
            symbol_y = 71 + 18 * (len(title_lines) - 1)
            card_h = symbol_y + 47 + 16 * len(params)
            row_height = max(row_height, card_h)
            add(card, "rect", width=card_w, height=card_h, rx=6, **{"class": "card"})
            for i, line in enumerate(title_lines):
                label(card, 14, 22 + i * 18, line, "part")
            symbol = add(card, "g", transform=f"translate({card_w // 2} {symbol_y})")
            network_symbol(symbol, item, mods)
            for i, line in enumerate(params):
                label(card, 14, symbol_y + 53 + 16 * i, line, "value")
        y += row_height + gap

    dsp_lines = []
    if "clock_hz" in binding:
        dsp_lines.append(f"DSP clock {si(binding['clock_hz'], 'Hz')}")
    for item in binding.get("modulators", []):
        ch = item["mod_ch"]
        period = item.get("max_pwm_count")
        dsp_lines.append(f"{mods[ch]} {ch}  ·  {item.get('count_mode', 'up_down')}"
                         + (f"  ·  period register {period} counts" if period is not None else ""))
    for i, item in enumerate(netlist.get("signals", [])):
        source = source_text(item, mods)
        dsp_lines.append(f"Signal {item.get('sig_id', i)}  ←  {source}  ·  "
                         f"gain {item.get('gain', 1):g}  ·  offset {item.get('offset', 0):g}")
    for adc in binding.get("adc", []):
        dsp_lines.append(f"ADC SOC {adc['soc_id']}  ←  signal {adc['sig_id']}  ·  "
                         f"channel {adc.get('mod_ch', 0)} / {adc.get('trigger', 'soca').upper()}")
    probe_lines = [f"{item['id']} ({item.get('label', item['id'])})  ←  {source_text(item, mods)}"
                   for item in netlist.get("probes", [])]
    for heading, lines in (("DSP and signals", dsp_lines), ("Probes", probe_lines)):
        if not lines:
            continue
        label(root, margin, y + 10, heading, "heading")
        y += 30
        for entry in lines:
            for line in textwrap.wrap(entry, (width - 2 * margin) // 8):
                label(root, margin, y, line)
                y += 19
        y += 12
    canvas.set("height", str(y))
    root.set("height", str(y))
    root.set("viewBox", f"0 0 {width} {y}")
    return root


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("netlist", nargs="?", type=Path, help="Input MNA netlist JSON file.")
    parser.add_argument("--netlist", dest="netlist_flag", type=Path, help="Input MNA netlist JSON file (optional flag form).")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.netlist and args.netlist_flag and args.netlist != args.netlist_flag:
        parser.error("Provide either positional netlist or --netlist, not two different paths.")
    netlist_path = args.netlist_flag or args.netlist
    if netlist_path is None:
        parser.error("the following arguments are required: netlist (or --netlist)")
    try:
        root = render(json.loads(netlist_path.read_text(encoding="utf-8")))
        ET.indent(root)
        ET.ElementTree(root).write(args.out, encoding="utf-8", xml_declaration=True)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
