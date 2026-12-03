#!/usr/bin/env python3
"""Open archived PFC waveforms in the standalone scope."""

import argparse
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (_REPO_ROOT, _REPO_ROOT / "scope"):
    _text = str(_path)
    if _text not in sys.path:
        sys.path.insert(0, _text)

from scope.adapters.bridge_detail_refine import refine_current, supports
from scope.adapters.power_scope_data import ROOT, discover
from waveform_scope.scope_data import file_case
from waveform_scope.scope_desktop import run_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--case", type=Path, action="append", default=[])
    parser.add_argument("files", nargs="*", metavar="FILE", help="Waveform files to open")
    parser.add_argument("--cpu", action="store_true", help="Use Qt's CPU drawing path.")
    parser.add_argument("--new-window", action="store_true", help="Always open a new Scope window instead of reloading the active one.")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        requested = {case.id: case for case in map(file_case, args.files)}
        cases = {**requested, **discover(root, args.case)}
    except (OSError, ValueError) as error:
        parser.error(str(error))
    default_dir = root / "build" if (root / "build").is_dir() else root
    return run_app(
        cases, args.cpu, "SIM_YS 波形示波器", refine_current, supports, settings_app="SimYsWaveformScope",
        directory=default_dir, restore_previous=not (args.case or args.files),
        new_window=args.new_window,
    )


if __name__ == "__main__":
    raise SystemExit(main())
