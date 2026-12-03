#!/usr/bin/env python3
"""Run the five-pulse Boost PFC simulation and write a direct C99 .wfs archive."""

import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run_five_pulse(output_wfs: Path, tolerance: str = "0.25") -> Path:
    engine = ROOT / "build" / "boost_trbdf2_replay"
    if not engine.is_file():
        subprocess.run(["make", "build/boost_trbdf2_replay"], cwd=ROOT, check=True)

    output_wfs.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [str(engine), "--wfs-out", str(output_wfs), "pulsed", "-", "-", tolerance],
        check=True,
    )
    return output_wfs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "build" / "boost-five-pulse.wfs",
        help="Output .wfs archive path",
    )
    parser.add_argument("--tolerance", default="0.25", help="TR-BDF2 tolerance scale [0.001, 100]")
    parser.add_argument("--no-scope", action="store_true", help="Do not auto-open or reload Waveform Scope.")
    args = parser.parse_args()
    result = run_five_pulse(args.output.expanduser().resolve(), tolerance=args.tolerance)
    print(f"Generated WFS archive (direct C99): {result}")
    if not args.no_scope:
        for p in (ROOT, ROOT / "scope"):
            t = str(p)
            if t not in sys.path:
                sys.path.insert(0, t)
        from waveform_scope.scope_ipc import open_or_reload_scope

        scope_status = open_or_reload_scope(result, repo_root=ROOT)
        print(f"Scope {scope_status}: {result}")


if __name__ == "__main__":
    main()
