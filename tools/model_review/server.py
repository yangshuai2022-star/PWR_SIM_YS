"""Loopback-only transport for the model review application."""
import json
import shutil
import uuid
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .drawing import diagram
from .local_http import LocalHandler, open_scope_file
from .session import Conflict

UI = Path(__file__).with_name("ui.html")


def draw(state):
    return diagram(state["config"], state["wiring"])


def open_scope(workspace, revision):
    if not isinstance(revision, str):
        raise Conflict("请先载入本次运行的模型版本")
    open_scope_file(workspace.artifact("wfs_path", revision=revision))


def snapshot(state):
    marker = "<!--MODEL_REVIEW_SNAPSHOT-->"
    template = UI.read_text(encoding="utf-8")
    if marker not in template:
        raise ValueError("缺少离线报告入口")
    payload = json.dumps(state, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    embedded = f'<script type="application/json" id="snapshot">{payload}</script>'
    embedded += '<template id="frozen-diagram">' + draw(state) + '</template>'
    return template.replace(marker, embedded)


def handler(workspace):
    class ReviewHandler(LocalHandler):
        def do_GET(self):
            if not self.allowed_host():
                self.send_error(403)
                return
            path = urlsplit(self.path).path
            try:
                if path == "/":
                    self.respond(UI.read_bytes(), "text/html; charset=utf-8")
                elif path == "/api/instance":
                    self.send_json({"instance": self.server.instance})
                elif path == "/api/state":
                    self.send_json(workspace.state())
                elif path == "/api/export":
                    state = workspace.state()
                    profile = {key: state[key] for key in ("schema", "revision", "config", "wiring")}
                    self.send_json(profile, filename="buck-config.json")
                elif path == "/diagram.svg":
                    state = workspace.state()
                    requested = parse_qs(urlsplit(self.path).query).get("revision")
                    if requested and requested != [state["revision"]]:
                        raise Conflict("此图的版本已更新，重新载入当前参数")
                    self.respond(draw(state).encode(), "image/svg+xml; charset=utf-8")
                elif path == "/report.html":
                    self.respond(snapshot(workspace.state()).encode(), "text/html; charset=utf-8",
                                 filename="buck-model-review.html")
                elif path in ("/artifacts/waveform", "/artifacts/analysis"):
                    f = workspace.artifact("wfs_path" if path.endswith("waveform") else "analysis_path")
                    with f.open("rb") as stream:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Length", str(f.stat().st_size))
                        self.send_header("Content-Disposition", f'attachment; filename="{f.name}"')
                        self.end_headers()
                        shutil.copyfileobj(stream, self.wfile)
                else:
                    self.send_error(404)
            except Conflict as exc:
                self.send_json({"error": str(exc)}, 409)
            except (ValueError, OSError) as exc:
                self.send_json({"error": str(exc)}, 400)

        def do_POST(self):
            origin = self.headers.get("Origin")
            if not self.allowed_host() or (origin and origin != "http://" + self.headers.get("Host", "")):
                self.send_error(403)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError("请求内容过长或为空")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("请求需要 JSON 对象")
                rev = body.get("revision")
                path = urlsplit(self.path).path
                if path == "/api/save":
                    workspace.save(body.get("config"), rev)
                elif path == "/api/confirm":
                    workspace.confirm(rev, "review-ui")
                elif path == "/api/run":
                    workspace.start(rev)
                elif path == "/api/scope":
                    open_scope(workspace, rev)
                    self.send_json({"opened": True})
                    return
                else:
                    self.send_error(404)
                    return
                self.send_json(workspace.state())
            except Conflict as exc:
                self.send_json({"error": str(exc)}, 409)
            except (ValueError, TypeError, OverflowError, OSError) as exc:
                self.send_json({"error": str(exc)}, 400)

    return ReviewHandler


def make_server(workspace, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler(workspace))
    server.instance = uuid.uuid4().hex
    return server
