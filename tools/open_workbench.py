#!/usr/bin/env python3
"""Start the shared workbench or run a confirmed customer project headlessly."""

import argparse
import json
import sys
import webbrowser
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_TOOLS_DIR.parent))
sys.path.insert(0, str(_TOOLS_DIR))

from model_review.project_store import ProjectLibrary
from model_review.projects import ROOT
from model_review.project_server import make_server
from model_review.workbench_io import Conflict, existing_url, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="serve",
        choices=("serve", "import", "list", "inspect", "run"),
    )
    parser.add_argument("--workspace", type=Path, default=ROOT / "user_config/projects")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--config", type=Path, help="完整客户工程 JSON")
    parser.add_argument("--id", help="已保存的工程标识")
    parser.add_argument(
        "--confirm-revision", help="运行前明确确认本次审图对应的完整版本号"
    )
    args = parser.parse_args()
    try:
        library = ProjectLibrary(args.workspace)
    except Conflict:
        url = (
            existing_url(args.workspace / ".workbench")
            if args.action == "serve"
            else None
        )
        if not url:
            raise
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        return 0
    try:
        if args.action == "serve":
            with make_server(library, args.port) as server:
                url = f"http://127.0.0.1:{server.server_port}/"
                endpoint = library.metadata / "endpoint.json"
                write_json(
                    endpoint, dict(instance=server.instance, port=server.server_port)
                )
                print(url, flush=True)
                try:
                    if args.open:
                        webbrowser.open(url)
                    server.serve_forever()
                finally:
                    endpoint.unlink(missing_ok=True)
        elif args.action == "import":
            if not args.config:
                parser.error("import 需要 --config")
            project = json.loads(args.config.read_text(encoding="utf-8"))
            state = library.create(None, None, project)
            print(state["id"], state["revision"])
        elif args.action == "list":
            print(json.dumps(library.catalog(), ensure_ascii=False, indent=2))
        elif args.action == "inspect":
            state = library.state(args.id)
            from model_review.project_drawing import diagram

            path = library.root / args.id / "out" / "model.svg"
            path.write_text(diagram(state["project"]), encoding="utf-8")
            print(state["revision"], path)
            print(json.dumps(state["project"]["analysis"], ensure_ascii=False))
        else:
            if not args.confirm_revision:
                parser.error(
                    "run 需要 --confirm-revision；用 inspect 核对模型和分析设置"
                )
            library.action(args.id, "confirm", args.confirm_revision)
            state = library.action(
                args.id, "run", args.confirm_revision, background=False
            )
            if state["error"]:
                raise ValueError(state["error"])
            print(json.dumps(state["result"], ensure_ascii=False, indent=2))
            return int(not state["result"]["passed"])
    finally:
        library.writer.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
