#!/usr/bin/env python3
"""Open or live-reload a waveform file in SIM_YS Waveform Scope."""

import argparse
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wfs", nargs="?", type=Path, help="Waveform file (.wfs/.csv/.npz) to display or reload.")
    parser.add_argument("--companion", action="store_true", help="Launch embedded AI-First Companion live review mode.")
    parser.add_argument("--cpu", action="store_true", help="Disable OpenGL when running in --companion mode.")
    parser.add_argument("--diagnosis", type=Path, help="Optional diagnosis.json to load suggested_zoom_windows in Scope.")
    parser.add_argument("--zoom", help="Optional zoom window 't_start_s,t_stop_s' in seconds.")
    args = parser.parse_args(argv)
    if args.companion:
        from waveform_scope.companion import launch_companion

        return launch_companion(project_dir=args.wfs, repo_root=ROOT, cpu=args.cpu)
    if args.wfs is None:
        parser.error("Provide a waveform file (.wfs/.csv/.npz) or pass --companion.")
    try:
        zoom_range = _parse_zoom(args.zoom)
    except ValueError as exc:
        parser.error(str(exc))
    status = open_or_reload_scope(args.wfs, repo_root=ROOT, diagnosis=args.diagnosis, zoom=zoom_range)
    print(f"Scope {status}: {args.wfs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
