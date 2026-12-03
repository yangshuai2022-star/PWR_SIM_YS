#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "=== PWR_SIM_YS Environment Setup (macOS / Linux) ==="

find_python310() {
    local candidates=(
        "python3.12"
        "python3.11"
        "python3.10"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.10"
        "/opt/homebrew/bin/python3"
        "python3"
    )
    for py in "${candidates[@]}"; do
        if command -v "$py" >/dev/null 2>&1; then
            if "$py" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
                command -v "$py"
                return 0
            fi
        fi
    done
    return 1
}

if ! PY_BIN="$(find_python310)"; then
    echo "ERROR: Python >= 3.10 is required (macOS built-in /usr/bin/python3 is 3.9 and unsupported)." >&2
    echo "Install Python 3.12 via Homebrew or python.org, then re-run ./setup_env.sh:" >&2
    echo "  brew install python@3.12" >&2
    exit 1
fi

echo "[1/4] Using Python: $PY_BIN ($("$PY_BIN" --version))"

if [ ! -d ".venv" ]; then
    echo "[2/4] Creating virtual environment at .venv ..."
    "$PY_BIN" -m venv .venv
else
    echo "[2/4] Reusing existing .venv"
fi

echo "[3/4] Installing Python dependencies (numpy, scipy, PySide6, pyqtgraph) ..."
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt

if [ "$(uname -s)" = "Darwin" ]; then
    echo "[4/4] Clearing macOS Gatekeeper quarantine attribute (if present) on lib/ and bin/ ..."
    xattr -dr com.apple.quarantine lib bin 2>/dev/null || true
else
    echo "[4/4] Checking C compiler & shared library ..."
fi

echo "--- Self-check ---"
PYTHONPATH="$ROOT_DIR/python:$ROOT_DIR/scope" .venv/bin/python -c "import sim_ys; print(f'sim_ys ctypes ABI v{sim_ys.abi_version()} (core {sim_ys.version_string()}) OK')"

if [ -x "$ROOT_DIR/bin/buck_vmc_sim" ]; then
    "$ROOT_DIR/bin/buck_vmc_sim" --mode closed-loop
fi

echo ""
echo "Setup complete! Next steps:"
echo "  cp -r user_config/template_step_by_step user_config/projects/my_buck"
echo "  .venv/bin/python user_config/projects/my_buck/04_run_sim.py --mode closed-loop"
echo "  .venv/bin/python tools/open_scope.py user_config/projects/my_buck/out/buck_vmc_starter_closed-loop.wfs"
