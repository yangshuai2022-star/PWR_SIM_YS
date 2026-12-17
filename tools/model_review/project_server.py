"""Loopback project library, model confirmation and simulation endpoints."""

import json
import mimetypes
import re
import shutil
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tools import ti_reference_demo

from .local_http import LocalHandler, open_scope_file
from .workbench_io import Conflict

UI = Path(__file__).with_name("project_ui.html")
TI_CATALOG_UI = Path(__file__).with_name("project_ti_catalog.html")
TI_CATALOG = Path(__file__).resolve().parents[2] / "demo/ti_digitalpower_sdk/inventory.json"


def ti_catalog():
    """Return the read-only fields the workbench can show from the SDK inventory."""
    if not TI_CATALOG.is_file():
        return None
    data = json.loads(TI_CATALOG.read_text(encoding="utf-8"))
    projects = data.get("projects")
    if not isinstance(projects, list):
        raise ValueError("TI SDK 目录格式无效")

    def text(record, key):
        value = record.get(key)
        return value if isinstance(value, str) else None

    def text_list(record, key):
        value = record.get(key)
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    listed = []
    for record in projects:
        if not isinstance(record, dict):
            continue
        listed.append({
            "design_id": text(record, "design_id"),
            "project_name": text(record, "project_name"),
            "target_device": text(record, "target_device"),
            "topology": text(record, "topology"),
            "control_mode": text(record, "control_mode"),
            "modes_reviewed": text_list(record, "modes_reviewed"),
            "solution_path": text(record, "solution_path"),
            "projectspec_path": text(record, "projectspec_path"),
            "implementation_status": text(record, "implementation_status"),
            "source_usage_status": text(record, "source_usage_status"),
            "redistribution_mode": text(record, "redistribution_mode"),
            "sdk_version": text(record, "sdk_version"),
        })
    licensing = data.get("licensing")
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    ancillary_count = counts.get("in_place_ccs_projects")
    return {
        "sdk_version": text(data.get("sdk", {}), "version") if isinstance(data.get("sdk"), dict) else None,
        "counts": counts,
        "in_place_ccs_project_count": ancillary_count if isinstance(ancillary_count, int) else 0,
        "licensing": licensing if isinstance(licensing, dict) else {},
        "projects": listed,
    }


def handler(library):
    ti_runs = library.metadata / "ti-reference-runs"

    class ProjectHandler(LocalHandler):
        def do_GET(self):
            if not self.allowed_host():
                self.send_error(403)
                return
            url = urlsplit(self.path)
            route = url.path.strip("/").split("/")
            try:
                if route == [""]:
                    self.respond(UI.read_bytes(), "text/html; charset=utf-8")
                elif route == ["ti-sdk-catalog"]:
                    self.respond(TI_CATALOG_UI.read_bytes(), "text/html; charset=utf-8")
                elif route[0] == "customer-reviews":
                    from .customer_page import catalog_page

                    directory = library.metadata / "customer-reviews"
                    if len(route) == 1:
                        self.respond(
                            catalog_page(directory).encode(), "text/html; charset=utf-8"
                        )
                    elif (
                        len(route) == 2
                        and re.fullmatch(r"[0-9a-f]{64}", route[1])
                        and (directory / (route[1] + ".html")).is_file()
                    ):
                        self.respond(
                            (directory / (route[1] + ".html")).read_bytes(),
                            "text/html; charset=utf-8",
                        )
                    else:
                        self.send_error(404)
                elif route == ["api", "instance"]:
                    self.send_json(dict(instance=self.server.instance))
                elif route == ["api", "projects"]:
                    self.send_json(library.catalog())
                elif route == ["api", "ti-sdk-catalog"]:
                    catalog = ti_catalog()
                    if catalog is None:
                        self.send_json({"error": "本发行包未提供 TI SDK 目录。"}, 404)
                    else:
                        self.send_json(catalog)
                elif route == ["api", "ti-reference-demos"]:
                    self.send_json({"demos": ti_reference_demo.list_demos()})
                elif len(route) == 4 and route[:2] == ["api", "ti-reference-runs"] and route[3] == "wfs":
                    run = ti_reference_demo.find_run(ti_runs, route[2])
                    if not run["wfs_path"]:
                        self.send_error(404)
                        return
                    path = Path(run["wfs_path"])
                    with path.open("rb") as stream:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Disposition", 'attachment; filename="simulation.wfs"')
                        self.send_header("Content-Length", str(path.stat().st_size))
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.end_headers()
                        shutil.copyfileobj(stream, self.wfile)
                elif route[:2] == ["api", "project"] and len(route) >= 3:
                    key = route[2]
                    rev = parse_qs(url.query).get("revision", [None])[0]
                    if len(route) == 5 and route[3] == "artifacts":
                        path = library.artifact(key, route[4], rev)
                        mime = (
                            mimetypes.guess_type(path.name)[0]
                            or "application/octet-stream"
                        )
                        with path.open("rb") as f:
                            self.send_response(200)
                            self.send_header("Content-Type", mime)
                            self.send_header("Content-Length", str(path.stat().st_size))
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("X-Content-Type-Options", "nosniff")
                            self.end_headers()
                            shutil.copyfileobj(f, self.wfile)
                        return
                    state = library.state(key)
                    if rev is not None and rev != state["revision"]:
                        raise Conflict("该工程已更改，请重新载入")
                    if len(route) == 3:
                        self.send_json(state)
                    elif route[3:] == ["diagram.svg"]:
                        from .project_drawing import diagram

                        self.respond(
                            diagram(state["project"]).encode(),
                            "image/svg+xml; charset=utf-8",
                        )
                    elif route[3:] == ["export.json"]:
                        self.send_json(state["project"], filename=key + ".json")
                    else:
                        self.send_error(404)
                else:
                    self.send_error(404)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Conflict as exc:
                self.send_json(dict(error=str(exc)), 409)
            except (ValueError, OSError, KeyError) as exc:
                self.send_json(dict(error=str(exc)), 400)

        def do_POST(self):
            origin = self.headers.get("Origin")
            if not self.allowed_host() or (
                origin and origin != "http://" + self.headers.get("Host", "")
            ):
                self.send_error(403)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            route = urlsplit(self.path).path.strip("/").split("/")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 256 * 1024:
                    raise ValueError("请求大小无效")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("请求需要 JSON 对象")
                if route == ["api", "projects"]:
                    self.send_json(
                        library.create(
                            data.get("preset"), data.get("name"), data.get("project")
                        ),
                        201,
                    )
                elif route == ["api", "ti-reference-runs"]:
                    result = ti_reference_demo.run_demo(data.get("demo_id"), data.get("scenario_id"), ti_runs)
                    self.send_json(result, 201)
                elif len(route) == 4 and route[:2] == ["api", "ti-reference-runs"] and route[3] == "scope":
                    run = ti_reference_demo.find_run(ti_runs, route[2])
                    if not run["wfs_path"]:
                        raise ValueError("本次运行没有可打开的 WFS")
                    open_scope_file(Path(run["wfs_path"]))
                    self.send_json({"opened": True})
                elif len(route) == 4 and route[:2] == ["api", "project"]:
                    key, action = route[2:]
                    rev = data.get("revision")
                    if action == "scope":
                        if not isinstance(rev, str):
                            raise Conflict("请先载入当前版本")
                        state = library.state(key)
                        kind = (
                            "csv"
                            if state["project"]["analysis"]["domain"] == "frequency"
                            else "wfs"
                        )
                        open_scope_file(library.artifact(key, kind, rev))
                        self.send_json({"opened": True})
                    else:
                        self.send_json(
                            library.action(key, action, rev, data.get("project"))
                        )
                else:
                    self.send_error(404)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Conflict as exc:
                self.send_json(dict(error=str(exc)), 409)
            except (ValueError, OSError, KeyError, TypeError, OverflowError) as exc:
                self.send_json(dict(error=str(exc)), 400)

    return ProjectHandler


def make_server(library, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler(library))
    server.instance = uuid.uuid4().hex
    return server
