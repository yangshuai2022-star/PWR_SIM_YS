#!/usr/bin/env python3
"""Open or live-reload a waveform file in SIM_YS Waveform Scope."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scope"):
    _t = str(_p)
    if _t not in sys.path:
        sys.path.insert(0, _t)

from waveform_scope.scope_ipc import open_or_reload_scope


def _parse_zoom(raw: str | None) -> tuple[float, float] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 2:
        raise ValueError("--zoom requires 't_start_s,t_stop_s'")
    lo, hi = float(parts[0]), float(parts[1])
    if lo >= hi:
        raise ValueError("--zoom requires t_start_s < t_stop_s")
    return (lo, hi)


def _check_config(path: Path, config: Path | None) -> int:
    from waveform_scope.scope_config import discover_sidecar_config, load_scope_config, prepare_scope_config
    from waveform_scope.scope_data import Store, file_case

    try:
        config = config or discover_sidecar_config(path)
        if config is None:
            raise ValueError("No sidecar found. Supply --config FILE.")
        cfg = load_scope_config(config)
        case = file_case(path)
        capture = Store({case.id: case}).get(case.id)
        report, derived = prepare_scope_config(cfg, capture.signals)
        report["channels"] = list(derived)
        if report["ok"]:
            report["results"] = {
                key: {"start_s": float(sig.time[0]), "stop_s": float(sig.time[-1]),
                      "min": float(sig.value.min()), "max": float(sig.value.max()),
                      "last": float(sig.value[-1]), "unit": sig.source.units.get(sig.column, "")}
                for key, sig in derived.items()
            }
    except (OSError, ValueError, KeyError) as exc:
        report = {"ok": False, "pending": False, "errors": [{"kind": "input", "message": str(exc)}]}
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wfs", nargs="?", type=Path, help="Waveform file (.wfs/.csv/.npz) to display or reload.")
    parser.add_argument("--companion", action="store_true", help="Launch embedded AI-First Companion live review mode.")
    parser.add_argument("--cpu", action="store_true", help="Disable OpenGL when running in --companion mode.")
    parser.add_argument("--diagnosis", type=Path, help="Optional diagnosis.json to load suggested_zoom_windows in Scope.")
    parser.add_argument("--zoom", help="Optional zoom window 't_start_s,t_stop_s' in seconds.")
    parser.add_argument("--config", type=Path, help="Optional scope_config.json to customize pages, display, and zoom.")
    parser.add_argument("--ephemeral", action="store_true", help="Delete waveform file/session cache when Scope closes.")
    parser.add_argument("--check-config", action="store_true",
                        help="Validate math and layout against the recording, print JSON and exit without opening or deleting it.")
    args = parser.parse_args(argv)
    if args.check_config:
        if args.wfs is None or args.companion:
            parser.error("--check-config requires a waveform file without --companion")
        return _check_config(args.wfs, args.config)
    if args.companion:
        from waveform_scope.companion import launch_companion

        return launch_companion(project_dir=args.wfs, repo_root=ROOT, cpu=args.cpu)
    if args.wfs is None:
        parser.error("Provide a waveform file (.wfs/.csv/.npz) or pass --companion.")
    try:
        zoom_range = _parse_zoom(args.zoom)
    except ValueError as exc:
        parser.error(str(exc))
    status = open_or_reload_scope(
        args.wfs,
        repo_root=ROOT,
        diagnosis=args.diagnosis,
        zoom=zoom_range,
        ephemeral=args.ephemeral,
        config=args.config,
    )
    print(f"Scope {status}: {args.wfs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
