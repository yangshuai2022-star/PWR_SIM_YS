#!/usr/bin/env python3
"""S1: Schematic-to-Executable Audit & Board Front-End Cross-Check.

Parses KiCad S-expression `.net` files, BOM CSV files, `sim_ys.mna_netlist.v1`
JSON netlists, and C firmware `.h` constants (reusing `tools.header_param_import`),
traces voltage-divider / RC-filter / current-sense scaling paths, compares against
software/model parameters, and produces a discrepancy report with statuses strictly
in {CONSISTENT, MISMATCH, MISSING_IN_MODEL, UNKNOWN} plus a draft `board_frontend.v1`.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.header_param_import import evaluate_constants, extract_header_constants

SCHEMA = "sim_ys.schematic_audit.v1"
VALID_STATUSES = ("CONSISTENT", "MISMATCH", "MISSING_IN_MODEL", "UNKNOWN")


def _parse_eng_value(raw: str) -> float | None:
    s = str(raw).strip().replace("Ω", "").replace("ohm", "").replace("Ohm", "").replace("F", "").replace("H", "")
    m = re.match(r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([pnuμµmkMG]?)$", s)
    if not m:
        return None
    val = float(m.group(1))
    mult = {
        "": 1.0,
        "p": 1e-12,
        "n": 1e-9,
        "u": 1e-6,
        "μ": 1e-6,
        "µ": 1e-6,
        "m": 1e-3,
        "k": 1e3,
        "M": 1e6,
        "G": 1e9,
    }.get(m.group(2), 1.0)
    return val * mult


def _parse_sexpr(text: str) -> list[Any]:
    """Minimal recursive-descent S-expression parser for KiCad `.net` exports."""
    tokens = re.findall(r'\(|\)|"(?:\\.|[^"\\])*"|[^\s()]+', text)
    stack: list[list[Any]] = [[]]
    for tok in tokens:
        if tok == "(":
            lst: list[Any] = []
            stack[-1].append(lst)
            stack.append(lst)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        elif tok.startswith('"') and tok.endswith('"'):
            stack[-1].append(tok[1:-1].replace('\\"', '"'))
        else:
            stack[-1].append(tok)
    return stack[0]


def parse_kicad_netlist(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    tree = _parse_sexpr(text)
    components: dict[str, dict[str, Any]] = {}
    nets: dict[str, list[tuple[str, str]]] = {}

    def _walk(node: Any) -> None:
        if not isinstance(node, list) or not node:
            return
        head = node[0]
        if head == "comp":
            ref = ""
            val = ""
            fp = ""
            for child in node[1:]:
                if isinstance(child, list) and len(child) >= 2:
                    if child[0] == "ref":
                        ref = str(child[1])
                    elif child[0] == "value":
                        val = str(child[1])
                    elif child[0] == "footprint":
                        fp = str(child[1])
            if ref:
                components[ref] = {"ref": ref, "value_raw": val, "value": _parse_eng_value(val), "footprint": fp}
        elif head == "net":
            net_name = ""
            nodes_list: list[tuple[str, str]] = []
            for child in node[1:]:
                if isinstance(child, list) and child:
                    if child[0] == "name" and len(child) >= 2:
                        net_name = str(child[1])
                    elif child[0] == "node":
                        ref, pin = "", ""
                        for sub in child[1:]:
                            if isinstance(sub, list) and len(sub) >= 2:
                                if sub[0] == "ref":
                                    ref = str(sub[1])
                                elif sub[0] == "pin":
                                    pin = str(sub[1])
                        if ref:
                            nodes_list.append((ref, pin))
            if net_name:
                nets[net_name] = nodes_list
        else:
            for child in node[1:]:
                _walk(child)

    for top in tree:
        _walk(top)
    return {"components": components, "nets": nets}


def parse_bom_csv(path: Path) -> dict[str, dict[str, Any]]:
    bom: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8", errors="ignore", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            low = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            refs_raw = low.get("ref") or low.get("designator") or low.get("references") or ""
            val_raw = low.get("value") or low.get("val") or ""
            mpn = low.get("mpn") or low.get("part_number") or low.get("part") or ""
            for ref in re.split(r"[\s,;]+", refs_raw):
                if ref:
                    bom[ref] = {"value_raw": val_raw, "value": _parse_eng_value(val_raw), "mpn": mpn}
    return bom


def audit_schematic(
    *,
    kicad_net: str | Path | None = None,
    netlist_json: str | Path | None = None,
    bom_csv: str | Path | None = None,
    firmware_headers: list[str | Path] | None = None,
    vref_v: float = 3.3,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    comps: dict[str, dict[str, Any]] = {}
    nets: dict[str, list[tuple[str, str]]] = {}
    sources: list[str] = []

    if kicad_net is not None:
        kn = Path(kicad_net).resolve()
        if not kn.is_file():
            raise FileNotFoundError(f"KiCad netlist not found: {kn}")
        parsed = parse_kicad_netlist(kn)
        comps.update(parsed["components"])
        nets.update(parsed["nets"])
        sources.append(str(kn))

    if bom_csv is not None:
        bp = Path(bom_csv).resolve()
        if not bp.is_file():
            raise FileNotFoundError(f"BOM CSV not found: {bp}")
        bom = parse_bom_csv(bp)
        for ref, info in bom.items():
            entry = comps.setdefault(ref, {"ref": ref, "value_raw": "", "value": None, "footprint": ""})
            if not entry.get("value") and info.get("value") is not None:
                entry["value"] = info["value"]
                entry["value_raw"] = info["value_raw"]
            if info.get("mpn"):
                entry["mpn"] = info["mpn"]
        sources.append(str(bp))

    fw_consts: dict[str, float] = {}
    if firmware_headers:
        header_paths: list[Path] = []
        for hp in firmware_headers:
            hpath = Path(hp).resolve()
            if not hpath.is_file():
                raise FileNotFoundError(f"Firmware header not found: {hpath}")
            header_paths.append(hpath)
            sources.append(str(hpath))
        raw_items = extract_header_constants(header_paths)
        resolved, _unresolved = evaluate_constants(raw_items)
        for item in resolved:
            val = item.get("value")
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                fw_consts[str(item["name"])] = float(val)

    nl_doc: dict[str, Any] = {}
    if netlist_json is not None:
        np_path = Path(netlist_json).resolve()
        if not np_path.is_file():
            raise FileNotFoundError(f"MNA netlist JSON not found: {np_path}")
        nl_doc = json.loads(np_path.read_text(encoding="utf-8"))
        sources.append(str(np_path))

    # Build net adjacency for component-level front-end inference
    comp_nets: dict[str, set[str]] = {}
    for net_name, pins in nets.items():
        for ref, _ in pins:
            comp_nets.setdefault(ref, set()).add(net_name)

    rows: list[dict[str, Any]] = []
    draft_frontend: dict[str, Any] = {
        "schema": "board_frontend.v1",
        "vref_v": vref_v,
        "adc_channels": [],
        "assumptions": [],
    }

    # Detect resistive dividers feeding ADC-like nets + optional shunt RC filter
    adc_nets = [n for n in nets if re.search(r"adc|vsns|vbus_sns|vout_sns|sns|fb", n, re.I)]
    inferred_fs_v: float | None = None
    inferred_rc_hz: float | None = None
    for net_name in adc_nets:
        attached = [ref for ref, _ in nets[net_name]]
        resistors = [r for r in attached if r.startswith("R") and comps.get(r, {}).get("value")]
        caps = [c for c in attached if c.startswith("C") and comps.get(c, {}).get("value")]
        r_top = None
        r_bot = None
        for r in resistors:
            rnets = {n.upper() for n in comp_nets.get(r, set())}
            if any(g in rnets for g in ("GND", "0", "AGND", "DGND")):
                r_bot = comps[r]
            elif any(re.search(r"VBUS|VIN|VOUT|HV", n) for n in rnets):
                r_top = comps[r]
        if r_top and r_bot and r_bot["value"] and r_top["value"]:
            ratio = r_bot["value"] / (r_top["value"] + r_bot["value"])
            fs_v = vref_v / ratio
            inferred_fs_v = fs_v
            r_eq = (r_top["value"] * r_bot["value"]) / (r_top["value"] + r_bot["value"])
            c_val = comps[caps[0]]["value"] if caps else None
            fc_hz = (1.0 / (2.0 * math.pi * r_eq * c_val)) if (c_val and r_eq > 0.0) else None
            if fc_hz is not None:
                inferred_rc_hz = fc_hz
            draft_frontend["adc_channels"].append({
                "net": net_name,
                "r_top_ohm": r_top["value"],
                "r_bot_ohm": r_bot["value"],
                "divider_gain": round(ratio, 9),
                "full_scale_v": round(fs_v, 4),
                "c_filter_f": c_val,
                "rc_pole_hz": round(fc_hz, 2) if fc_hz is not None else None,
            })

    # Compare inferred voltage full-scale against firmware header / netlist ADC span
    fw_fs = next((fw_consts[k] for k in fw_consts if re.search(r"VBUS.*MAX|VOUT.*MAX|VSNS.*FS|FULL_SCALE", k, re.I)), None)
    nl_adcs = (nl_doc.get("dsp_bindings") or {}).get("adc") or []
    nl_span = float(nl_adcs[0]["phys_span"]) if nl_adcs and isinstance(nl_adcs[0].get("phys_span"), (int, float)) else None

    if inferred_fs_v is not None:
        cmp_val = fw_fs if fw_fs is not None else nl_span
        if cmp_val is None:
            status = "UNKNOWN"
        elif abs(inferred_fs_v - cmp_val) / max(1.0, abs(cmp_val)) <= 0.02:
            status = "CONSISTENT"
        else:
            status = "MISMATCH"
        rows.append({
            "signal": "voltage_sense_full_scale_v",
            "schematic_value": round(inferred_fs_v, 4),
            "software_or_model_value": round(cmp_val, 4) if cmp_val is not None else None,
            "status": status,
            "note": "Computed from divider R_top/R_bot and Vref" if status != "UNKNOWN" else "No matching software/model full-scale macro found",
        })
    elif nl_span is not None or fw_fs is not None:
        rows.append({
            "signal": "voltage_sense_full_scale_v",
            "schematic_value": None,
            "software_or_model_value": fw_fs if fw_fs is not None else nl_span,
            "status": "UNKNOWN",
            "note": "No resistor divider net found in schematic input",
        })

    # Check ADC RC anti-aliasing filter modeling
    if inferred_rc_hz is not None:
        rows.append({
            "signal": "adc_rc_pole_hz",
            "schematic_value": round(inferred_rc_hz, 2),
            "software_or_model_value": None,
            "status": "MISSING_IN_MODEL",
            "note": "RC filter detected on ADC net; verify ACQPS and analog front-end pole modeling in simulation",
        })

    # Check OCP threshold against firmware header
    fw_ocp = next((fw_consts[k] for k in fw_consts if re.search(r"OCP|IMAX|I_LIMIT|TRIP_A", k, re.I)), None)
    nl_comps = (nl_doc.get("dsp_bindings") or {}).get("comp") or []
    nl_comp_v = float(nl_comps[0]["fixed_v"]) if nl_comps and isinstance(nl_comps[0].get("fixed_v"), (int, float)) else None
    if fw_ocp is not None or nl_comp_v is not None:
        if fw_ocp is not None and nl_comp_v is not None:
            st = "CONSISTENT" if abs(fw_ocp - nl_comp_v) / max(1.0, abs(fw_ocp)) <= 0.05 else "MISMATCH"
        else:
            st = "UNKNOWN"
        rows.append({
            "signal": "ocp_threshold",
            "schematic_value": nl_comp_v,
            "software_or_model_value": fw_ocp,
            "status": st,
            "note": "Verify current-sense gain/offset conversion before comparing raw comparator volts to amps",
        })

    # Check PWM / deadband consistency between firmware header and netlist
    nl_mods = (nl_doc.get("dsp_bindings") or {}).get("modulators") or []
    fw_db = next((fw_consts[k] for k in fw_consts if re.search(r"DEADBAND|RED_CNT|DB_NS", k, re.I)), None)
    if nl_mods:
        nl_red = nl_mods[0].get("red_counts")
        st = "UNKNOWN" if fw_db is None else ("CONSISTENT" if abs(float(nl_red) - fw_db) <= 1.0 else "MISMATCH")
        rows.append({
            "signal": "pwm_deadband_counts",
            "schematic_value": nl_red,
            "software_or_model_value": fw_db,
            "status": st,
            "note": "Verify deadband units (clock counts vs ns)",
        })

    # Always surface unobservable parasitics as UNKNOWN so assumptions are explicit
    rows.append({
        "signal": "magnetic_core_loss_and_leakage",
        "schematic_value": None,
        "software_or_model_value": None,
        "status": "UNKNOWN",
        "note": "Core saturation B-H curve and winding AC resistance cannot be derived from schematic alone; provide vendor/bench data",
    })

    counts = {s: sum(1 for r in rows if r["status"] == s) for s in VALID_STATUSES}
    report = {
        "schema": SCHEMA,
        "sources": sources,
        "component_count": len(comps),
        "net_count": len(nets),
        "firmware_constants_extracted": len(fw_consts),
        "audit_rows": rows,
        "status_counts": counts,
        "draft_board_frontend": draft_frontend,
        "evidence_grade": "INFERRED",
    }
    if out_dir is not None:
        dest = Path(out_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "schematic_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (dest / "board_frontend_draft.json").write_text(json.dumps(draft_frontend, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS schematic-to-executable audit")
    parser.add_argument("--kicad-net", default=None)
    parser.add_argument("--netlist-json", default=None)
    parser.add_argument("--bom-csv", default=None)
    parser.add_argument("--header", action="append", default=[])
    parser.add_argument("--vref", type=float, default=3.3)
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args(argv)
    rep = audit_schematic(
        kicad_net=args.kicad_net,
        netlist_json=args.netlist_json,
        bom_csv=args.bom_csv,
        firmware_headers=args.header,
        vref_v=args.vref,
        out_dir=args.out_dir,
    )
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
