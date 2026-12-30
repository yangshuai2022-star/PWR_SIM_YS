"""Two stdio protocol generations sharing one catalog and one set of handlers."""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from tools.validate_sim_spec import (
    _json_errors,
    _object_with_unique_keys,
    _shape_errors,
)

from . import tools_impl

MODERN = "2026-07-28"
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INFO = {"name": "sim-ys-mcp", "version": "0.2.0"}
VERSION = "io.modelcontextprotocol/protocolVersion"
CAPS = "io.modelcontextprotocol/clientCapabilities"
MAX_MESSAGE = 2 * 1024 * 1024
TOOLS = {tool["name"]: tool for tool in tools_impl.TOOL_SCHEMAS}


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.data = code, data


def _error(request_id, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _version(params, state):
    meta = params.get("_meta", {})
    if not isinstance(meta, dict):
        raise RpcError(-32602, "Invalid _meta")
    if VERSION not in meta:
        return state.get("version")
    requested = meta[VERSION]
    if os.getenv("SIM_YS_DISABLE_MODERN") == "1":
        raise RpcError(-32601, "Modern protocol disabled in local configuration")
    if requested != MODERN:
        raise RpcError(-32022, "Unsupported protocol version", {"requested": requested, "supported": [MODERN]})
    if not isinstance(meta.get(CAPS), dict):
        raise RpcError(-32602, "Modern requests require clientCapabilities")
    return MODERN


def _complete(data, cached=False):
    if cached:
        data.update(ttlMs=5000, cacheScope="private")
    data.update(resultType="complete", _meta={"io.modelcontextprotocol/serverInfo": INFO})
    return data


CORE_MCP_TOOLS = (
    "sim_validate",
    "sim_run",
    "sim_run_matrix",
    "sim_fra",
    "sim_brief",
    "sim_inspect_roi",
    "sim_slice",
    "sim_diff",
    "sim_render_card",
    "sim_runs",
    "sim_init_topology",
)


def _visible_tools():
    profile = os.environ.get("SIM_YS_MCP_PROFILE", "").strip().lower()
    if profile == "core":
        return [TOOLS[name] for name in CORE_MCP_TOOLS if name in TOOLS]
    return list(TOOLS.values())


def _dispatch(method, params, state, cancel_event=None):
    if method == "notifications/cancelled":
        event = state["cancel"].get(params.get("requestId"))
        if event:
            event.set()
        return None
    version = _version(params, state)
    if method == "server/discover":
        if version != MODERN:
            raise RpcError(-32602, "Discovery requires modern request metadata")
        return _complete({"supportedVersions": [MODERN], "capabilities": {"tools": {}}}, True)
    if method == "initialize" and version != MODERN:
        requested = params.get("protocolVersion")
        state["version"] = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {"protocolVersion": state["version"], "capabilities": {"tools": {}}, "serverInfo": INFO}
    if method == "ping" and version != MODERN:
        return {}
    if method not in ("tools/list", "tools/call"):
        raise RpcError(-32601, "Unknown method")
    if not version:
        raise RpcError(
            -32022, "Handshake or request metadata required", {"requested": None, "supported": [MODERN]}
        )
    if method == "tools/list":
        data = {"tools": _visible_tools()}
        return _complete(data, True) if version == MODERN else data
    name, args = params.get("name"), params.get("arguments", {})
    if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
        raise RpcError(-32602, "Unknown tool or invalid call envelope")
    tool = TOOLS[name]
    if "outputSchema" in tool:
        result = tools_impl.sil_call(name, args, cancel_event)
        failed = result["outcome"] == "ERROR"
    else:
        schema = tool["inputSchema"]
        errors = [*_json_errors(args, "arguments"), *_shape_errors(args, schema, {}, "arguments")]
        if errors:
            raise RpcError(-32602, "\n".join(errors)[:2048])
        args = {k: int(v) if schema["properties"][k].get("type") == "integer" else v for k, v in args.items()}
        try:
            result = getattr(tools_impl, name)(**args)
            status = result.get("status", "")
            failed = status in {"INVALID", "BUDGET_EXHAUSTED"} or status.startswith("REJECTED_")
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            result, failed = {"status": "ERROR", "message": str(exc)}, True
    body = {"content": [{"type": "text", "text": tools_impl.compact_json(result)}], "isError": failed}
    if version not in ("2024-11-05", "2025-03-26"):
        body["structuredContent"] = result
    return _complete(body) if version == MODERN else body


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite number")
    return number


def _parse(data):
    try:
        request = json.loads(
            data.decode("utf8"),
            object_pairs_hook=_object_with_unique_keys,
            parse_float=_finite,
            parse_constant=_finite,
        )
    except (ValueError, RecursionError) as exc:
        raise RpcError(-32700, "Invalid UTF-8 JSON") from exc
    if (
        not isinstance(request, dict)
        or request.get("jsonrpc") != "2.0"
        or not isinstance(request.get("method"), str)
        or ("id" in request and type(request["id"]) not in (str, int))
    ):
        raise RpcError(-32600, "Invalid request")
    stack = [(request, 0)]
    while stack:
        obj, depth = stack.pop()
        if depth > 64:
            raise RpcError(-32600, "Nesting limit")
        if isinstance(obj, (dict, list)):
            stack.extend((v, depth + 1) for v in (obj.values() if isinstance(obj, dict) else obj))
    if not isinstance(request.get("params", {}), dict):
        raise RpcError(-32602, "Invalid params")
    return request


def _frame(line, stdin, framed):
    if not framed:
        if len(line) > MAX_MESSAGE:
            while line and not line.endswith(b"\n"):
                line = stdin.readline(MAX_MESSAGE + 1)
            raise RpcError(-32600, "Message too large")
        return line
    length = None
    while line not in (b"\r\n", b"\n"):
        key, sep, value = line.partition(b":")
        if not sep or len(line) > 8192:
            raise RpcError(-32700, "Malformed header")
        if key.strip().lower() == b"content-length":
            if length is not None or not value.strip().isdigit() or len(value.strip()) > 12:
                raise RpcError(-32700, "Invalid length")
            length = int(value)
        line = stdin.readline(8193)
    if length is None:
        raise RpcError(-32700, "Missing length")
    if length > MAX_MESSAGE:
        while length:
            chunk = stdin.read(min(length, 65536))
            if not chunk:
                break
            length -= len(chunk)
        raise RpcError(-32600, "Message too large")
    body = stdin.read(length)
    if len(body) != length:
        raise RpcError(-32700, "Incomplete message")
    return body


def serve(stdin, output):
    lock = threading.RLock()
    state = {"version": None, "cancel": {}}
    framing = None

    def send(reply):
        payload = tools_impl.compact_json(reply).encode("utf8")
        if len(payload) > MAX_MESSAGE:
            payload = json.dumps(_error(reply.get("id"), -32603, "Response too large")).encode()
        with lock:
            if framing:
                output.write(f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
            else:
                output.write(payload + b"\n")
            output.flush()

    def handle(req, event, version):
        rid = req["id"]
        try:
            local = {"version": version, "cancel": state["cancel"]}
            result = _dispatch(req["method"], req.get("params", {}), local, event)
            response = {"jsonrpc": "2.0", "id": rid, "result": result}
        except RpcError as exc:
            response = _error(rid, exc.code, str(exc), exc.data)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            response = _error(rid, -32603, "Internal tool error")
        with lock:
            state["cancel"].pop(rid, None)
            if not event.is_set():
                send(response)

    # Serialize legacy mutations. Independent SIL queries must not wait for a build.
    with ThreadPoolExecutor(1) as legacy, ThreadPoolExecutor(3) as jobs, ThreadPoolExecutor(2) as queries:
        for line in iter(lambda: stdin.readline(MAX_MESSAGE + 1), b""):
            if not line.strip():
                continue
            framed = line.lower().startswith((b"content-length:", b"content-type:"))
            if framing is None:
                framing = framed
            rid = None
            try:
                data = _frame(line, stdin, framed)
                if framed != framing:
                    raise RpcError(-32600, "Mixed stdio framing")
                req = _parse(data)
                params, method = req.get("params", {}), req["method"]
                if "id" not in req:
                    if method == "notifications/cancelled" and type(params.get("requestId")) in (str, int):
                        with lock:
                            _dispatch(method, params, state)
                    continue
                rid = req["id"]
                if method.startswith("notifications/"):
                    raise RpcError(-32600, "Notifications cannot carry a request ID")
                if method != "tools/call":
                    result = _dispatch(method, params, state)
                    send({"jsonrpc": "2.0", "id": rid, "result": result})
                    continue
                name = params.get("name")
                if not isinstance(name, str):
                    raise RpcError(-32602, "Missing tool name")
                with lock:
                    if rid in state["cancel"] or len(state["cancel"]) >= 32:
                        raise RpcError(-32600, "Duplicate ID or request queue full")
                    event = state["cancel"][rid] = threading.Event()
                pool = legacy
                if "outputSchema" in TOOLS.get(name, {}):
                    pool = jobs if name in ("sim_system_prepare", "sim_system_run", "sim_system_explore", "sim_system_handoff") else queries
                pool.submit(handle, req, event, state["version"])
            except RpcError as exc:
                send(_error(rid, exc.code, str(exc), exc.data))


def main():
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as output:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        serve(sys.stdin.buffer, output)


if __name__ == "__main__":
    main()
