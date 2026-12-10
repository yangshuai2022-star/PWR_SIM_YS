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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wfs", nargs="?", type=Path, help="Waveform file (.wfs/.csv/.npz) to display or reload.")
    parser.add_argument("--companion", action="store_true", help="Launch embedded AI-First Companion live review mode.")
    parser.add_argument("--cpu", action="store_true", help="Disable OpenGL when running in --companion mode.")
    args = parser.parse_args(argv)
    if args.companion:
        from waveform_scope.companion import launch_companion

        return launch_companion(project_dir=args.wfs, repo_root=ROOT, cpu=args.cpu)
    if args.wfs is None:
        parser.error("Provide a waveform file (.wfs/.csv/.npz) or pass --companion.")
    status = open_or_reload_scope(args.wfs, repo_root=ROOT)
    print(f"Scope {status}: {args.wfs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
