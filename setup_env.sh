#!/usr/bin/env bash
set -euo pipefail

# One-click Python environment installer for SIM_YS / PWR_SIM_YS (macOS & Linux).
# Usage:
#   ./setup_env.sh          # Standard setup (auto-installs Python 3.12 if missing)
#   ./setup_env.sh --cn     # Use Tsinghua PyPI mirror for faster installs in China

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

USE_CN_MIRROR=0
for arg in "$@"; do
    case "$arg" in
        --cn|--china-mirror) USE_CN_MIRROR=1 ;;
        -h|--help)
            echo "Usage: ./setup_env.sh [--cn]"
            echo "  --cn   Use Tsinghua PyPI mirror (https://pypi.tuna.tsinghua.edu.cn/simple)"
            exit 0
            ;;
    esac
done

echo "=== PWR_SIM_YS One-Click Python Environment Setup (macOS / Linux) ==="

find_python310() {
    local candidates=(
        "python3.12"
        "python3.11"
        "python3.10"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.10"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3.11"
        "/usr/local/bin/python3.10"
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
    if command -v uv >/dev/null 2>&1; then
        local uv_py=""
        uv_py="$(uv python find 3.12 2>/dev/null || uv python find '>=3.10' 2>/dev/null || true)"
        if [ -n "$uv_py" ] && "$uv_py" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
            echo "$uv_py"
            return 0
        fi
    fi
    return 1
}

try_install_python() {
    local os_name
    os_name="$(uname -s)"
    if [ "$os_name" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
        echo "[0/4] Python >= 3.10 not found; installing python@3.12 via Homebrew ..."
        brew install python@3.12
        return 0
    fi
    if command -v uv >/dev/null 2>&1; then
        echo "[0/4] Python >= 3.10 not found; installing Python 3.12 via uv ..."
        uv python install 3.12
        return 0
    fi
    if [ "$os_name" = "Linux" ] && command -v apt-get >/dev/null 2>&1; then
        echo "[0/4] Python >= 3.10 not found; attempting apt-get install python3 python3-venv ..."
        sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
        return 0
    fi
    return 1
}

if ! PY_BIN="$(find_python310)"; then
    if try_install_python && PY_BIN="$(find_python310)"; then
        :
    else
        echo "ERROR: Python >= 3.10 is required (macOS built-in /usr/bin/python3 is 3.9 and unsupported)." >&2
        echo "Please install Python 3.12, then re-run ./setup_env.sh:" >&2
        echo "  macOS : brew install python@3.12" >&2
        echo "  Linux : sudo apt-get install -y python3.12 python3.12-venv" >&2
        exit 1
    fi
fi

echo "[1/4] Using Python: $PY_BIN ($("$PY_BIN" --version))"

if [ ! -d ".venv" ]; then
    echo "[2/4] Creating virtual environment at .venv ..."
    "$PY_BIN" -m venv .venv
else
    echo "[2/4] Reusing existing .venv"
fi

PIP_ARGS=()
if [ "$USE_CN_MIRROR" -eq 1 ]; then
    PIP_ARGS+=(-i "https://pypi.tuna.tsinghua.edu.cn/simple" --trusted-host "pypi.tuna.tsinghua.edu.cn")
    echo "[3/4] Installing Python dependencies (Tsinghua PyPI mirror) & editable sim-ys package ..."
else
    echo "[3/4] Installing Python dependencies & editable sim-ys package ..."
fi

.venv/bin/python -m pip install "${PIP_ARGS[@]}" --upgrade pip setuptools wheel >/dev/null
.venv/bin/python -m pip install "${PIP_ARGS[@]}" -r requirements.txt
.venv/bin/python -m pip install --no-build-isolation --no-deps -e .

if [ "$(uname -s)" = "Darwin" ]; then
    echo "[4/4] Clearing macOS Gatekeeper quarantine attribute (if present) on lib/ and bin/ ..."
    xattr -dr com.apple.quarantine lib bin 2>/dev/null || true
else
    echo "[4/4] Verifying core Python & Scope imports ..."
fi

echo "--- Self-check ---"
.venv/bin/python -c "import numpy, pyqtgraph, PySide6, jsonschema, pycparser; print('Python stack OK: numpy', numpy.__version__, '| PySide6', PySide6.__version__, '| jsonschema', jsonschema.__version__)"
.venv/bin/sim-ys info

if [ -x "$ROOT_DIR/bin/buck_vmc_sim" ]; then
    "$ROOT_DIR/bin/buck_vmc_sim" --mode closed-loop
fi

echo ""
echo "Setup complete! Next steps:"
echo "  .venv/bin/sim-ys preflight"
echo "  .venv/bin/sim-ys mcp doctor"
echo "  .venv/bin/sim-ys mcp config --client all"
echo "  .venv/bin/sim-ys demo list"
echo "  .venv/bin/sim-ys-scope <file.wfs>"
