#!/usr/bin/env python3
"""Scaffold a runnable topology starter from ``user_config/templates/``.

Standard library only. The copied ``sim_spec.json`` is rewritten so
``runner.config_path`` points at the copied ``netlist.json``; the README's
template path references are rewritten to the new location as well. The
printout lists the validation and run commands to use next.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import topology_params as tp

GALLERY = ROOT / "user_config" / "templates"
SCHEMA_DIR = ROOT / "user_config"
FILES = ("netlist.json", "sim_spec.json", "README.md")
RUNNER_HINT = (
    "If 'sim-ys' is not on PATH, use .venv/Scripts/sim-ys.exe (Windows) "
    "or .venv/bin/sim-ys (macOS/Linux)."
)


def _templates() -> dict[str, Path]:
    """Return {kind: directory} for every complete gallery starter."""
    if not GALLERY.is_dir():
        return {}
    found: dict[str, Path] = {}
    for child in sorted(GALLERY.iterdir(), key=lambda path: path.name.lower()):
        if child.is_dir() and all((child / name).is_file() for name in FILES):
            found[child.name] = child
    return found


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _rel(from_dir: Path, to_path: Path) -> str:
    try:
        return Path(os.path.relpath(to_path, from_dir)).as_posix()
    except ValueError:
        return to_path.as_posix()


def _display_dir(target: Path) -> str:
    try:
        return target.relative_to(ROOT).as_posix()
    except ValueError:
        return target.as_posix()


def _template_summary(kind: str, directory: Path) -> str:
    try:
        netlist = _read_json(directory / "netlist.json")
    except (OSError, ValueError):
        netlist = {}
    try:
        spec = _read_json(directory / "sim_spec.json")
    except (OSError, ValueError):
        spec = {}
    name = kind
    if isinstance(netlist, dict):
        name = str(netlist.get("name") or name)
    elif isinstance(spec, dict):
        name = str(spec.get("project_name") or name)
    if not isinstance(spec, dict):
        return name
    scenarios = spec.get("scenarios")
    scenario = scenarios[0] if isinstance(scenarios, list) and scenarios and isinstance(scenarios[0], dict) else {}
    bits = []
    if scenario.get("mode"):
        bits.append(str(scenario["mode"]))
    t_stop = scenario.get("t_stop_s")
    if t_stop is None and isinstance(netlist, dict) and isinstance(netlist.get("simulation"), dict):
        t_stop = netlist["simulation"].get("t_stop_s")
    if isinstance(t_stop, (int, float)) and not isinstance(t_stop, bool):
        bits.append(f"t_stop={t_stop * 1e3:g} ms")
    return f"{name} [{', '.join(bits)}]" if bits else name


def _list_templates() -> int:
    templates = _templates()
    if not templates:
        print(f"error: no complete topology templates found under {GALLERY}", file=sys.stderr)
        return 1
    print(f"Available topology templates (from {_display_dir(GALLERY)}/):")
    width = max(len(kind) for kind in templates)
    for kind, directory in templates.items():
        print(f"  {kind:<{width}}  {_template_summary(kind, directory)}")
    print()
    print("Usage:")
    print("  sim-ys init-topology --describe <kind|all>")
    print("  sim-ys init-topology <kind> <target_dir> [--set key=value ...] [--interactive] [--force] [--validate]")
    print("  python tools/init_topology.py --list")
    print("  python tools/init_topology.py <kind> <target_dir> [--set key=value ...] [--force] [--validate]")
    return 0


def _next_steps(kind: str, target: Path, display: str, scope: str) -> str:
    netlist = f"{display}/netlist.json"
    spec = f"{display}/sim_spec.json"
    try:
        spec_doc = _read_json(target / "sim_spec.json")
    except (OSError, ValueError):
        spec_doc = {}
    t_stop = None
    steady = None
    if isinstance(spec_doc, dict):
        scenarios = spec_doc.get("scenarios")
        if isinstance(scenarios, list) and scenarios and isinstance(scenarios[0], dict):
            t_stop = scenarios[0].get("t_stop_s")
            steady = scenarios[0].get("steady_window_s")
    run_netlist = f"sim-ys run {netlist}"
    if isinstance(t_stop, (int, float)) and not isinstance(t_stop, bool):
        run_netlist += f" --t-stop {t_stop:g}"
    if isinstance(steady, list) and len(steady) == 2:
        run_netlist += f" --steady-start {steady[0]:g} --steady-stop {steady[1]:g}"
    run_netlist += f" --wfs-out out/{kind}.wfs"
    lines = [
        f"Scaffolded topology '{kind}' into {display}:",
        f"  {netlist}",
        f"  {spec}",
        f"  {display}/README.md",
        "",
        f"Next steps (run from the repository root: {scope}):",
        "  # 1. Validate the netlist (schema + cross-field checks + C topology check)",
        f"  sim-ys validate {netlist}",
        f"  #    without a built runner: python tools/validate_mna_netlist.py {netlist} --no-topology",
        "",
        "  # 2. Validate the simulation spec",
        f"  sim-ys validate {spec}",
        "",
        "  # 3. Run the short netlist directly (writes a .wfs waveform archive)",
        f"  {run_netlist}",
        "",
        "  # 4. Run the scenario spec (evaluates assertions and writes diagnosis.v1)",
        f"  sim-ys run {spec} --out-dir runs/{kind}_demo",
        "",
        f"  # 5. Edit the copies and re-run; see {display}/README.md for expected values.",
        f"  #    {RUNNER_HINT}",
        "",
        "  The scaffold rewrote runner.config_path and the README commands to point at this",
        "  directory. If you copy a template by hand instead, update runner.config_path yourself.",
    ]
    return "\n".join(lines)


def _run_validators(target: Path, *, quiet: bool = False) -> list[str]:
    problems: list[str] = []
    spec_tool = ROOT / "tools" / "validate_sim_spec.py"
    netlist_tool = ROOT / "tools" / "validate_mna_netlist.py"
    checks = (
        ("sim_spec", spec_tool, [str(target / "sim_spec.json")]),
        # --no-topology keeps the scaffold check pure Python and independent of
        # whether mna_netlist_runner has been rebuilt yet. `sim-ys validate`
        # runs the full schema + C topology check.
        ("netlist structure", netlist_tool, [str(target / "netlist.json"), "--no-topology"]),
    )
    for label, tool, args in checks:
        if not tool.is_file():
            if not quiet:
                print(f"note: {tool.name} not found; skipped {label} validation", file=sys.stderr)
            continue
        proc = subprocess.run(
            [sys.executable, str(tool), *args],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        stream = proc.stdout if proc.returncode == 0 else proc.stderr
        if not quiet and stream.strip():
            print(stream.rstrip())
        if proc.returncode != 0:
            output = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
            problems.append(f"{label} validation failed: {output}")
    if not problems and not quiet:
        print("Structural validation passed. Run 'sim-ys validate' for the C topology check.")
    return problems


def _render_svg_file(netlist: dict[str, object], svg_path: Path) -> str | None:
    try:
        from tools import render_mna_svg
    except ImportError:
        return None
    root = render_mna_svg.render(netlist)
    ET.indent(root)
    ET.ElementTree(root).write(svg_path, encoding="utf-8", xml_declaration=True)
    return str(svg_path)


def _group_satisfied(group: str, collected: dict[str, object]) -> bool:
    if not group:
        return False
    if group == "turns":
        return "turns_ratio" in collected or ("np_turns" in collected and "ns_turns" in collected)
    if group == "load":
        return any(k in collected for k in ("iout_a", "pout_w", "r_load_ohm"))
    return False


def _prompt_interactive(kind: str, existing: dict[str, object]) -> dict[str, object]:
    schema = tp.describe_topology(kind)
    collected = dict(existing)
    print(f"\n[交互式拓扑参数向导: {kind}] 直接回车保留默认值，支持单位如 200kHz / 10uH / 100ns / 169nF")
    for tier in ("core", "topology"):
        for item in schema["parameters"][tier]:
            key = item["key"]
            group = str(item.get("group") or "")
            if key in collected or _group_satisfied(group, collected):
                continue
            if group == "turns" and key == "turns_ratio" and ("np_turns" in collected or "ns_turns" in collected):
                continue
            hint = f"{item['default_hint']}"
            if item.get("choices"):
                hint = f"{hint}; 可选: {', '.join(item['choices'])}"
            while True:
                try:
                    raw = input(f"  - {item['label_zh']} ({key}) [{hint}]: ").strip()
                except EOFError:
                    return collected
                if not raw:
                    break
                try:
                    parsed = tp.parse_param_overrides(kind, [f"{key}={raw}"])
                    collected.update(parsed)
                    break
                except ValueError as exc:
                    print(f"    输入无效: {exc}")
    return collected


def _cmd_describe(kind: str, as_json: bool) -> int:
    try:
        payload = tp.describe_topology(kind)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if kind == "all":
        for name, info in payload["topologies"].items():
            print(f"=== {name} ===")
            for tier in ("core", "topology", "optional"):
                keys = ", ".join(p["key"] for p in info["parameters"][tier])
                print(f"  {tier:<9}: {keys}")
        return 0
    print(f"Guided parameter schema for topology '{kind}':")
    for tier in ("core", "topology", "optional"):
        items = payload["parameters"][tier]
        if not items:
            continue
        print(f"\n[{tier}]")
        for p in items:
            extra = f" choices={','.join(p['choices'])}" if p.get("choices") else ""
            print(f"  {p['key']:<16} ({p['unit']}) [{p['default_hint']}{extra}] - {p['prompt_question']}")
    return 0


def _scaffold(
    kind: str,
    target_arg: str,
    force: bool,
    validate: bool,
    *,
    set_items: list[str] | None = None,
    params_file: Path | None = None,
    interactive: bool = False,
    no_svg: bool = False,
    as_json: bool = False,
) -> int:
    templates = _templates()
    if not templates:
        print(f"error: no topology templates found under {GALLERY}", file=sys.stderr)
        return 1
    if kind not in templates:
        print(
            f"error: unknown topology {kind!r}. Available: {', '.join(templates)}",
            file=sys.stderr,
        )
        return 2
    source = templates[kind]
    target = Path(target_arg).expanduser().resolve()
    if (target == ROOT or target == GALLERY or source.resolve() in target.parents
            or GALLERY in target.parents):
        print(
            f"error: choose a target directory outside {_display_dir(GALLERY)}/ "
            "and the repository root",
            file=sys.stderr,
        )
        return 2
    if target.exists() and not target.is_dir():
        print(f"error: target {target} exists and is not a directory", file=sys.stderr)
        return 1
    existing = [name for name in FILES if (target / name).exists()]
    if existing and not force:
        print(
            f"error: {target} already contains {', '.join(existing)}; pass --force to overwrite",
            file=sys.stderr,
        )
        return 1
    try:
        netlist = _read_json(source / "netlist.json")
        spec = _read_json(source / "sim_spec.json")
        readme = (source / "README.md").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"error: cannot read template {source}: {exc}", file=sys.stderr)
        return 1
    if not isinstance(netlist, dict) or netlist.get("schema") != "sim_ys.mna_netlist.v1":
        print(f"error: {source / 'netlist.json'} is not a sim_ys.mna_netlist.v1 netlist", file=sys.stderr)
        return 1
    if not isinstance(spec, dict) or spec.get("schema") != "sim_ys.sim_spec.v1":
        print(f"error: {source / 'sim_spec.json'} is not a sim_ys.sim_spec.v1 spec", file=sys.stderr)
        return 1
    runner = spec.get("runner")
    if not isinstance(runner, dict):
        print(f"error: {source / 'sim_spec.json'} has no runner object", file=sys.stderr)
        return 1

    try:
        raw_params = tp.parse_param_overrides(kind, set_items, params_file)
        if interactive:
            raw_params = _prompt_interactive(kind, raw_params)
        card = tp.compile_topology_params(kind, netlist, spec, raw_params)
    except ValueError as exc:
        if as_json:
            print(json.dumps({"status": "ERROR", "topology": kind, "message": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2

    target.mkdir(parents=True, exist_ok=True)
    display = _display_dir(target)
    try:
        config_path = (target.relative_to(ROOT) / "netlist.json").as_posix()
    except ValueError:
        config_path = (target / "netlist.json").as_posix()
    runner["config_path"] = config_path
    # Keep editor schema hints pointing at the user_config schemas after the move.
    netlist["$schema"] = _rel(target, SCHEMA_DIR / "mna_netlist.schema.json")
    spec["$schema"] = _rel(target, SCHEMA_DIR / "sim_spec.schema.json")
    source_display = f"user_config/templates/{kind}"
    if display != source_display:
        readme = readme.replace(source_display, display)

    svg_written: str | None = None
    svg_rel = None if no_svg else "topology.svg"
    try:
        (target / "netlist.json").write_text(
            json.dumps(netlist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (target / "sim_spec.json").write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (target / "README.md").write_text(readme, encoding="utf-8")
        (target / "param_confirmation.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not no_svg:
            svg_written = _render_svg_file(netlist, target / "topology.svg")
        (target / "param_confirmation.md").write_text(
            tp.render_confirmation_markdown(card, "topology.svg" if svg_written else None),
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"error: could not write scaffold files to {target}: {exc}", file=sys.stderr)
        return 1

    problems: list[str] = []
    if validate:
        if not as_json:
            print(_next_steps(kind, target, display, _display_dir(ROOT)))
            print()
        problems = _run_validators(target, quiet=as_json)
    elif not as_json:
        print(_next_steps(kind, target, display, _display_dir(ROOT)))

    if as_json:
        out = {
            "status": "PASS" if not problems else "FAIL",
            "topology": kind,
            "target_dir": str(target),
            "artifacts": {
                "netlist": str(target / "netlist.json"),
                "sim_spec": str(target / "sim_spec.json"),
                "readme": str(target / "README.md"),
                "svg": svg_written,
                "confirmation_json": str(target / "param_confirmation.json"),
                "confirmation_md": str(target / "param_confirmation.md"),
            },
            "confirmation": card,
            "missing_recommended": card["missing_recommended"],
            "validation": {
                "ran": validate,
                "ok": not problems,
                "problems": problems,
            },
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1 if problems else 0

    if card["modified"]:
        print()
        print(f"Confirmation card: {display}/param_confirmation.md")
        if svg_written:
            print(f"Topology SVG     : {display}/{svg_rel}")
        for entry in card["entries"]:
            print(f"  [{entry['source']:<15}] {entry['param']:<16} = {entry['display']} ({entry['target']})")
        if card["missing_recommended"]:
            missing_keys = ", ".join(m["key"] for m in card["missing_recommended"])
            print(f"  [GUIDANCE] Missing recommended params (using template defaults): {missing_keys}")
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="init_topology.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("kind", nargs="?", help="template kind (use --list to see them)")
    parser.add_argument("target_dir", nargs="?", help="directory to create or update")
    parser.add_argument("--list", action="store_true", help="list available topology templates and exit")
    parser.add_argument("--describe", metavar="KIND", help="show guided parameter schema for KIND (or 'all') and exit")
    parser.add_argument("--set", dest="set_items", action="append", default=[], metavar="KEY=VALUE",
                        help="set physical parameter (repeatable, e.g. --set vin_v=24 --set fsw_hz=200kHz)")
    parser.add_argument("--params", type=Path, help="JSON file with physical parameter overrides")
    parser.add_argument("-i", "--interactive", action="store_true", help="interactive guided parameter prompt")
    parser.add_argument("--no-svg", action="store_true", help="skip rendering topology.svg")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON output")
    parser.add_argument(
        "--force", action="store_true",
        help="overwrite existing netlist.json / sim_spec.json / README.md in target_dir",
    )
    parser.add_argument(
        "--validate", action="store_true",
        help="after copying, run tools/validate_sim_spec.py and tools/validate_mna_netlist.py --no-topology",
    )
    args = parser.parse_args(argv)
    if args.list:
        return _list_templates()
    if args.describe is not None:
        return _cmd_describe(args.describe, args.json)
    if args.kind is None and args.target_dir is None:
        parser.print_help(sys.stderr)
        return 2
    if args.kind is None or args.target_dir is None:
        print("error: both <kind> and <target_dir> are required (or use --list / --describe)", file=sys.stderr)
        return 2
    return _scaffold(
        args.kind,
        args.target_dir,
        args.force,
        args.validate,
        set_items=args.set_items,
        params_file=args.params,
        interactive=args.interactive,
        no_svg=args.no_svg,
        as_json=args.json,
    )


if __name__ == "__main__":
    raise SystemExit(main())
