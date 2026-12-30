#!/usr/bin/env python3
"""Direct CLI wrappers for SIM_YS Core ABI v2: POP, PAC, and run divergence comparison."""

from __future__ import annotations

import argparse
import cmath
import csv
import ctypes
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "python", ROOT / "scope"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from sim_ys._core import (  # noqa: E402
    SimCktComplex,
    SimCktDiagReport,
    SimCktDiodeParams,
    SimCktPacConfig,
    SimCktPwlStats,
    SimCktScaleStats,
    SimPopResult,
    SimStats,
    SimVvMetrics,
    bind_circuit_api,
    load_core_library,
)


def _node(lib: ctypes.CDLL, ckt: int, name: str) -> int:
    return int(lib.sim_ys_ckt_node(ckt, name.encode("utf-8")))


def _diode_params(lib: ctypes.CDLL, spec: dict[str, Any] | None) -> SimCktDiodeParams:
    dp = lib.sim_ys_ckt_diode_default()
    if isinstance(spec, dict):
        if "vf_v" in spec:
            dp.vf_v = float(spec["vf_v"])
        if "vf" in spec:
            dp.vf_v = float(spec["vf"])
        if "g_on" in spec:
            dp.g_on_s = float(spec["g_on"])
        if "g_on_s" in spec:
            dp.g_on_s = float(spec["g_on_s"])
        if "g_off" in spec:
            dp.g_off_s = float(spec["g_off"])
        if "g_off_s" in spec:
            dp.g_off_s = float(spec["g_off_s"])
    return dp


def _assemble_netlist(
    lib: ctypes.CDLL,
    netlist_path: Path,
    *,
    rtol: float | None = None,
    max_step: float | None = None,
    atol_v: float | None = None,
    atol_i: float | None = None,
    gmin: float | None = None,
    pwl_accel: bool | None = None,
) -> tuple[int, dict[str, Any], list[str], dict[str, int]]:
    data = json.loads(netlist_path.read_text(encoding="utf-8"))
    if data.get("schema") != "sim_ys.mna_netlist.v1":
        raise ValueError(f"Expected schema sim_ys.mna_netlist.v1, got {data.get('schema')!r}")
    dsp_bind = data.get("dsp_bindings") or {}
    if dsp_bind.get("modulators") or data.get("control"):
        raise ValueError(
            "Netlist contains active DSP modulators/control. "
            "Direct ABI v2 POP/PAC CLI supports passive/open-loop/source-driven circuits; "
            "use 'sim-ys run' for closed-loop DSP netlists."
        )
    sim_cfg = data.get("simulation") or {}
    cfg = lib.sim_ys_ckt_default_config()
    if "rtol" in sim_cfg:
        cfg.rtol = float(sim_cfg["rtol"])
    if "max_step_s" in sim_cfg:
        cfg.max_step = float(sim_cfg["max_step_s"])
    if "atol_v" in sim_cfg:
        cfg.atol_v = float(sim_cfg["atol_v"])
    if "atol_i" in sim_cfg:
        cfg.atol_i = float(sim_cfg["atol_i"])
    if "gmin_s" in sim_cfg:
        cfg.gmin_s = float(sim_cfg["gmin_s"])
    if rtol is not None:
        cfg.rtol = rtol
    if max_step is not None:
        cfg.max_step = max_step
    if atol_v is not None:
        cfg.atol_v = atol_v
    if atol_i is not None:
        cfg.atol_i = atol_i
    if gmin is not None:
        cfg.gmin_s = gmin
    cfg.initial_step = min(cfg.initial_step, cfg.max_step)

    ckt = lib.sim_ys_ckt_create(ctypes.byref(cfg))
    if not ckt:
        raise RuntimeError("sim_ys_ckt_create returned NULL")
    if pwl_accel is not None:
        lib.sim_ys_ckt_set_pwl_accel(ckt, 1 if pwl_accel else 0)
    elif "pwl_accel" in sim_cfg:
        lib.sim_ys_ckt_set_pwl_accel(ckt, 1 if sim_cfg["pwl_accel"] else 0)

    nodes_seen: list[str] = []
    elem_ids: dict[str, int] = {}

    def reg_node(name: str) -> int:
        nid = _node(lib, ckt, str(name))
        if nid > 0 and str(name) not in nodes_seen:
            nodes_seen.append(str(name))
        return nid

    try:
        for el in data.get("elements") or []:
            etype = str(el.get("type", "")).lower()
            name = str(el.get("name", ""))
            nb = name.encode("utf-8")
            eid = -1
            if etype == "vdc":
                eid = lib.sim_ys_ckt_add_vdc(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["v"]), float(el.get("r_ser", 0.0)),
                )
            elif etype == "vac":
                eid = lib.sim_ys_ckt_add_vac(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["v_peak"]), float(el["freq_hz"]),
                    float(el.get("phase_rad", 0.0)), float(el.get("r_ser", 0.0)),
                )
            elif etype == "vpulse":
                eid = lib.sim_ys_ckt_add_vpulse(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el.get("v_low", 0.0)), float(el["v_high"]),
                    float(el.get("t_delay", 0.0)), float(el["period"]),
                    float(el["on_time"]), float(el.get("r_ser", 0.0)),
                )
            elif etype == "idc":
                eid = lib.sim_ys_ckt_add_idc(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]), float(el["i"]),
                )
            elif etype == "resistor":
                eid = lib.sim_ys_ckt_add_resistor(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]), float(el["r"]),
                )
            elif etype == "resistor_step":
                eid = lib.sim_ys_ckt_add_resistor_step(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["r_init"]), float(el["r_step"]), float(el["t_step"]),
                )
            elif etype == "capacitor":
                eid = lib.sim_ys_ckt_add_capacitor(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["c"]), float(el.get("r_esr", 0.0)), float(el.get("v_init", 0.0)),
                )
            elif etype == "inductor":
                eid = lib.sim_ys_ckt_add_inductor(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["l"]), float(el.get("r_ser", 0.0)), float(el.get("i_init", 0.0)),
                )
            elif etype == "sat_inductor":
                eid = lib.sim_ys_ckt_add_sat_inductor(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["l0"]), float(el["l_sat"]), float(el["i_sat"]),
                    float(el.get("r_ser", 0.0)), float(el.get("i_init", 0.0)),
                )
            elif etype in ("coupled_inductor", "transformer"):
                eid = lib.sim_ys_ckt_add_transformer(
                    ckt, nb,
                    reg_node(el["p_pos"]), reg_node(el["p_neg"]),
                    reg_node(el["s_pos"]), reg_node(el["s_neg"]),
                    float(el["ratio"]), float(el.get("l_mag", 0.0)), float(el.get("r_mag", 0.0)),
                )
            elif etype == "diode":
                dp = _diode_params(lib, el)
                eid = lib.sim_ys_ckt_add_diode(
                    ckt, nb, reg_node(el["a"]), reg_node(el["k"]), ctypes.byref(dp),
                )
            elif etype == "diode_bridge":
                dp = _diode_params(lib, el)
                eid = lib.sim_ys_ckt_add_diode_bridge(
                    ckt, nb,
                    reg_node(el["ac_p"]), reg_node(el["ac_n"]),
                    reg_node(el["dc_pos"]), reg_node(el["dc_neg"]),
                    ctypes.byref(dp),
                )
            elif etype == "cpl":
                eid = lib.sim_ys_ckt_add_cpl(
                    ckt, nb, reg_node(el["p"]), reg_node(el["n"]),
                    float(el["power_w"]), float(el["v_min_foldback_v"]),
                )
            elif etype == "vcvs":
                eid = lib.sim_ys_ckt_add_vcvs(
                    ckt, nb,
                    reg_node(el["out_p"]), reg_node(el["out_n"]),
                    reg_node(el["ctrl_p"]), reg_node(el["ctrl_n"]),
                    float(el["gain"]), float(el.get("r_out", 0.0)),
                )
            elif etype == "vccs":
                eid = lib.sim_ys_ckt_add_vccs(
                    ckt, nb,
                    reg_node(el["out_p"]), reg_node(el["out_n"]),
                    reg_node(el["ctrl_p"]), reg_node(el["ctrl_n"]),
                    float(el["gm"]),
                )
            elif etype == "ota":
                eid = lib.sim_ys_ckt_add_ota(
                    ckt, nb,
                    reg_node(el["out_p"]), reg_node(el["out_n"]),
                    reg_node(el["ctrl_p"]), reg_node(el["ctrl_n"]),
                    float(el["gm"]), float(el["i_min"]), float(el["i_max"]),
                )
            elif etype == "cccs":
                ctrl_id = int(lib.sim_ys_ckt_find_elem(ckt, str(el["ctrl_elem"]).encode("utf-8")))
                eid = lib.sim_ys_ckt_add_cccs(
                    ckt, nb, reg_node(el["out_p"]), reg_node(el["out_n"]), ctrl_id, float(el["gain"]),
                )
            elif etype == "ccvs":
                ctrl_id = int(lib.sim_ys_ckt_find_elem(ckt, str(el["ctrl_elem"]).encode("utf-8")))
                eid = lib.sim_ys_ckt_add_ccvs(
                    ckt, nb, reg_node(el["out_p"]), reg_node(el["out_n"]),
                    ctrl_id, float(el["transresistance"]), float(el.get("r_out", 0.0)),
                )
            else:
                raise ValueError(f"Unsupported element type for direct ABI v2 CLI: {etype!r} ({name})")
            if eid < 0:
                raise RuntimeError(f"Failed to add element {name!r} ({etype})")
            elem_ids[name] = int(eid)
        return ckt, data, nodes_seen, elem_ids
    except Exception:
        lib.sim_ys_ckt_destroy(ckt)
        raise


def _parse_pwl_arg(val: str | None) -> bool | None:
    if val is None:
        return None
    low = val.lower()
    if low in ("on", "1", "true"):
        return True
    if low in ("off", "0", "false"):
        return False
    raise ValueError(f"Invalid --pwl-accel value: {val!r} (expected on|off)")


def _cmd_pop(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="sim-ys pop", description="Periodic operating point (POP) shooting solver via ABI v2")
    ap.add_argument("netlist", type=Path)
    ap.add_argument("--period", type=float, required=True, help="Period in seconds")
    ap.add_argument("--t0", type=float, default=0.0, help="Initial phase time in seconds")
    ap.add_argument("--max-iters", type=int, default=None)
    ap.add_argument("--rel-tol", type=float, default=None)
    ap.add_argument("--abs-tol", type=float, default=None)
    ap.add_argument("--fd-eps", type=float, default=None)
    ap.add_argument("--warmup", type=int, default=None)
    ap.add_argument("--rtol", type=float, default=None)
    ap.add_argument("--max-step", type=float, default=None)
    ap.add_argument("--atol-v", type=float, default=None)
    ap.add_argument("--atol-i", type=float, default=None)
    ap.add_argument("--gmin", type=float, default=None)
    ap.add_argument("--pwl-accel", choices=("on", "off"), default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    t_start = time.perf_counter()
    try:
        lib = bind_circuit_api(load_core_library())
        ckt, _data, nodes, elem_ids = _assemble_netlist(
            lib, args.netlist,
            rtol=args.rtol, max_step=args.max_step,
            atol_v=args.atol_v, atol_i=args.atol_i,
            gmin=args.gmin, pwl_accel=_parse_pwl_arg(args.pwl_accel),
        )
    except Exception as exc:
        out = {"schema": "sim_ys.pop.v1", "status": "config_error", "error": str(exc)}
        print(json.dumps(out, indent=2) if args.json else f"sim-ys pop: {exc}", file=sys.stdout if args.json else sys.stderr)
        return 2

    try:
        diag = SimCktDiagReport()
        compiled = lib.sim_ys_ckt_compile(ckt, args.t0)
        lib.sim_ys_ckt_get_last_diag(ckt, ctypes.byref(diag))
        if not compiled or diag.is_fatal:
            out = {"schema": "sim_ys.pop.v1", "status": "compile_error", "topology_diag": diag.to_dict()}
            print(json.dumps(out, indent=2) if args.json else f"sim-ys pop: compile failed: {diag.message.decode(errors='replace')}")
            return 3

        pcfg = lib.sim_ys_pop_default_config(args.period)
        if args.max_iters is not None:
            pcfg.max_iters = args.max_iters
        if args.rel_tol is not None:
            pcfg.rel_tol = args.rel_tol
        if args.abs_tol is not None:
            pcfg.abs_tol = args.abs_tol
        if args.fd_eps is not None:
            pcfg.fd_eps = args.fd_eps
        if args.warmup is not None:
            pcfg.warmup_periods = args.warmup

        pres = SimPopResult()
        ok = bool(lib.sim_ys_ckt_pop_solve(ckt, args.t0, ctypes.byref(pcfg), ctypes.byref(pres)))
        pwl = SimCktPwlStats()
        scale = SimCktScaleStats()
        stats = SimStats()
        vv = SimVvMetrics()
        lib.sim_ys_ckt_get_pwl_stats(ckt, ctypes.byref(pwl))
        lib.sim_ys_ckt_get_scale_stats(ckt, ctypes.byref(scale))
        lib.sim_ys_ckt_stats(ckt, ctypes.byref(stats))
        lib.sim_ys_ckt_get_vv_metrics(ckt, ctypes.byref(vv))

        node_v = {n: float(lib.sim_ys_ckt_node_v(ckt, lib.sim_ys_ckt_find_node(ckt, n.encode("utf-8")))) for n in nodes}
        elem_i = {e: float(lib.sim_ys_ckt_elem_i(ckt, eid)) for e, eid in elem_ids.items()}
        payload = {
            "schema": "sim_ys.pop.v1",
            "status": "ok" if (ok and pres.converged) else "not_converged",
            "netlist": str(args.netlist),
            "period_s": args.period,
            "t0_s": args.t0,
            "elapsed_ms": round((time.perf_counter() - t_start) * 1e3, 3),
            "pop_result": pres.to_dict(),
            "node_voltages_v": node_v,
            "elem_currents_a": elem_i,
            "stats": stats.to_dict(),
            "pwl_stats": pwl.to_dict(),
            "scale_stats": scale.to_dict(),
            "vv_metrics": vv.to_dict(),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"status={payload['status']} converged={pres.converged} iters={pres.iterations} "
                f"residual={pres.residual_norm:.3e} initial_residual={pres.initial_residual_norm:.3e} "
                f"eval_periods={pres.eval_periods} elapsed_ms={payload['elapsed_ms']:.3f}"
            )
        return 0 if (ok and pres.converged) else 4
    finally:
        lib.sim_ys_ckt_destroy(ckt)


def _cmd_pac(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="sim-ys pac", description="Analytic monodromy periodic small-signal AC (PAC) via ABI v2")
    ap.add_argument("netlist", type=Path)
    ap.add_argument("--period", type=float, required=True)
    ap.add_argument("--t0", type=float, default=0.0)
    ap.add_argument("--perturb-elem", required=True)
    ap.add_argument("--perturb-eps", type=float, default=1e-3)
    ap.add_argument("--state-fd-eps", type=float, default=1e-6)
    ap.add_argument("--probe-kind", choices=("diff_v", "elem_i"), default="diff_v")
    ap.add_argument("--obs-pos", default="out")
    ap.add_argument("--obs-neg", default="0")
    ap.add_argument("--obs-elem", default=None)
    ap.add_argument("--f-start", type=float, required=True)
    ap.add_argument("--f-stop", type=float, required=True)
    ap.add_argument("--points", type=int, default=20)
    ap.add_argument("--pop-first", action="store_true")
    ap.add_argument("--pwl-accel", choices=("on", "off"), default=None)
    ap.add_argument("--rtol", type=float, default=None)
    ap.add_argument("--max-step", type=float, default=None)
    ap.add_argument("--out-csv", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.f_start <= 0 or args.f_stop < args.f_start or args.points < 1:
        print("sim-ys pac: require 0 < f-start <= f-stop and points >= 1", file=sys.stderr)
        return 2

    t_start = time.perf_counter()
    try:
        lib = bind_circuit_api(load_core_library())
        ckt, _data, _nodes, elem_ids = _assemble_netlist(
            lib, args.netlist,
            rtol=args.rtol, max_step=args.max_step,
            pwl_accel=_parse_pwl_arg(args.pwl_accel),
        )
    except Exception as exc:
        out = {"schema": "sim_ys.pac.v1", "status": "config_error", "error": str(exc)}
        print(json.dumps(out, indent=2) if args.json else f"sim-ys pac: {exc}", file=sys.stdout if args.json else sys.stderr)
        return 2

    try:
        diag = SimCktDiagReport()
        if not lib.sim_ys_ckt_compile(ckt, args.t0):
            lib.sim_ys_ckt_get_last_diag(ckt, ctypes.byref(diag))
            out = {"schema": "sim_ys.pac.v1", "status": "compile_error", "topology_diag": diag.to_dict()}
            print(json.dumps(out, indent=2) if args.json else f"sim-ys pac: compile failed: {diag.message.decode(errors='replace')}")
            return 3

        pop_res_dict = None
        if args.pop_first:
            pcfg = lib.sim_ys_pop_default_config(args.period)
            pres = SimPopResult()
            if not lib.sim_ys_ckt_pop_solve(ckt, args.t0, ctypes.byref(pcfg), ctypes.byref(pres)):
                out = {"schema": "sim_ys.pac.v1", "status": "pop_failed", "pop_result": pres.to_dict()}
                print(json.dumps(out, indent=2) if args.json else "sim-ys pac: POP solve failed")
                return 4
            pop_res_dict = pres.to_dict()

        if args.perturb_elem not in elem_ids:
            print(f"sim-ys pac: perturb element not found: {args.perturb_elem!r}", file=sys.stderr)
            return 2

        pac = SimCktPacConfig()
        pac.period_s = args.period
        pac.perturb_elem_id = elem_ids[args.perturb_elem]
        pac.perturb_eps = args.perturb_eps
        pac.state_fd_eps = args.state_fd_eps
        if args.probe_kind == "elem_i":
            if not args.obs_elem or args.obs_elem not in elem_ids:
                print(f"sim-ys pac: obs element not found: {args.obs_elem!r}", file=sys.stderr)
                return 2
            pac.probe_kind = 1
            pac.obs_elem_id = elem_ids[args.obs_elem]
        else:
            pos_id = int(lib.sim_ys_ckt_find_node(ckt, args.obs_pos.encode("utf-8")))
            neg_id = int(lib.sim_ys_ckt_find_node(ckt, args.obs_neg.encode("utf-8")))
            if pos_id < 0 or neg_id < 0:
                print(f"sim-ys pac: invalid obs nodes ({args.obs_pos!r}, {args.obs_neg!r})", file=sys.stderr)
                return 2
            pac.probe_kind = 0
            pac.obs_pos = pos_id
            pac.obs_neg = neg_id

        freqs = np.array([args.f_start]) if args.points == 1 else np.geomspace(args.f_start, args.f_stop, args.points)
        c_freqs = (ctypes.c_double * len(freqs))(*[float(f) for f in freqs])
        c_resp = (SimCktComplex * len(freqs))()
        ok = bool(lib.sim_ys_ckt_pop_ac(ckt, args.t0, ctypes.byref(pac), c_freqs, len(freqs), c_resp))
        if not ok:
            out = {"schema": "sim_ys.pac.v1", "status": "pac_failed", "netlist": str(args.netlist)}
            print(json.dumps(out, indent=2) if args.json else "sim-ys pac: sim_ys_ckt_pop_ac failed")
            return 4

        rows = []
        for f, z in zip(freqs, c_resp):
            val = complex(z.real, z.imag)
            mag = abs(val)
            mag_db = 20.0 * math.log10(max(mag, 1e-300))
            phase_deg = math.degrees(cmath.phase(val))
            rows.append({
                "freq_hz": float(f),
                "real": float(z.real),
                "imag": float(z.imag),
                "mag": float(mag),
                "mag_db": float(mag_db),
                "phase_deg": float(phase_deg),
            })

        if args.out_csv is not None:
            args.out_csv.parent.mkdir(parents=True, exist_ok=True)
            with args.out_csv.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=["freq_hz", "real", "imag", "mag", "mag_db", "phase_deg"])
                w.writeheader()
                w.writerows(rows)

        payload = {
            "schema": "sim_ys.pac.v1",
            "status": "ok",
            "netlist": str(args.netlist),
            "period_s": args.period,
            "elapsed_ms": round((time.perf_counter() - t_start) * 1e3, 3),
            "pop_result": pop_res_dict,
            "points": len(rows),
            "out_csv": str(args.out_csv) if args.out_csv else None,
            "response": rows,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"status=ok points={len(rows)} f0={rows[0]['freq_hz']:.3g}Hz mag0={rows[0]['mag_db']:.3f}dB phase0={rows[0]['phase_deg']:.2f}deg elapsed_ms={payload['elapsed_ms']:.3f}")
        return 0
    finally:
        lib.sim_ys_ckt_destroy(ckt)


def _compare_json_runs(ref_path: Path, act_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    ref_d = json.loads(ref_path.read_text(encoding="utf-8"))
    act_d = json.loads(act_path.read_text(encoding="utf-8"))
    ref_p = {p["id"]: p for p in ref_d.get("probes", [])}
    act_p = {p["id"]: p for p in act_d.get("probes", [])}
    wanted = [s.strip() for s in args.signals.split(",") if s.strip()] if args.signals else sorted(set(ref_p) & set(act_p))
    if not wanted:
        raise ValueError("No common probes found to compare")

    metrics = ("mean", "min", "max", "p2p", "rms", "final")
    first_div = None
    summary = []
    for sig in wanted:
        if sig not in ref_p or sig not in act_p:
            first_div = first_div or {"signal": sig, "metric": "presence", "t_s": None, "unit": "", "ref": 1, "actual": 0, "abs_err": 1, "threshold": 0}
            continue
        unit = ref_p[sig].get("unit", "")
        tol = args.tol_i if unit == "A" else (args.tol_v if unit == "V" else args.tol_default)
        max_err = 0.0
        max_metric = None
        for m in metrics:
            rv = ref_p[sig].get(m)
            av = act_p[sig].get(m)
            if rv is None or av is None or not math.isfinite(rv) or not math.isfinite(av):
                err = math.inf
            else:
                err = abs(float(av) - float(rv))
            if err > max_err:
                max_err = err
                max_metric = m
            if (not math.isfinite(err) or err > tol) and first_div is None:
                first_div = {
                    "signal": sig, "metric": m, "t_s": None, "unit": unit,
                    "ref": rv, "actual": av,
                    "abs_err": None if not math.isfinite(err) else err,
                    "threshold": tol,
                }
        summary.append({
            "signal": sig, "unit": unit, "max_metric": max_metric,
            "max_abs_err": None if not math.isfinite(max_err) else max_err,
            "threshold": tol, "passed": math.isfinite(max_err) and max_err <= tol,
        })
    return {
        "schema": "sim_ys.compare_runs.v1",
        "mode": "json_probes",
        "status": "pass" if first_div is None else "diverged",
        "ref": str(ref_path),
        "actual": str(act_path),
        "signals_checked": len(summary),
        "first_divergence": first_div,
        "summary": summary,
    }


_WFS_DIAG_CHANNELS = frozenset({
    "step_h_s", "newton_iters", "rejected_before", "lu_refreshed", "mode_mask",
})


def _compare_wfs_runs(ref_path: Path, act_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    from tools.analyze_wfs import _load_wfs

    rm, r_axes, r_sigs = _load_wfs(str(ref_path))
    am, a_axes, a_sigs = _load_wfs(str(act_path))
    r_meta = {s["id"]: s for s in rm["signals"]}
    a_meta = {s["id"]: s for s in am["signals"]}
    if args.signals:
        wanted = [s.strip() for s in args.signals.split(",") if s.strip()]
    else:
        common = set(r_meta) & set(a_meta)
        if not args.include_diag:
            common = {s for s in common if s not in _WFS_DIAG_CHANNELS and r_meta[s].get("group") != "solver_diag"}
        wanted = sorted(common)
    if not wanted:
        raise ValueError("No common signals found between WFS archives")

    first_div = None
    summary = []
    for sig in wanted:
        if sig not in r_meta or sig not in a_meta:
            first_div = first_div or {"signal": sig, "t_s": None, "unit": "", "ref": 1, "actual": 0, "abs_err": 1, "threshold": 0}
            continue
        rt = np.asarray(r_axes[r_meta[sig]["axis"]], dtype=float)
        at = np.asarray(a_axes[a_meta[sig]["axis"]], dtype=float)
        ry = np.asarray(r_sigs[sig], dtype=float)
        ay = np.asarray(a_sigs[sig], dtype=float)
        unit = str(r_meta[sig].get("unit", ""))
        tol = args.tol_i if unit == "A" else (args.tol_v if unit == "V" else args.tol_default)

        lo = max(float(rt[0]), float(at[0]))
        hi = min(float(rt[-1]), float(at[-1]))
        mask = (rt >= lo) & (rt <= hi)
        if not np.any(mask):
            raise ValueError(f"No overlapping time window for signal {sig!r}")
        t_cmp = rt[mask]
        y_ref = ry[mask]
        y_act = np.interp(t_cmp, at, ay)
        diff = np.abs(y_act - y_ref)
        bad = np.where((~np.isfinite(diff)) | (diff > tol))[0]
        max_idx = int(np.argmax(np.where(np.isfinite(diff), diff, np.inf)))
        max_err = float(diff[max_idx])
        if bad.size > 0 and first_div is None:
            bi = int(bad[0])
            ev = float(diff[bi])
            first_div = {
                "signal": sig,
                "t_s": float(t_cmp[bi]),
                "unit": unit,
                "ref": float(y_ref[bi]) if math.isfinite(y_ref[bi]) else None,
                "actual": float(y_act[bi]) if math.isfinite(y_act[bi]) else None,
                "abs_err": float(ev) if math.isfinite(ev) else None,
                "threshold": tol,
            }
        summary.append({
            "signal": sig,
            "unit": unit,
            "samples": int(t_cmp.size),
            "t_max_err_s": float(t_cmp[max_idx]),
            "max_abs_err": float(max_err) if math.isfinite(max_err) else None,
            "threshold": tol,
            "passed": bad.size == 0,
        })
    return {
        "schema": "sim_ys.compare_runs.v1",
        "mode": "wfs_overlap",
        "status": "pass" if first_div is None else "diverged",
        "ref": str(ref_path),
        "actual": str(act_path),
        "signals_checked": len(summary),
        "first_divergence": first_div,
        "summary": summary,
    }


def _cmd_compare_runs(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="sim-ys compare-runs", description="Compare two WFS archives or mna_run.v1 JSON files with FIRST_DIVERGENCE report")
    ap.add_argument("ref", type=Path)
    ap.add_argument("actual", type=Path)
    ap.add_argument("--tol-v", type=float, default=1e-3)
    ap.add_argument("--tol-i", type=float, default=1e-3)
    ap.add_argument("--tol-default", type=float, default=1e-3)
    ap.add_argument("--signals", default=None, help="Comma-separated signal/probe IDs")
    ap.add_argument("--include-diag", action="store_true", help="Include solver diagnostic WFS channels")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        if args.ref.suffix.lower() == ".json" and args.actual.suffix.lower() == ".json":
            report = _compare_json_runs(args.ref, args.actual, args)
        elif args.ref.suffix.lower() == ".wfs" and args.actual.suffix.lower() == ".wfs":
            report = _compare_wfs_runs(args.ref, args.actual, args)
        else:
            raise ValueError("Both inputs must be .wfs archives or both must be .json mna_run.v1 files")
    except Exception as exc:
        out = {"schema": "sim_ys.compare_runs.v1", "status": "error", "error": str(exc)}
        print(json.dumps(out, indent=2) if args.json else f"sim-ys compare-runs: {exc}", file=sys.stdout if args.json else sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"status={report['status']} mode={report['mode']} signals={report['signals_checked']}")
        if report["first_divergence"] is not None:
            fd = report["first_divergence"]
            print(
                f"FIRST_DIVERGENCE signal={fd['signal']} t_s={fd.get('t_s')} unit={fd['unit']} "
                f"ref={fd['ref']} actual={fd['actual']} abs_err={fd['abs_err']} threshold={fd['threshold']}"
            )
    return 0 if report["status"] == "pass" else 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print("Usage: cli_abiv2.py <pop|pac|compare-runs> [args...]")
        return 0
    sub, rest = args[0], args[1:]
    if sub == "pop":
        return _cmd_pop(rest)
    if sub == "pac":
        return _cmd_pac(rest)
    if sub == "compare-runs":
        return _cmd_compare_runs(rest)
    print(f"cli_abiv2: unknown subcommand {sub!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
