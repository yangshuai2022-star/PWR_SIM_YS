#!/usr/bin/env python3
"""Parse PLECS 4.x text models and export normalized SIM_YS JSON configs."""

from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|\{|\}|\[|\]|[^\s\{\}\[\]"]+')

SAFE_FUNCS: dict[str, Any] = {
    "pi": math.pi,
    "e": math.e,
    "inf": math.inf,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "abs": abs,
    "min": min,
    "max": max,
}


def parse_plecs_ast(text: str) -> list[tuple[str, Any]]:
    tokens = TOKEN_RE.findall(text)
    idx = 0
    total = len(tokens)

    def parse_value() -> Any:
        nonlocal idx
        if idx >= total:
            return ""
        tok = tokens[idx]
        if tok == "{":
            idx += 1
            items: list[tuple[str, Any]] = []
            while idx < total and tokens[idx] != "}":
                key = tokens[idx]
                idx += 1
                items.append((key, parse_value()))
            if idx < total and tokens[idx] == "}":
                idx += 1
            return items
        if tok == "[":
            idx += 1
            arr: list[str] = []
            while idx < total and tokens[idx] != "]":
                arr.append(tokens[idx])
                idx += 1
            if idx < total and tokens[idx] == "]":
                idx += 1
            return "[" + " ".join(arr) + "]"
        if tok.startswith('"'):
            parts: list[str] = []
            while idx < total and tokens[idx].startswith('"'):
                raw = tokens[idx][1:-1]
                raw = (
                    raw.replace("\\n", "\n")
                    .replace('\\"', '"')
                    .replace("\\t", "\t")
                    .replace("\\\\", "\\")
                )
                parts.append(raw)
                idx += 1
            return "".join(parts)
        idx += 1
        return tok

    root: list[tuple[str, Any]] = []
    while idx < total:
        key = tokens[idx]
        idx += 1
        root.append((key, parse_value()))
    return root


def _eval_ast_node(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, env)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        if node.id in SAFE_FUNCS:
            return SAFE_FUNCS[node.id]
        raise KeyError(f"Unknown symbol: {node.id}")
    if isinstance(node, ast.UnaryOp):
        v = _eval_ast_node(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return +v
        if isinstance(node.op, ast.USub):
            return -v
        raise ValueError(f"Unsupported unary op: {type(node.op).__name__}")
    if isinstance(node, ast.BinOp):
        left = _eval_ast_node(node.left, env)
        right = _eval_ast_node(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Pow):
            return left ** right
        raise ValueError(f"Unsupported binary op: {type(node.op).__name__}")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = SAFE_FUNCS.get(node.func.id)
        if callable(fn):
            args = [_eval_ast_node(a, env) for a in node.args]
            return fn(*args)
    raise ValueError(f"Unsupported expression node: {type(node).__name__}")


def eval_expr(expr: str, env: dict[str, Any]) -> Any:
    text = str(expr).strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        parts = [p.strip() for p in re.split(r"[\s,;]+", inner) if p.strip()]
        out: list[Any] = []
        for p in parts:
            out.append(eval_expr(p, env))
        return out
    try:
        tree = ast.parse(text.replace("^", "**"), mode="eval")
        return _eval_ast_node(tree, env)
    except Exception:
        return text


def eval_init_commands(cmd_text: str) -> dict[str, Any]:
    env: dict[str, Any] = {}
    for line in cmd_text.replace(";", "\n").splitlines():
        line = re.sub(r"%.*$", "", line).strip()
        if not line or "=" not in line:
            continue
        lhs, rhs = line.split("=", 1)
        var = lhs.strip()
        if re.match(r"^[A-Za-z_]\w*$", var):
            val = eval_expr(rhs.strip(), env)
            if isinstance(val, (int, float)):
                env[var] = float(val)
    return env


def _flatten_conn(conn_items: list[tuple[str, Any]], parent_type: str = "") -> list[dict[str, Any]]:
    d: dict[str, Any] = {}
    branches: list[Any] = []
    for k, v in conn_items:
        if k == "Branch":
            branches.append(v)
        else:
            d[k] = v
    ctype = d.get("Type") or parent_type
    out: list[dict[str, Any]] = []
    if d.get("SrcComponent") and d.get("DstComponent"):
        out.append(
            {
                "type": ctype,
                "src": d.get("SrcComponent"),
                "src_terminal": d.get("SrcTerminal"),
                "dst": d.get("DstComponent"),
                "dst_terminal": d.get("DstTerminal"),
            }
        )
    elif d.get("DstComponent"):
        out.append(
            {
                "type": ctype,
                "src": d.get("SrcComponent"),
                "src_terminal": d.get("SrcTerminal"),
                "dst": d.get("DstComponent"),
                "dst_terminal": d.get("DstTerminal"),
            }
        )
    for br in branches:
        for child in _flatten_conn(br, ctype):
            if child["src"] is None and d.get("SrcComponent"):
                child["src"] = d.get("SrcComponent")
                child["src_terminal"] = d.get("SrcTerminal")
            out.append(child)
    return out


def extract_schematic(items: list[tuple[str, Any]], env: dict[str, Any]) -> dict[str, Any]:
    comps: list[dict[str, Any]] = []
    conns: list[dict[str, Any]] = []
    for k, v in items:
        if k == "Component":
            meta: dict[str, Any] = {}
            raw_params: dict[str, str] = {}
            sub_sch = None
            for ck, cv in v:
                if ck == "Parameter":
                    pd = dict(cv)
                    var = str(pd.get("Variable", ""))
                    if var:
                        raw_params[var] = str(pd.get("Value", ""))
                elif ck == "Schematic":
                    sub_sch = cv
                else:
                    meta[ck] = cv
            local_env = dict(env)
            evaluated: dict[str, Any] = {}
            for pk, pv in raw_params.items():
                val = eval_expr(pv, local_env)
                evaluated[pk] = val
                if isinstance(val, (int, float)):
                    local_env[pk] = float(val)
            comp_rec: dict[str, Any] = {
                "name": meta.get("Name", ""),
                "type": meta.get("Type", ""),
                "params": evaluated,
                "raw_params": raw_params,
            }
            if "SrcComponent" in meta:
                comp_rec["src_component"] = meta["SrcComponent"]
            if sub_sch is not None:
                comp_rec["subsystem"] = extract_schematic(sub_sch, local_env)
            comps.append(comp_rec)
        elif k == "Connection":
            conns.extend(_flatten_conn(v))
    return {"components": comps, "connections": conns}


def parse_plecs_file(path: Path) -> dict[str, Any]:
    txt = path.read_text(encoding="utf-8", errors="replace")
    ast_root = parse_plecs_ast(txt)
    plecs_items = None
    for k, v in ast_root:
        if k == "Plecs":
            plecs_items = v
            break
    if plecs_items is None:
        raise ValueError(f"No top-level Plecs block in {path}")

    header: dict[str, Any] = {}
    schematic_items: list[tuple[str, Any]] = []
    for k, v in plecs_items:
        if k == "Schematic":
            schematic_items = v
        elif isinstance(v, str):
            header[k] = v

    env = eval_init_commands(header.get("InitializationCommands", ""))
    schematic = extract_schematic(schematic_items, env)

    return {
        "name": header.get("Name", path.stem),
        "version": header.get("Version", ""),
        "simulation": {
            "start_time_s": float(eval_expr(header.get("StartTime", "0.0"), env) or 0.0),
            "time_span_s": float(eval_expr(header.get("TimeSpan", "0.1"), env) or 0.1),
            "solver": header.get("Solver", "auto"),
            "max_step_s": float(eval_expr(header.get("MaxStep", "5e-7"), env) or 5e-7),
            "init_step_s": float(eval_expr(header.get("InitStep", "5e-7"), env) or 5e-7),
            "rel_tol": float(eval_expr(header.get("RelTol", "1e-5"), env) or 1e-5),
            "init_vars": env,
        },
        "schematic": schematic,
    }


def _find_comp(comps: list[dict[str, Any]], comp_type: str | None = None, name: str | None = None) -> dict[str, Any] | None:
    for c in comps:
        if comp_type is not None and c["type"] != comp_type:
            continue
        if name is not None and c["name"] != name:
            continue
        return c
    return None


def _num(comp: dict[str, Any] | None, key: str, default: float) -> float:
    if comp is None:
        return default
    v = comp["params"].get(key, default)
    if isinstance(v, (int, float)) and math.isfinite(float(v)):
        return float(v)
    return default


def export_sim_ys_model(plecs_path: Path) -> dict[str, Any]:
    parsed = parse_plecs_file(plecs_path)
    comps = parsed["schematic"]["components"]
    by_name = {c["name"]: c for c in comps}

    types = Counter(c["type"] for c in comps)
    scopes = [c["name"] for c in comps if c["type"] == "Scope"]

    # Detect single-phase Boost PFC with PI + Charge-Time / Off-Time SR control
    v_ac = _find_comp(comps, "ACVoltageSource")
    l1 = by_name.get("L1") or _find_comp(comps, "Inductor")
    fet = _find_comp(comps, "MosfetWithDiode")
    d5 = by_name.get("D5")
    cout = by_name.get("Cout")
    cout1 = by_name.get("Cout1")
    rload = by_name.get("Rload") or _find_comp(comps, "Resistor")
    resr = by_name.get("Resr")
    resr1 = by_name.get("Resr1")
    resr3 = by_name.get("Resr3")
    pi_sub = _find_comp(comps, "Subsystem", "PI4") or _find_comp(comps, "Subsystem")

    if not (v_ac and l1 and fet and cout and pi_sub):
        raise ValueError(
            f"Model {plecs_path.name} parsed ({len(comps)} components), "
            "but auto-export currently maps Boost PFC charge/off-timer topologies."
        )

    v_peak = _num(v_ac, "V", 311.0)
    w_rad = _num(v_ac, "w", 2.0 * math.pi * 50.0)
    freq_hz = w_rad / (2.0 * math.pi)
    rms_v = v_peak / math.sqrt(2.0)

    vo_set = _num(by_name.get("Vo_set"), "Value", 400.0)
    zoh_ts = _num(by_name.get("zoh"), "Ts", 10e-6)
    rms_blk = by_name.get("RMS Value")
    rms_ts = _num(rms_blk, "ts", 1e-4)
    rms_fs = _num(rms_blk, "fs", freq_hz)

    iac_tf = by_name.get("Transfer Fcn")
    iac_lpf_wc = 2.0 * math.pi * 1000.0
    if iac_tf and isinstance(iac_tf["params"].get("Denominator"), list):
        den = iac_tf["params"]["Denominator"]
        if len(den) >= 2 and isinstance(den[1], (int, float)):
            iac_lpf_wc = float(den[1])

    gain_vrms = _num(by_name.get("Gain"), "K", 0.01)
    gain_on = _num(by_name.get("Gain1"), "K", 1e3)
    gain_off = _num(by_name.get("Gain2"), "K", 1e3)
    gain_vac_disp = _num(by_name.get("Gain4"), "K", 0.075)
    off_thresh = _num(by_name.get("Constant"), "Value", 0.9)

    kp = _num(pi_sub, "kp", 0.0085)
    ki_time = _num(pi_sub, "ki", 5e-3)
    ts_pi = _num(pi_sub, "ts", 1.0 / 66e3)
    u_max = _num(pi_sub, "uplimt", 65.0)
    u_min = _num(pi_sub, "lowlimt", 0.001)

    return {
        "schema": "sim_ys.plecs_import.v1",
        "model_family": "boost_pfc_charge_offtime",
        "name": parsed["name"],
        "source_plecs": str(plecs_path),
        "plecs_version": parsed["version"],
        "simulation": parsed["simulation"],
        "power_stage": {
            "ac_source": {
                "v_peak_v": v_peak,
                "rms_v": rms_v,
                "freq_hz": freq_hz,
                "phase_rad": _num(v_ac, "phi", 0.0),
            },
            "inductor": {
                "l_h": _num(l1, "L", 330e-6),
                "r_esr_ohm": _num(resr1, "R", 20e-3),
                "i_init_a": _num(l1, "i_init", 0.0),
            },
            "mosfet": {
                "r_on_ohm": _num(fet, "Ron", 0.1),
            },
            "boost_diode": {
                "vf_v": _num(d5, "Vf", 1.5),
                "r_on_ohm": _num(d5, "Ron", 0.0),
            },
            "rect_cap": {
                "c_f": _num(cout1, "C", 1e-6),
                "r_esr_ohm": _num(resr3, "R", 2e-3),
                "v_init_v": _num(cout1, "v_init", 300.0),
            },
            "bus_cap": {
                "c_f": _num(cout, "C", 760e-6),
                "r_esr_ohm": _num(resr, "R", 20e-3),
                "v_init_v": _num(cout, "v_init", 0.0),
            },
            "load": {
                "type": "const_r",
                "r_ohm": _num(rload, "R", 600.0),
            },
        },
        "control": {
            "vo_set_v": vo_set,
            "zoh_ts_s": zoh_ts,
            "rms_ts_s": rms_ts,
            "rms_fs_hz": rms_fs,
            "iac_lpf_wc_rad_s": iac_lpf_wc,
            "vac_disp_scale": gain_vac_disp,
            "int_on_gain": gain_vrms * gain_on,
            "int_off_gain": gain_off,
            "int_off_threshold": off_thresh,
            "pi": {
                "kp": kp,
                "ki_eff": kp / ki_time,
                "ki_param_s": ki_time,
                "ts_s": ts_pi,
                "u_min": u_min,
                "u_max": u_max,
            },
        },
        "netlist_summary": {
            "component_count": len(comps),
            "connection_count": len(parsed["schematic"]["connections"]),
            "component_types": dict(sorted(types.items())),
            "scopes": scopes,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect, export, and run PLECS 4.x models in SIM_YS.")
    parser.add_argument("--inspect", type=Path, help="Print parsed summary of a .plecs file.")
    parser.add_argument("--export", type=Path, help="Export a supported .plecs model to SIM_YS JSON.")
    parser.add_argument("--run", type=Path, help="Import a .plecs model to JSON and execute in build/run_plecs_model.")
    parser.add_argument("--out", type=Path, help="Output JSON path for --export / --run.")
    parser.add_argument("--wfs-out", type=Path, help="Output .wfs path for --run.")
    parser.add_argument("--t-stop", type=float, default=0.5, help="Simulation duration in seconds for --run (default: 0.5).")
    parser.add_argument("--no-scope", action="store_true", help="Do not auto-open or reload Waveform Scope after --run.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]

    if args.inspect:
        parsed = parse_plecs_file(args.inspect)
        comps = parsed["schematic"]["components"]
        print(f"Name: {parsed['name']} (PLECS {parsed['version']})")
        print(f"Sim:  TimeSpan={parsed['simulation']['time_span_s']}s, MaxStep={parsed['simulation']['max_step_s']}s, RelTol={parsed['simulation']['rel_tol']}")
        print(f"Vars: {parsed['simulation']['init_vars']}")
        print(f"Components ({len(comps)}): {dict(sorted(Counter(c['type'] for c in comps).items()))}")
        for c in comps:
            if c["type"] not in ("FreeText", "Display", "Scope") and c["params"]:
                print(f"  - [{c['type']}] {c['name']}: {c['params']}")
        return 0

    src_plecs = args.run or args.export
    if src_plecs is not None:
        data = export_sim_ys_model(src_plecs)
        out_path = args.out or (repo_root / "models" / "plecs_imported" / f"{src_plecs.stem}.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Exported {src_plecs.name} -> {out_path} ({data['netlist_summary']['component_count']} components)")

        if args.run is not None:
            runner = repo_root / "build" / "run_plecs_model"
            if not runner.is_file():
                subprocess.run(["make", "-C", str(repo_root), "build/run_plecs_model"], check=True)
            wfs_path = args.wfs_out or (repo_root / "build" / f"{src_plecs.stem}.wfs")
            wfs_path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    str(runner),
                    "--config",
                    str(out_path),
                    "--t-stop",
                    str(args.t_stop),
                    "--wfs-out",
                    str(wfs_path),
                ],
                cwd=repo_root,
                check=True,
            )
            if not args.no_scope:
                for p in (repo_root, repo_root / "scope"):
                    t = str(p)
                    if t not in sys.path:
                        sys.path.insert(0, t)
                from waveform_scope.scope_ipc import open_or_reload_scope

                scope_status = open_or_reload_scope(wfs_path, repo_root=repo_root)
                print(f"Scope {scope_status}: {wfs_path}")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
