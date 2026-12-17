"""Loopback-only transport and native Scope handoff."""

import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def open_scope_file(wfs):
    if not wfs.is_file():
        raise ValueError("本次运行的 WFS 文件不存在")
    try:
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/open_scope.py"), str(wfs)],
            capture_output=True,
            text=True,
            timeout=12,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("示波器未及时响应，可以下载 WFS 后打开") from exc
    if result.returncode:
        raise ValueError(
            "示波器启动失败：" + (result.stderr.strip() or str(result.returncode))
        )
    if result.stdout.startswith("Scope skipped:"):
        raise ValueError("当前运行环境禁用了示波器窗口，可以下载 WFS 后打开")


class LocalHandler(BaseHTTPRequestHandler):
    def allowed_host(self):
        accepted = {
            f"{name}:{self.server.server_port}" for name in ("127.0.0.1", "localhost")
        }
        return self.headers.get("Host") in accepted

    def respond(self, data, mime, code=200, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{filename}"'
            )
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, data, code=200, filename=None):
        self.respond(
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode(),
            "application/json; charset=utf-8",
            code,
            filename,
        )
