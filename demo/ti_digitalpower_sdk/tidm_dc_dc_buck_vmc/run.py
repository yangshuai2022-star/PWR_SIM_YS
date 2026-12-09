from pathlib import Path
import sys

DEMO = Path(__file__).resolve().parent
sys.path.insert(0, str(DEMO.parent / "shared"))

from buck_runner import run

if __name__ == "__main__":
    raise SystemExit(run(DEMO, pcmc=False))
