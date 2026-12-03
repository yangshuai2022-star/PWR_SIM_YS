#!/bin/zsh
set -eu

scope_dir="$(cd -- "$(dirname -- "$0")" && pwd -P)"
scope_python="${WAVEFORM_SCOPE_PYTHON:-$HOME/Applications/Python_Envs/power-tools-py312/bin/python}"
if [[ ! -x "$scope_python" ]]; then
    scope_python="$(command -v python3)"
fi
if ! "$scope_python" -c 'import numpy, PySide6, pyqtgraph' >/dev/null 2>&1; then
    printf '%s\n' '请用 WAVEFORM_SCOPE_PYTHON 指定已安装 NumPy、PySide6 和 PyQtGraph 的 Python。'
    exit 1
fi
cd "$scope_dir/.."
export PYTHONDONTWRITEBYTECODE=1
exec "$scope_python" -m waveform_scope "$@"
