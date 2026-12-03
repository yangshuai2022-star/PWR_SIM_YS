#!/usr/bin/env python3
"""Build a macOS app launcher for the local PFC waveform scope."""

import argparse
import os
from pathlib import Path
import plistlib
import shlex
from struct import pack
import subprocess
import sys
from tempfile import TemporaryDirectory


APP_NAME = "SIM_YS 波形示波器"
EXECUTABLE = "SimYsWaveformScope"
WFS_TYPE = "com.simys.waveform-archive"
DEFAULT_PYTHON = Path.home() / "Applications/Python_Envs/power-tools-py312/bin/python"


def render_icon(icon_path):
    from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

    image = QImage(1024, 1024, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#102133"))
    painter.drawRoundedRect(QRectF(76, 76, 872, 872), 202, 202)
    painter.setBrush(QColor("#172d42"))
    painter.drawRoundedRect(QRectF(173, 203, 678, 618), 104, 104)
    painter.setPen(QPen(QColor("#335169"), 8))
    for x in (288, 400, 512, 624, 736):
        painter.drawLine(QPointF(x, 292), QPointF(x, 732))
    for y in (292, 402, 512, 622, 732):
        painter.drawLine(QPointF(248, y), QPointF(776, y))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor("#59ead1"), 42, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    waveform = QPainterPath(QPointF(239, 512))
    waveform.cubicTo(341, 512, 328, 350, 406, 350)
    waveform.cubicTo(515, 350, 506, 681, 616, 681)
    waveform.cubicTo(696, 681, 680, 512, 785, 512)
    painter.drawPath(waveform)
    painter.end()
    members = []
    for pixels, kind in ((16, b"icp4"), (32, b"icp5"), (64, b"icp6"), (128, b"ic07"),
                         (256, b"ic08"), (512, b"ic09"), (1024, b"ic10")):
        size = image.scaled(pixels, pixels, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not size.save(buffer, "PNG"):
            raise OSError("无法编码应用图标")
        png = bytes(buffer.data())
        members.append(pack(">4sI", kind, len(png) + 8) + png)
    contents = b"".join(members)
    Path(icon_path).write_bytes(pack(">4sI", b"icns", len(contents) + 8) + contents)


def launcher(repo_dir, python):
    return f'''#!/bin/zsh
set -eu

repo_dir={shlex.quote(str(repo_dir))}
default_python={shlex.quote(str(python))}
scope_python="${{PFC_SCOPE_PYTHON:-$default_python}}"

scope_error() {{
    printf '%s\\n' "$1" >&2
    /usr/bin/osascript - "$1" <<'APPLESCRIPT' || true
on run argv
    display alert "无法打开 {APP_NAME}" message (item 1 of argv) as critical
end run
APPLESCRIPT
    exit 1
}}

[[ -x "$scope_python" ]] || scope_error "找不到 Python 环境：$scope_python"
[[ -r "$repo_dir/scope/adapters/scope_launcher.py" ]] || scope_error "找不到示波器程序：$repo_dir"
"$scope_python" -B -c 'import numpy, PySide6.QtWidgets, pyqtgraph' >/dev/null 2>&1 ||
    scope_error "Python 环境需要 NumPy、PySide6 和 PyQtGraph：$scope_python"

resources="$(cd -- "$(dirname -- "$0")" && pwd -P)"
export PFC_SCOPE_APP_ICON="$resources/{EXECUTABLE}.icns"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$repo_dir:$repo_dir/scope${{PYTHONPATH:+:$PYTHONPATH}}"
if [[ "${{1:-}}" == -psn_* ]]; then
    shift
fi
cd -- "$repo_dir"
exec "$scope_python" -m scope.adapters.scope_launcher "$@"
'''


def build(destination, repo_dir, python):
    if sys.platform != "darwin":
        raise ValueError("请在 macOS 上构建此应用")
    if destination.suffix != ".app":
        raise ValueError("应用路径须以 .app 结尾")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"应用已存在：{destination}")
    if not (repo_dir / "scope" / "adapters" / "scope_launcher.py").is_file():
        raise FileNotFoundError(f"找不到示波器入口：{repo_dir / 'scope' / 'adapters' / 'scope_launcher.py'}")
    if not python.is_file() or not os.access(python, os.X_OK):
        raise FileNotFoundError(f"找不到可执行 Python 环境：{python}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".simys-scope-build-", dir=destination.parent) as temporary:
        temporary = Path(temporary)
        app = temporary / destination.name
        contents = app / "Contents"
        macos, resources = contents / "MacOS", contents / "Resources"
        macos.mkdir(parents=True)
        resources.mkdir()
        with (contents / "Info.plist").open("wb") as f:
            plistlib.dump({
                "CFBundleDisplayName": APP_NAME,
                "CFBundleInfoDictionaryVersion": "6.0",
                "CFBundleName": APP_NAME,
                "CFBundleExecutable": EXECUTABLE,
                "CFBundleIconFile": f"{EXECUTABLE}.icns",
                "CFBundleIdentifier": "com.simys.waveform-scope",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": "1.1",
                "CFBundleVersion": "2",
                "CFBundleDocumentTypes": [{
                    "CFBundleTypeName": "SIM_YS 波形归档",
                    "CFBundleTypeRole": "Viewer",
                    "CFBundleTypeIconFile": f"{EXECUTABLE}.icns",
                    "LSHandlerRank": "Owner",
                    "LSItemContentTypes": [WFS_TYPE],
                }],
                "UTExportedTypeDeclarations": [{
                    "UTTypeIdentifier": WFS_TYPE,
                    "UTTypeDescription": "SIM_YS 波形归档",
                    "UTTypeConformsTo": ["public.data", "public.content"],
                    "UTTypeTagSpecification": {"public.filename-extension": ["wfs"]},
                }],
                "LSApplicationCategoryType": "public.app-category.utilities",
                "LSUIElement": True,
                "NSHighResolutionCapable": True,
            }, f)
        launch_script = resources / "LaunchScope"
        launch_script.write_text(launcher(repo_dir, python), encoding="utf-8")
        launch_script.chmod(0o755)
        subprocess.run([
            "/usr/bin/xcrun", "clang", "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror",
            "-framework", "AppKit", str(Path(__file__).with_name("scope_launcher.m")),
            "-o", str(macos / EXECUTABLE),
        ], check=True)
        icon_path = resources / f"{EXECUTABLE}.icns"
        subprocess.run([
            str(python), "-B", "-c",
            "import runpy, sys; runpy.run_path(sys.argv[1])['render_icon'](sys.argv[2])",
            str(Path(__file__).resolve()), str(icon_path),
        ], check=True)
        app.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Output .app path")
    parser.add_argument("--repo-dir", "--scope-dir", dest="repo_dir", type=Path,
                        default=Path(__file__).resolve().parents[2])
    parser.add_argument("--python", type=Path, default=DEFAULT_PYTHON)
    args = parser.parse_args()
    destination = args.destination.expanduser().absolute()
    try:
        build(destination, args.repo_dir.expanduser().resolve(), args.python.expanduser().absolute())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(destination)


if __name__ == "__main__":
    main()
