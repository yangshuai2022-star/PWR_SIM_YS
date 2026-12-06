"""JSON-RPC stdio transport for the SIM_YS MCP tools."""

from __future__ import annotations

import json
import os
import sys
import traceback

from tools.validate_sim_spec import _json_errors, _object_with_unique_keys, _shape_errors

from . import tools_impl


PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TOOLS = {tool["name"]: tool for tool in tools_impl.TOOL_SCHEMAS}


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _tool_result(result, is_error=False):
    return {"content": [{"type": "text", "text": tools_impl.compact_json(result)}],
            "structuredContent": result, "isError": is_error}


def _dispatch(method, params):
    if method == "initialize":
        requested = params.get("protocolVersion")
        return {"protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {}}, "serverInfo": {"name": "sim-ys-mcp", "version": "0.1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools_impl.TOOL_SCHEMAS}
    if method != "tools/call":
        raise RpcError(-32601, f"Unknown method {method!r}")

    name, args = params.get("name"), params.get("arguments", {})
    if not isinstance(name, str) or name not in TOOLS:
        raise RpcError(-32602, "Unknown tool name")
    schema = TOOLS[name]["inputSchema"]
    errors = [*_json_errors(args, "arguments"), *_shape_errors(args, schema, {}, "arguments")]
    if errors:
        raise RpcError(-32602, "\n".join(errors))
    args = {key: int(value) if schema["properties"][key].get("type") == "integer" else value
            for key, value in args.items()}
    try:
        result = getattr(tools_impl, name)(**args)
        status = result.get("status", "")
        return _tool_result(result, status in {"INVALID", "BUDGET_EXHAUSTED"} or status.startswith("REJECTED_"))
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        return _tool_result({"status": "ERROR", "message": str(exc)}, True)


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _response(data):
    try:
        request = json.loads(data.decode("utf-8"), object_pairs_hook=_object_with_unique_keys)
    except (ValueError, RecursionError) as exc:
        return _error(None, -32700, f"Invalid JSON: {exc}")

    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return _error(None, -32600, "Invalid JSON-RPC request")
    if "id" not in request:
        # notifications/initialized and other notifications have no reply.
        return None
    request_id = request["id"]
    if request_id is not None and type(request_id) not in (str, int):
        return _error(None, -32600, "Invalid JSON-RPC request ID")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "params must be an object")
    try:
        result = _dispatch(request["method"], params)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except RpcError as exc:
        return _error(request_id, exc.code, str(exc))


def _is_header(line):
    return line.lower().startswith((b"content-length:", b"content-type:"))


def _read_header_body(line, stdin):
    length = None
    while line not in (b"\r\n", b"\n"):
        if not line:
            raise ValueError("Incomplete message header")
        key, separator, value = line.partition(b":")
        if not separator:
            raise ValueError("Malformed message header")
        if key.strip().lower() == b"content-length":
            if length is not None or not value.strip().isdigit():
                raise ValueError("Invalid Content-Length header")
            length = int(value)
        line = stdin.readline()
    if length is None:
        raise ValueError("Missing Content-Length header")
    body = stdin.read(length)
    if len(body) != length:
        raise ValueError("Incomplete Content-Length message")
    return body


def _send(output, response, framed):
    payload = tools_impl.compact_json(response).encode("utf-8")
    if framed:
        output.write(f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload)
    else:
        output.write(payload + b"\n")
    output.flush()


def serve(stdin, output):
    for line in iter(stdin.readline, b""):
        if not line.strip():
            continue
        framed = _is_header(line)
        try:
            data = _read_header_body(line, stdin) if framed else line
        except (ValueError, OverflowError) as exc:
            _send(output, _error(None, -32700, str(exc)), framed)
            return
        response = _response(data)
        if response is not None:
            _send(output, response, framed)


def main():
    # Keep protocol output separate from Python and native runner stdout.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as output:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        serve(sys.stdin.buffer, output)


if __name__ == "__main__":
    main()
