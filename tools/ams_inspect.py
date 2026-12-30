#!/usr/bin/env python3
"""Generic Mixed-Signal Chip Project Inspector (`sim-ys ams inspect <project_dir>`).

Automatically discovers and correlates SystemVerilog RTL modules/packages/ports,
C reference algorithms, existing Verilator/C++ shims, Makefile RTL hooks,
fixed-point hygiene, clock ownership, and inter-module connections — with zero
project-specific hardcoding.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

SKIP_DIRS = frozenset({
    ".git",
    "build",
    "build_cmake",
    "obj_dir",
    "dist",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "work",
})

_RE_LINE_COMMENT = re.compile(r"//[^\n]*")
_RE_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_RE_SV_PACKAGE = re.compile(r"\bpackage\s+([A-Za-z_]\w*)\s*;")
_RE_SV_MODULE = re.compile(
    r"\bmodule\s+([A-Za-z_]\w*)"
    r"(?:\s+import\s+[^;#(]+;)*"
    r"\s*(?:#\s*\((.*?)\)\s*)?"
    r"\((.*?)\)\s*;(.*?)\bendmodule\b",
    re.DOTALL,
)
_RE_PORT = re.compile(
    r"\b(input|output|inout)\s+"
    r"(?:(wire|reg|logic|var)\s+)?"
    r"(?:(signed|unsigned)\s+)?"
    r"(?:([A-Za-z_]\w*(?:::[A-Za-z_]\w*)?)\s+)?"
    r"(?:(\[[^\]]+\])\s*)?"
    r"([A-Za-z_]\w*)"
)
_RE_PARAM = re.compile(
    r"\b(?:parameter|localparam)\s+(?:[A-Za-z_]\w*\s+)?(?:\[[^\]]+\]\s+)?([A-Za-z_]\w*)\s*=\s*([^,;)\n]+)"
)
_RE_CLK_NAME = re.compile(r"(?:^|_)(?:clk|clock)(?:$|_|\d)", re.IGNORECASE)
_RE_RST_NAME = re.compile(r"(?:^|_)(?:rst|reset|rstn|rst_n|por)(?:$|_|\d)", re.IGNORECASE)
_RE_VERILATOR_INC = re.compile(r'#\s*include\s*"V([A-Za-z_]\w*)\.h"')
_RE_IFDEF_MACRO = re.compile(r"#\s*if(?:def)?\s+([A-Z][A-Z0-9_]*RTL[A-Z0-9_]*)")
_RE_MAKE_DEFINE = re.compile(r"-D([A-Z][A-Z0-9_]+)")
_RE_C_STRUCT = re.compile(r"\btypedef\s+struct\b[^{]*\{.*?\}\s*([A-Za-z_]\w*)\s*;", re.DOTALL)
_RE_C_ENUM = re.compile(r"\btypedef\s+enum\b[^{]*\{.*?\}\s*([A-Za-z_]\w*)\s*;", re.DOTALL)


def _strip_comments(text: str) -> str:
    text = _RE_BLOCK_COMMENT.sub("", text)
    return _RE_LINE_COMMENT.sub("", text)


def _eval_width(range_str: str | None) -> int | str:
    if not range_str:
        return 1
    m = re.match(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]", range_str.strip())
    if m:
        hi, lo = int(m.group(1)), int(m.group(2))
        return abs(hi - lo) + 1
    return range_str.strip()


def _parse_ports(port_blob: str) -> list[dict[str, Any]]:
    ports: list[dict[str, Any]] = []
    # Split by commas at top level
    for raw in port_blob.split(","):
        chunk = " ".join(raw.strip().split())
        if not chunk:
            continue
        m = _RE_PORT.search(chunk)
        if not m:
            continue
        direction, net_type, sign_kw, custom_type, width_expr, name = m.groups()
        # Handle case where custom_type captured a keyword or was omitted
        if custom_type in ("logic", "wire", "reg", "signed", "unsigned"):
            custom_type = None
        ports.append({
            "name": name,
            "direction": direction,
            "type": custom_type or net_type or "logic",
            "signed": sign_kw == "signed",
            "width": _eval_width(width_expr),
            "raw_range": width_expr or "",
        })
    return ports


def _iter_files(root: Path):
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        yield p


def _normalize_tokens(name: str) -> set[str]:
    low = name.lower()
    for suffix in ("_rtl_shim", "_shim", "_fsm", "_pkg", "_top"):
        low = low.removesuffix(suffix)
    return {tok for tok in re.split(r"[^a-z0-9]+", low) if tok}


def _match_score(mod_name: str, file_stem: str) -> int:
    m_low = mod_name.lower()
    f_low = file_stem.lower()
    if m_low == f_low:
        return 100
    # Match e.g. pfc_m01_iloop <-> M01, sys_sup_fsm <-> sys_sup_fsm
    m_toks = _normalize_tokens(m_low)
    f_toks = _normalize_tokens(f_low)
    if f_low in m_toks:
        return 85
    if m_low in f_low or f_low in m_low:
        return 75
    overlap = m_toks & f_toks
    if overlap and len(overlap) >= min(len(m_toks), len(f_toks)):
        return 60
    return 0


def _classify_fixed_point(c_text: str | None) -> str:
    if not c_text:
        return "UNKNOWN"
    has_int = bool(re.search(r"\b(?:u?int(?:8|16|32|64)_t)\b", c_text))
    has_float = bool(re.search(r"\b(?:float|double)\b", c_text))
    if has_int and not has_float:
        return "PURE_FIXED"
    if has_int and has_float:
        return "PARTIAL"
    if has_float:
        return "FLOAT_ONLY"
    return "UNKNOWN"


def inspect_project(project_dir: str | Path) -> dict[str, Any]:
    """Scan ``project_dir`` and return a structured AMS/RTL project inventory."""
    root = Path(project_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Project directory not found: {root}")

    packages: list[dict[str, Any]] = []
    sv_modules: dict[str, dict[str, Any]] = {}
    c_sources: dict[Path, str] = {}
    cpp_sources: dict[Path, str] = {}
    headers: dict[Path, str] = {}
    makefiles: list[dict[str, Any]] = []

    for path in _iter_files(root):
        rel = path.relative_to(root).as_posix()
        suf = path.suffix.lower()
        name = path.name

        if suf in (".sv", ".svh", ".v"):
            text = _strip_comments(path.read_text(encoding="utf-8", errors="ignore"))
            for pkg_m in _RE_SV_PACKAGE.finditer(text):
                packages.append({"name": pkg_m.group(1), "file": rel})
            for mod_m in _RE_SV_MODULE.finditer(text):
                mname, param_blob, port_blob, body = mod_m.groups()
                ports = _parse_ports(port_blob)
                params = [
                    {"name": pm.group(1), "default": pm.group(2).strip()}
                    for pm in _RE_PARAM.finditer((param_blob or "") + "\n" + body)
                ]
                n_comb = len(re.findall(r"\balways_comb\b", body))
                n_ff = len(re.findall(r"\balways_ff\b", body))
                n_always = len(re.findall(r"\balways\s*@", body))
                clks = [p["name"] for p in ports if p["direction"] == "input" and _RE_CLK_NAME.search(p["name"])]
                rsts = [p["name"] for p in ports if p["direction"] == "input" and _RE_RST_NAME.search(p["name"])]
                is_seq = (n_ff > 0) or (bool(clks) and n_always > 0)
                sv_modules[mname] = {
                    "name": mname,
                    "file": rel,
                    "kind": "sequential" if is_seq else "combinational",
                    "always_comb": n_comb,
                    "always_ff": n_ff,
                    "clocks": clks,
                    "resets": rsts,
                    "clock_ownership": "INTERNAL_FF" if is_seq else "EXTERNAL",
                    "parameters": params,
                    "ports": ports,
                    "port_count": len(ports),
                    "body": body,  # stripped before final return
                }
        elif suf == ".c":
            c_sources[path] = path.read_text(encoding="utf-8", errors="ignore")
        elif suf in (".cpp", ".cc", ".cxx"):
            cpp_sources[path] = path.read_text(encoding="utf-8", errors="ignore")
        elif suf in (".h", ".hpp"):
            headers[path] = path.read_text(encoding="utf-8", errors="ignore")
        elif name == "Makefile" or name.endswith(".mk"):
            mk_text = path.read_text(encoding="utf-8", errors="ignore")
            defines = sorted(set(_RE_MAKE_DEFINE.findall(mk_text)))
            has_verilator = "verilator" in mk_text.lower()
            makefiles.append({
                "file": rel,
                "verilator": has_verilator,
                "defines": defines,
            })

    # Detect inter-module instantiations inside SV bodies
    all_mod_names = set(sv_modules.keys())
    connections: list[dict[str, str]] = []
    for mname, info in sv_modules.items():
        body = info.pop("body")
        inst_of: list[str] = []
        for other in sorted(all_mod_names):
            if other == mname:
                continue
            if re.search(rf"\b{re.escape(other)}\s+(?:#\s*\(.*?\)\s*)?[A-Za-z_]\w*\s*\(", body, re.DOTALL):
                inst_of.append(other)
                connections.append({"parent": mname, "child": other})
        info["instantiates"] = inst_of

    # Index Verilator shim includes: V<mod>.h -> cpp path
    verilator_shims: dict[str, list[str]] = {}
    for cpp_path, text in cpp_sources.items():
        rel = cpp_path.relative_to(root).as_posix()
        for inc in _RE_VERILATOR_INC.findall(text):
            verilator_shims.setdefault(inc, []).append(rel)

    # Correlate each SV module with C reference, C++ shim, RTL hook macros, fixed-point, external decisions
    modules_report: list[dict[str, Any]] = []
    for mname in sorted(sv_modules.keys()):
        info = sv_modules[mname]

        # Best matching C reference file
        best_c: tuple[int, Path | None] = (0, None)
        for c_path in c_sources:
            score = _match_score(mname, c_path.stem)
            if score > best_c[0]:
                best_c = (score, c_path)

        c_ref_path = best_c[1]
        c_ref_rel = c_ref_path.relative_to(root).as_posix() if c_ref_path else None
        c_text = c_sources[c_ref_path] if c_ref_path else None

        # Best matching C++ adapter / shim
        shims = list(verilator_shims.get(mname, []))
        if not shims:
            for cpp_path in cpp_sources:
                if "shim" in cpp_path.stem.lower() and _match_score(mname, cpp_path.stem) >= 75:
                    shims.append(cpp_path.relative_to(root).as_posix())

        # Detect #ifdef RTL hook macros & whether C file still has branches outside the RTL hook
        rtl_macros = sorted(set(_RE_IFDEF_MACRO.findall(c_text))) if c_text else []
        external_decisions = False
        if c_text and rtl_macros:
            # Heuristic: C file has #ifdef *_RTL_* AND still contains `if (` logic outside #else fallback
            # (or multiple functions in the C reference where only part is delegated to RTL)
            cleaned = _strip_comments(c_text)
            if cleaned.count("if (") + cleaned.count("if(") >= 3 and "#endif" in cleaned:
                after_endif = cleaned.split("#endif")[-1]
                if "if (" in after_endif or "if(" in after_endif or "switch" in after_endif:
                    external_decisions = True

        modules_report.append({
            "name": mname,
            "file": info["file"],
            "kind": info["kind"],
            "always_comb": info["always_comb"],
            "always_ff": info["always_ff"],
            "clocks": info["clocks"],
            "resets": info["resets"],
            "clock_ownership": info["clock_ownership"],
            "port_count": info["port_count"],
            "ports": info["ports"],
            "parameters": info["parameters"],
            "instantiates": info["instantiates"],
            "c_reference": c_ref_rel,
            "c_reference_status": "FOUND" if c_ref_rel else "MISSING",
            "adapter": shims[0] if shims else None,
            "adapter_status": "FOUND" if shims else "MISSING",
            "rtl_hook_macros": rtl_macros,
            "fixed_point": _classify_fixed_point(c_text),
            "external_decisions": "DETECTED" if external_decisions else "NONE",
            "equivalence": "NOT_VERIFIED",
        })

    # Collect C structs & enums from project headers
    c_structs: list[dict[str, str]] = []
    c_enums: list[dict[str, str]] = []
    for h_path, h_text in headers.items():
        rel = h_path.relative_to(root).as_posix()
        clean_h = _strip_comments(h_text)
        for sm in _RE_C_STRUCT.finditer(clean_h):
            c_structs.append({"name": sm.group(1), "file": rel})
        for em in _RE_C_ENUM.finditer(clean_h):
            c_enums.append({"name": em.group(1), "file": rel})

    n_comb = sum(1 for m in modules_report if m["kind"] == "combinational")
    n_seq = sum(1 for m in modules_report if m["kind"] == "sequential")
    n_with_adapter = sum(1 for m in modules_report if m["adapter_status"] == "FOUND")
    n_with_cref = sum(1 for m in modules_report if m["c_reference_status"] == "FOUND")

    return {
        "schema": "sim_ys.ams_project_inspect.v1",
        "project_root": str(root),
        "summary": {
            "digital_modules": len(modules_report),
            "combinational": n_comb,
            "sequential": n_seq,
            "packages": len(packages),
            "with_c_reference": n_with_cref,
            "with_adapter": n_with_adapter,
            "makefiles": len(makefiles),
            "verilator_makefiles": sum(1 for mk in makefiles if mk["verilator"]),
            "c_structs": len(c_structs),
            "c_enums": len(c_enums),
        },
        "packages": packages,
        "modules": modules_report,
        "connections": connections,
        "makefiles": makefiles,
        "c_types": {
            "structs": c_structs,
            "enums": c_enums,
        },
    }


def format_report_text(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"Project               {report['project_root']}",
        f"Digital modules       {s['digital_modules']}",
        f"Combinational         {s['combinational']}",
        f"Sequential            {s['sequential']}",
        f"SV Packages           {s['packages']}",
        f"With C reference      {s['with_c_reference']} / {s['digital_modules']}",
        f"With RTL adapter      {s['with_adapter']} / {s['digital_modules']}",
        f"Verilator Makefiles   {s['verilator_makefiles']} / {s['makefiles']}",
        "",
    ]
    for mod in report["modules"]:
        lines.append(mod["name"])
        lines.append(f"  SystemVerilog       FOUND ({mod['file']}, {mod['kind']}, {mod['port_count']} ports)")
        lines.append(f"  C reference         {mod['c_reference_status']}" + (f" ({mod['c_reference']})" if mod["c_reference"] else ""))
        lines.append(f"  Adapter             {mod['adapter_status']}" + (f" ({mod['adapter']})" if mod["adapter"] else ""))
        lines.append(f"  Fixed-point         {mod['fixed_point']}")
        lines.append(f"  Clock ownership     {mod['clock_ownership']}")
        if mod["external_decisions"] == "DETECTED":
            lines.append("  External decisions  DETECTED")
        lines.append(f"  Equivalence         {mod['equivalence']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect a mixed-signal/RTL chip project for SIM_YS AMS integration.")
    parser.add_argument("project_dir", help="Path to the chip project root directory")
    parser.add_argument("--json", action="store_true", help="Print structured JSON to stdout")
    parser.add_argument("--out", help="Optional path to write JSON report")
    args = parser.parse_args(argv)

    report = inspect_project(args.project_dir)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_report_text(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
