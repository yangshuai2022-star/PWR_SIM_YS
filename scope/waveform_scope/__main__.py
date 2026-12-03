import argparse

from .scope_data import file_case
from .scope_desktop import run_app


def main():
    parser = argparse.ArgumentParser(description="Open recorded waveforms in a desktop scope.")
    parser.add_argument("files", nargs="*", metavar="FILE", help="WFS, CSV, CSV.GZ or NPZ waveform file")
    parser.add_argument("--cpu", action="store_true", help="Use Qt's CPU drawing path.")
    parser.add_argument("--new-window", action="store_true", help="Always open a new Scope window.")
    args = parser.parse_args()
    try:
        cases = {case.id: case for case in map(file_case, args.files)}
    except ValueError as error:
        parser.error(str(error))
    return run_app(cases, args.cpu, restore_previous=not args.files, new_window=args.new_window)


if __name__ == "__main__":
    raise SystemExit(main())
