#!/usr/bin/env python3
"""Launch SIM_YS AI-First Visual Companion (live waveform, Bode & causal sign-off)."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scope"):
    _t = str(_p)
    if _t not in sys.path:
        sys.path.insert(0, _t)

from waveform_scope.companion import launch_companion


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_dir", nargs="?", type=Path, help="Project directory to watch.")
    parser.add_argument("--cpu", action="store_true", help="Disable OpenGL in the embedded waveform Scope.")
    args = parser.parse_args()
    return launch_companion(project_dir=args.project_dir, repo_root=ROOT, cpu=args.cpu)


if __name__ == "__main__":
    raise SystemExit(main())
