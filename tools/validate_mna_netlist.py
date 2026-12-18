#!/usr/bin/env python3
"""Validate a SIM_YS declarative MNA netlist (sim_ys.mna_netlist.v1).

The JSON Schema checks element shapes and field types; this module adds the
cross-field checks the solver loader relies on (unique names, gate bindings,
ADC/signal/probe references, control mode compatibility). With a built runner it
also executes the C topology check (0-ohm source loops, floating subgraphs,
inductor/current cutsets, ...).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SCHEMA = _ROOT / "user_config" / "mna_netlist.schema.json"

try:  # pragma: no cover - import style depends on how this file is launched
    from tools.validate_sim_spec import _contract_errors, _object_with_unique_keys
except ImportError:  # pragma: no cover
    from validate_sim_spec import _contract_errors, _object_with_unique_keys

ELEMENT_NODE_FIELDS = {
    "vdc": ("p", "n"), "vac": ("p", "n"), "vpulse": ("p", "n"), "idc": ("p", "n"),
    "resistor": ("p", "n"), "r": ("p", "n"), "resistor_step": ("p", "n"),
    "capacitor": ("p", "n"), "c": ("p", "n"), "inductor": ("p", "n"), "l": ("p", "n"),
    "sat_inductor": ("p", "n"), "cpl": ("p", "n"),
    "diode": ("a", "k"),
    "diode_bridge": ("ac_p", "ac_n", "dc_p", "dc_n"),
    "transformer": ("p_pos", "p_neg", "s_pos", "s_neg"),
    "coupled_inductor": ("p_pos", "p_neg", "s_pos", "s_neg"),
    "mosfet": ("d", "s"),
    "switch": ("d", "s"),
    "relay": ("p", "n"),
    "halfbridge": ("dc_p", "sw", "dc_n"),
    "vcvs": ("out_p", "out_n", "ctrl_p", "ctrl_n"),
}
TOP_KEYS = {
    "$schema", "schema", "name", "description", "notes", "simulation", "dsp_bindings",
    "control", "elements", "signals", "probes", "source_plecs", "summary",
    "export_report", "warnings", "unsupported_components",
}
EXTENSION_KEYS = {"source_plecs", "summary", "export_report", "warnings", "unsupported_components", "notes"}
NODE_LIMIT = 256
DENSE_LIMIT = 48


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _load_document(path: Path) -> tuple[object | None, list[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object_with_unique_keys), []
    except (OSError, ValueError, RecursionError) as exc:
        return None, [f"Cannot read JSON file {path}: {exc}"]


def _fmt(path: str, message: str) -> str:
    return f"{path}: {message}"


def validate_mna_netlist_dict(netlist: object, base_dir: Path | None = None) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for a decoded netlist object."""
    errors = _contract_errors(netlist, _SCHEMA)
    if errors:
        return errors, []
    if not isinstance(netlist, dict):
        return ["$: expected an object"], []
    warnings: list[str] = []

    for key in netlist:
        if key not in TOP_KEYS:
            warnings.append(f"$: unknown top-level key {key!r} (it is ignored by the runner)")

    elements = netlist["elements"]
    simulation = netlist.get("simulation")
    bindings = netlist.get("dsp_bindings", {}) or {}
    has_bindings = bool(bindings)
    modulators = bindings.get("modulators", []) or []
    adcs = bindings.get("adc", []) or []
    signals = netlist.get("signals", []) or []
    probes = netlist.get("probes", []) or []
    control = netlist.get("control")

    if "name" not in netlist:
        warnings.append("name: missing (optional, but useful for report titles)")

    # ---- simulation -----------------------------------------------------
    if simulation is None:
        warnings.append("simulation: missing; runner defaults are t_stop_s=0.004, sample_period_s=5e-7")
    else:
        for key in ("t_stop_s", "sample_period_s"):
            if key not in simulation:
                warnings.append(f"simulation.{key}: missing; runner default will be used")
        t_stop = simulation.get("t_stop_s")
        sample = simulation.get("sample_period_s")
        if _is_number(t_stop) and _is_number(sample) and sample > t_stop:
            warnings.append("simulation.sample_period_s: larger than t_stop_s")
        if _is_number(simulation.get("rtol")) and simulation["rtol"] > 1e-4:
            warnings.append("simulation.rtol: loose tolerance (>1e-4); verify convergence before trusting results")

    # ---- elements and nodes -------------------------------------------
    names: dict[str, int] = {}
    nodes: set[str] = set()
    mods_used: list[tuple[int, str, dict]] = []
    for index, element in enumerate(elements):
        name = element.get("name")
        label = f"elements[{index}]" + (f" ({name})" if name else "")
        if name:
            if name in names:
                errors.append(_fmt(label, f"duplicate element name {name!r}; first seen at elements[{names[name]}]"))
            else:
                names[name] = index
        else:
            warnings.append(_fmt(label, "missing name; probes/signals cannot reference this element by name"))
        for field in ELEMENT_NODE_FIELDS.get(element["type"], ()):
            node = element.get(field)
            if isinstance(node, str):
                if node != "0":
                    nodes.add(node)
            else:
                errors.append(_fmt(f"{label}.{field}", "node must be a non-empty string (use '0' for ground)"))
        if element["type"] == "vpulse":
            period, on_time = element.get("period_s"), element.get("on_time_s")
            if _is_number(period) and _is_number(on_time) and on_time > period:
                errors.append(_fmt(label, "on_time_s must not exceed period_s"))
        if element["type"] == "resistor_step" and simulation and _is_number(simulation.get("t_stop_s")):
            if element["t_step_s"] >= simulation["t_stop_s"]:
                warnings.append(_fmt(label, "t_step_s is outside the simulation window"))
        if element["type"] in ("mosfet", "halfbridge", "switch"):
            mods_used.append((index, element["type"], element))

    if len(nodes) > NODE_LIMIT:
        errors.append(f"elements: {len(nodes)} non-ground nodes exceed SIM_CKT_MAX_NODES={NODE_LIMIT}")
    elif len(nodes) > DENSE_LIMIT:
        warnings.append(f"elements: {len(nodes)} non-ground nodes; above {DENSE_LIMIT} the solver uses the sparse LU path")

    # ---- modulators ----------------------------------------------------
    mods: dict[int, dict] = {}
    for index, mod in enumerate(modulators):
        ch = mod["mod_ch"]
        label = f"dsp_bindings.modulators[{index}]"
        if ch in mods:
            errors.append(_fmt(f"{label}.mod_ch", f"duplicate mod_ch {ch}"))
        else:
            mods[ch] = mod
        if mod["kind"] == "pfm":
            lo, hi = mod.get("min_pwm_count"), mod.get("max_pwm_count")
            if _is_number(lo) and _is_number(hi) and lo > hi:
                errors.append(_fmt(label, "min_pwm_count must be <= max_pwm_count"))
        if mod.get("kind") == "ps":
            if "max_phase_counts" not in mod and "max_phase_shift" not in mod:
                warnings.append(_fmt(label, "ps modulator has no max_phase_counts/max_phase_shift; loader default is used"))
        if "phase_deg" in mod and mod["kind"] != "pwm":
            errors.append(_fmt(f"{label}.phase_deg", "phase_deg is only supported on pwm modulators"))
    if elements and any(e["type"] in ("mosfet", "halfbridge", "switch") for e in elements) and not mods:
        message = "dsp_bindings.modulators: missing; mosfet/halfbridge/switch elements require a gate modulator"
        if has_bindings:
            errors.append(message)
        else:
            warnings.append(message + " (legacy/open-loop netlist: gate drive stays off)")

    for index, etype, element in mods_used:
        label = f"elements[{index}]" + (f" ({element.get('name')})" if element.get("name") else "")
        ch = element["mod_ch"]
        mod = mods.get(ch)
        if mod is None:
            message = _fmt(f"{label}.mod_ch", f"no modulator configured for mod_ch {ch}")
            if has_bindings:
                errors.append(message)
            else:
                warnings.append(message)
            continue
        if etype in ("mosfet", "switch"):
            pin = element["pin"]
            if pin in ("B_H", "B_L") and mod["kind"] != "ps":
                errors.append(_fmt(f"{label}.pin", f"{pin} requires a phase-shift (ps) modulator on mod_ch {ch}"))
        elif mod["kind"] not in ("pwm", "pfm"):
            warnings.append(_fmt(label, f"halfbridge is bound to a {mod['kind']} modulator; verify gate drive intent"))

    # ---- signals and ADC ----------------------------------------------
    sig_ids: dict[int, dict] = {}
    for index, signal in enumerate(signals):
        label = f"signals[{index}]"
        sid = signal["sig_id"]
        if sid in sig_ids:
            errors.append(_fmt(f"{label}.sig_id", f"duplicate sig_id {sid}"))
        else:
            sig_ids[sid] = signal
        if signal["kind"] == "elem_i" and signal["elem"] not in names:
            errors.append(_fmt(f"{label}.elem", f"unknown element {signal['elem']!r}"))
        if signal["kind"] == "node_v" and signal.get("p") == signal.get("n"):
            errors.append(_fmt(label, "node_v signal has identical p and n nodes"))
        if signal["kind"] == "elem_i" and signal.get("clamp"):
            if signal.get("min", 0.0) > signal.get("max", 3.3):
                errors.append(_fmt(f"{label}.min", "min must be <= max"))
    socs: dict[int, dict] = {}
    for index, adc in enumerate(adcs):
        label = f"dsp_bindings.adc[{index}]"
        sid = adc["soc_id"]
        if sid in socs:
            errors.append(_fmt(f"{label}.soc_id", f"duplicate soc_id {sid}"))
        else:
            socs[sid] = adc
        if adc["sig_id"] not in sig_ids:
            errors.append(_fmt(f"{label}.sig_id", f"sig_id {adc['sig_id']} is not defined in signals"))
        mod = mods.get(adc["mod_ch"])
        if mod is None:
            errors.append(_fmt(f"{label}.mod_ch", f"no modulator configured for mod_ch {adc['mod_ch']}"))
        else:
            trigger = adc.get("trigger", "soca")
            soc_cfg = mod.get(trigger)
            if soc_cfg is None:
                if trigger == "soca":
                    errors.append(_fmt(f"{label}.trigger", f"modulator {adc['mod_ch']} has no soca trigger configured"))
                else:
                    errors.append(_fmt(f"{label}.trigger", f"modulator {adc['mod_ch']} has no socb trigger configured"))
            elif soc_cfg.get("src", "none") == "none":
                errors.append(_fmt(f"{label}.trigger", f"modulator {adc['mod_ch']}.{trigger}.src is 'none'; ADC trigger will never fire"))

    # ---- DACs, comparators, XBAR ---------------------------------------
    dacs: dict[int, dict] = {}
    for index, dac in enumerate(bindings.get("dac", ()) if isinstance(bindings, dict) else ()):
        label = f"dsp_bindings.dac[{index}]"
        did = dac["dac_id"]
        if did in dacs:
            errors.append(_fmt(f"{label}.dac_id", f"duplicate dac_id {did}"))
        else:
            dacs[did] = dac
        if dac.get("ramp_sync", "none") != "none":
            smod = dac.get("sync_mod_id", 0)
            if smod not in mods:
                errors.append(_fmt(f"{label}.sync_mod_id", f"no modulator configured for sync_mod_id {smod}"))

    comps: dict[int, dict] = {}
    for index, cmp_cfg in enumerate(bindings.get("comp", ()) if isinstance(bindings, dict) else ()):
        label = f"dsp_bindings.comp[{index}]"
        cid = cmp_cfg["comp_id"]
        if cid in comps:
            errors.append(_fmt(f"{label}.comp_id", f"duplicate comp_id {cid}"))
        else:
            comps[cid] = cmp_cfg
        if cmp_cfg["pos_sig_id"] not in sig_ids:
            errors.append(_fmt(f"{label}.pos_sig_id", f"sig_id {cmp_cfg['pos_sig_id']} is not defined in signals"))
        neg_src = cmp_cfg.get("neg_src", "fixed")
        if neg_src == "dac":
            nid = cmp_cfg.get("neg_id", 0)
            if nid not in dacs:
                errors.append(_fmt(f"{label}.neg_id", f"DAC {nid} is not configured in dsp_bindings.dac"))
        elif neg_src == "signal":
            nid = cmp_cfg.get("neg_id")
            if nid is None or nid not in sig_ids:
                errors.append(_fmt(f"{label}.neg_id", f"sig_id {nid} is not defined in signals"))
        leb_mod = cmp_cfg.get("bind_leb_mod_id", -1)
        if leb_mod >= 0 and leb_mod not in mods:
            errors.append(_fmt(f"{label}.bind_leb_mod_id", f"no modulator configured for bind_leb_mod_id {leb_mod}"))

    for index, rule in enumerate(bindings.get("xbar", ()) if isinstance(bindings, dict) else ()):
        label = f"dsp_bindings.xbar[{index}]"
        if rule["comp_id"] not in comps:
            errors.append(_fmt(f"{label}.comp_id", f"comparator {rule['comp_id']} is not configured in dsp_bindings.comp"))
        if rule["mod_ch"] not in mods:
            errors.append(_fmt(f"{label}.mod_ch", f"no modulator configured for mod_ch {rule['mod_ch']}"))

    # ---- probes --------------------------------------------------------
    probe_ids: set[str] = set()
    for index, probe in enumerate(probes):
        label = f"probes[{index}]" + (f" ({probe.get('id')})" if probe.get("id") else "")
        pid = probe["id"]
        if pid in probe_ids:
            errors.append(_fmt(f"{label}.id", f"duplicate probe id {pid!r}"))
        probe_ids.add(pid)
        kind = probe["kind"]
        if kind == "node_v":
            if probe.get("p") == probe.get("n"):
                errors.append(_fmt(label, "node_v probe has identical p and n nodes"))
        elif kind == "elem_i":
            if probe["elem"] not in names:
                errors.append(_fmt(f"{label}.elem", f"unknown element {probe['elem']!r}"))
        elif kind == "gate":
            mod = mods.get(probe["mod_ch"])
            if mod is None:
                message = _fmt(f"{label}.mod_ch", f"no modulator configured for mod_ch {probe['mod_ch']}")
                if has_bindings:
                    errors.append(message)
                else:
                    warnings.append(message)
            elif probe["pin"] in ("B_H", "B_L") and mod["kind"] != "ps":
                errors.append(_fmt(f"{label}.pin", f"{probe['pin']} requires a phase-shift (ps) modulator"))
        elif kind == "adc_phys":
            if probe["soc_id"] not in socs:
                errors.append(_fmt(f"{label}.soc_id", f"ADC SOC {probe['soc_id']} is not configured"))
        elif kind == "mod_duty":
            if probe["mod_ch"] not in mods:
                message = _fmt(f"{label}.mod_ch", f"no modulator configured for mod_ch {probe['mod_ch']}")
                if has_bindings:
                    errors.append(message)
                else:
                    warnings.append(message)
    if not probes:
        warnings.append("probes: none defined; the waveform will only contain solver diagnostics")

    # ---- control -------------------------------------------------------
    if control is not None:
        label = "control"
        mod = mods.get(control["mod_ch"])
        if mod is None:
            errors.append(_fmt(f"{label}.mod_ch", f"no modulator configured for mod_ch {control['mod_ch']}"))
        if control["soc_id"] not in socs:
            errors.append(_fmt(f"{label}.soc_id", f"ADC SOC {control['soc_id']} is not configured"))
        for idx, esoc in enumerate(control.get("extra_socs", ())):
            if esoc not in socs:
                errors.append(_fmt(f"{label}.extra_socs[{idx}]", f"ADC SOC {esoc} is not configured"))
        if "eoc_soc" in control and control["eoc_soc"] not in socs:
            errors.append(_fmt(f"{label}.eoc_soc", f"ADC SOC {control['eoc_soc']} is not configured"))
        for idx, mch in enumerate(control.get("mod_chs", ())):
            if mch not in mods:
                errors.append(_fmt(f"{label}.mod_chs[{idx}]", f"no modulator configured for mod_ch {mch}"))
        kind = control["kind"]
        if mod is not None:
            if kind == "voltage_pi" and mod["kind"] != "pwm":
                errors.append(_fmt(f"{label}.kind", f"voltage_pi requires a pwm modulator; mod_ch {control['mod_ch']} is {mod['kind']}"))
            elif kind == "voltage_pfm_pi":
                if mod["kind"] != "pfm":
                    errors.append(_fmt(f"{label}.kind", f"voltage_pfm_pi requires a pfm modulator; mod_ch {control['mod_ch']} is {mod['kind']}"))
                elif mod.get("pfm_dir", "period_inc") != "period_inc":
                    errors.append(_fmt(f"{label}.kind", "voltage_pfm_pi requires pfm_dir='period_inc'"))
            elif kind == "voltage_ps_pi" and mod["kind"] != "ps":
                errors.append(_fmt(f"{label}.kind", f"voltage_ps_pi requires a ps modulator; mod_ch {control['mod_ch']} is {mod['kind']}"))
            elif kind == "voltage_pcmc_pi":
                if mod["kind"] != "pwm":
                    errors.append(_fmt(f"{label}.kind", f"voltage_pcmc_pi requires a pwm modulator; mod_ch {control['mod_ch']} is {mod['kind']}"))
                did = control.get("dac_id", 0)
                if did not in dacs:
                    errors.append(_fmt(f"{label}.dac_id", f"DAC {did} is not configured in dsp_bindings.dac"))
            elif kind == "threephase_spwm_pi":
                if mod["kind"] != "pwm":
                    errors.append(_fmt(f"{label}.kind", f"threephase_spwm_pi requires pwm modulators; mod_ch {control['mod_ch']} is {mod['kind']}"))
                pwm_mods = [m for m in mods.values() if m["kind"] == "pwm"]
                if len(pwm_mods) < 3:
                    errors.append(_fmt(f"{label}.kind", "threephase_spwm_pi requires at least 3 pwm modulators"))
            if kind == "sil_plugin" and "plugin_path" not in control:
                warnings.append(_fmt(f"{label}.plugin_path", "missing; supply --ctrl-plugin <lib> or add plugin_path"))
        if kind != "sil_plugin":
            for key in ("start_ref_v", "softstart_s", "exec_delay_s"):
                if key not in control:
                    warnings.append(_fmt(f"{label}.{key}", "missing; loader default 0.0 is used"))
        if "softstart_s" in control and simulation and _is_number(simulation.get("t_stop_s")):
            if control["softstart_s"] > simulation["t_stop_s"]:
                warnings.append(_fmt(f"{label}.softstart_s", "softstart is longer than t_stop_s"))
        plugin_path = control.get("plugin_path")
        if plugin_path:
            candidate = Path(plugin_path)
            if not candidate.is_absolute():
                warnings.append(_fmt(f"{label}.plugin_path", "relative path; runner resolves it from its process cwd; prefer an absolute path"))
                if base_dir is not None:
                    candidate = base_dir / candidate
            if not candidate.is_file():
                warnings.append(_fmt(f"{label}.plugin_path", f"file not found yet: {candidate}"))

    # ---- physical magnitude sanity checks -----------------------------
    if mods_used:
        for index, element in enumerate(elements):
            name = element.get("name")
            label = f"elements[{index}]" + (f" ({name})" if name else "")
            etype = element["type"]
            if etype == "capacitor" and _is_number(element.get("c")) and element["c"] >= 1.0:
                c_val = element["c"]
                warnings.append(_fmt(
                    f"{label}.c",
                    f"{c_val:g} F is unusually large for a switching power stage "
                    f"(unit is Farads; did you mean {c_val:g}e-6 F = {c_val:g} uF?)",
                ))
            elif etype in ("inductor", "sat_inductor"):
                field = "l" if etype == "inductor" else "l0"
                l_val = element.get(field)
                if _is_number(l_val) and l_val >= 1.0:
                    warnings.append(_fmt(
                        f"{label}.{field}",
                        f"{l_val:g} H is unusually large for a switching power stage "
                        f"(unit is Henries; did you mean {l_val:g}e-6 H = {l_val:g} uH?)",
                    ))
            elif etype in ("mosfet", "halfbridge") and _is_number(element.get("coss_f")) and element["coss_f"] >= 1e-6:
                coss_val = element["coss_f"]
                warnings.append(_fmt(
                    f"{label}.coss_f",
                    f"{coss_val:g} F is unusually large for MOSFET Coss "
                    f"(unit is Farads; typical is pF..nF, e.g. 500e-12 F)",
                ))

    if control is not None and _is_number(control.get("ref_v")):
        ref_v = control["ref_v"]
        for idx, adc in enumerate(adcs):
            if adc.get("soc_id") == control.get("soc_id") and adc.get("input_is_phys") is True:
                span = adc.get("phys_span")
                if _is_number(span) and span <= ref_v:
                    warnings.append(_fmt(
                        f"dsp_bindings.adc[{idx}].phys_span",
                        f"{span:g} V <= control.ref_v ({ref_v:g} V); ADC will saturate before reaching target voltage",
                    ))

    return errors, warnings


def validate_mna_netlist_file(path: Path) -> tuple[list[str], list[str]]:
    document, load_errors = _load_document(path)
    if load_errors:
        return load_errors, []
    return validate_mna_netlist_dict(document, base_dir=path.resolve().parent)


def _find_runner(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_file() else None
    exe = "mna_netlist_runner.exe" if os.name == "nt" else "mna_netlist_runner"
    for candidate in (
        _ROOT / "build_cmake" / "bin" / exe,
        _ROOT / "build" / "bin" / exe,
        _ROOT / "build" / exe,
        _ROOT / "bin" / exe,
    ):
        if candidate.is_file():
            return candidate
    return None


def check_topology(path: Path, runner: Path) -> tuple[list[str], list[str]]:
    """Run the C topology checker through mna_netlist_runner --validate-only."""
    try:
        proc = subprocess.run(
            [str(runner), "--validate-only", "--netlist", str(path)],
            cwd=_ROOT, capture_output=True, text=True, timeout=60,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"topology check could not run: {exc}"], []
    output = (proc.stdout + proc.stderr).strip()
    if proc.returncode == 0:
        return [], []
    detail = output.splitlines()[-1] if output else f"exit code {proc.returncode}"
    return [f"topology check failed: {detail}"], []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("netlist", type=Path)
    parser.add_argument("--no-topology", action="store_true",
                        help="Skip the C topology check even when mna_netlist_runner is built.")
    parser.add_argument("--runner", type=Path, help="Explicit mna_netlist_runner path for the topology check.")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable report.")
    args = parser.parse_args(argv)

    errors, warnings = validate_mna_netlist_file(args.netlist)
    topology_checked = False
    if not errors and not args.no_topology:
        runner = _find_runner(args.runner)
        if runner is None:
            warnings.append("topology: mna_netlist_runner not built; skipped C topology check")
        else:
            topo_errors, topo_warnings = check_topology(args.netlist, runner)
            errors.extend(topo_errors)
            warnings.extend(topo_warnings)
            topology_checked = True

    if args.json:
        print(json.dumps({
            "netlist": str(args.netlist),
            "ok": not errors,
            "topology_checked": topology_checked,
            "errors": errors,
            "warnings": warnings,
        }, ensure_ascii=False, indent=2))
    else:
        for warning in warnings:
            print(f"[WARNING] {warning}", file=sys.stderr)
        for error in errors:
            print(f"[ERROR] {error}", file=sys.stderr)
        if not errors:
            suffix = " with topology check" if topology_checked else ""
            print(f"Validation passed for {args.netlist} ({len(warnings)} warning(s)){suffix}.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
