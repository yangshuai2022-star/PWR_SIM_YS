"""CLI helpers for `sim-ys mcp` (doctor, config, install) with zero API key."""

from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from ._core import abi_version, find_core_library, find_repo_root, version_string

MCP_USAGE = """Usage:
  sim-ys mcp                       Start local stdio JSON-RPC MCP server (zero API key)
  sim-ys mcp doctor [options]      Verify Python, dependencies, core ABI, and local stdio handshake
  sim-ys mcp config [options]      Generate ready-to-paste client configs (use --profile core for 11 AI-native tools)
  sim-ys mcp install [options]     Preview or safely merge SIM_YS into a local AI client config (supports --profile core)

Privacy & execution model:
  SIM_YS never asks for an LLM API key and never uploads user code.
  Your chosen AI assistant connects locally via stdio and executes SIM_YS on your machine.
"""

FIRST_RUN_PROMPT = (
    "请通过本地 sim-ys MCP 工具执行以下纯本地闭环验证（不要编造任何数值，优先走低上下文渐进式协议）：\n"
    "1. 调用 sim_validate 检查 user_config/projects/demo_buck_48v12v；\n"
    "2. 调用 sim_run 运行 nominal_load_step 工况（自动注册 run:latest 句柄）；\n"
    "3. 调用 sim_brief(target=\"run:latest\") 获取 L0 总览，再调用 sim_inspect_roi(target=\"run:latest\", roi=\"steady_state\") 核查稳态指标、死区与直通（需要看图时可调用 sim_render_card）；\n"
    "4. 列出实际调用的文件路径、关键指标、求解器健康状态及仍需台架验证的事项（若为 full profile 也可按需调用 sim_pack_review 生成离线 HTML 报告）。"
)

CLIENTS = ("claude", "cursor", "codex", "antigravity")


def _parse_args(parser: argparse.ArgumentParser, args: list[str]) -> tuple[argparse.Namespace | None, int | None]:
    try:
        return parser.parse_args(args), None
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 2)
        return None, code


def _sub_env(repo: Path) -> dict[str, str]:
    env = os.environ.copy()
    entries = [str(repo), str(repo / "python"), str(repo / "scope")]
    existing = env.get("PYTHONPATH")
    if existing:
        entries.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(entries))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _resolve_repo(repo_arg: str | None) -> Path:
    if repo_arg:
        return Path(repo_arg).expanduser().resolve()
    return find_repo_root().resolve()


def _resolve_mcp_command(repo: Path, exe_override: str | None = None) -> list[str]:
    if exe_override:
        return [os.path.abspath(Path(exe_override).expanduser()), "mcp"]
    if os.name == "nt":
        venv_exe = repo / ".venv" / "Scripts" / "sim-ys.exe"
    else:
        venv_exe = repo / ".venv" / "bin" / "sim-ys"
    if venv_exe.is_file():
        return [os.path.abspath(venv_exe), "mcp"]
    which_exe = shutil.which("sim-ys")
    if which_exe:
        return [os.path.abspath(which_exe), "mcp"]
    return [os.path.abspath(sys.executable), "-m", "sim_ys.cli", "mcp"]


def _format_shell_cmd(parts: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return " ".join(shlex.quote(p) for p in parts)


def _check_dependencies() -> dict[str, dict[str, object]]:
    specs = (
        ("jsonschema", True, "Required for MCP schema validation"),
        ("pycparser", False, "Recommended for System SIL C header parsing"),
        ("numpy", True, "Required for waveform analysis and tools"),
        ("scipy", False, "Recommended for Virtual FRA loop tuning"),
    )
    results: dict[str, dict[str, object]] = {}
    for mod_name, required, note in specs:
        try:
            mod = importlib.import_module(mod_name)
            results[mod_name] = {
                "ok": True,
                "required": required,
                "version": str(getattr(mod, "__version__", "unknown")),
                "note": note,
            }
        except Exception as exc:
            results[mod_name] = {
                "ok": False,
                "required": required,
                "error": f"{type(exc).__name__}: {exc}",
                "note": note,
            }
    return results


def _detect_c_toolchain() -> dict[str, object]:
    candidates = ("cl", "clang", "gcc", "cc") if os.name == "nt" else ("clang", "gcc", "cc")
    found_path = None
    found_name = None
    for tool in candidates:
        resolved = shutil.which(tool)
        if resolved:
            found_name = tool
            found_path = resolved
            break
    return {
        "ok": found_path is not None,
        "required": False,
        "compiler": found_name,
        "path": found_path,
        "note": (
            "Optional: precompiled Open-Core binaries and MNA demos do NOT require a C compiler; "
            "needed only for custom C plants or SIL plugins."
        ),
    }


def _run_stdio_smoke(repo: Path, skip_validate: bool) -> tuple[dict[str, object], dict[str, object]]:
    demo_dir = repo / "user_config" / "projects" / "demo_buck_48v12v"
    run_validate = (not skip_validate) and (demo_dir / "sim_spec.json").is_file()

    def msg(method: str, params: dict[str, object] | None = None, req_id: int | None = None) -> bytes:
        payload: dict[str, object] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if req_id is not None:
            payload["id"] = req_id
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    requests = [
        msg("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "sim-ys-mcp-doctor", "version": "1.0"}}, 1),
        msg("notifications/initialized"),
        msg("ping", req_id=2),
        msg("tools/list", req_id=3),
    ]
    expected_ids = [1, 2, 3]
    if run_validate:
        requests.append(msg("tools/call", {"name": "sim_validate", "arguments": {"project_dir": str(demo_dir)}}, 4))
        expected_ids.append(4)

    cmd = [sys.executable, "-m", "sim_ys.mcp_server"]
    try:
        proc = subprocess.run(
            cmd,
            input=b"\n".join(requests) + b"\n",
            capture_output=True,
            cwd=repo,
            env=_sub_env(repo),
            timeout=25,
        )
    except Exception as exc:
        handshake = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        validate = {"status": "SKIPPED", "ok": True, "note": "Skipped because stdio handshake failed"}
        return handshake, validate

    if proc.returncode != 0:
        err_text = proc.stderr.decode("utf-8", errors="replace").strip()
        handshake = {"ok": False, "returncode": proc.returncode, "error": err_text[-1000:]}
        validate = {"status": "SKIPPED", "ok": True, "note": "Skipped because stdio handshake failed"}
        return handshake, validate

    replies: dict[int, dict[str, object]] = {}
    parse_errors: list[str] = []
    for raw_line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and isinstance(obj.get("id"), int):
                replies[obj["id"]] = obj
        except Exception as exc:
            parse_errors.append(f"{type(exc).__name__}: {exc}")

    missing = [rid for rid in expected_ids if rid not in replies]
    if missing or parse_errors:
        handshake = {
            "ok": False,
            "missing_ids": missing,
            "parse_errors": parse_errors[:5],
            "stderr": proc.stderr.decode("utf-8", errors="replace").strip()[-500:],
        }
        validate = {"status": "SKIPPED", "ok": True}
        return handshake, validate

    tools_res = replies[3].get("result", {})
    tools = tools_res.get("tools", []) if isinstance(tools_res, dict) else []
    tool_names = [str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name")]
    ping_ok = "result" in replies[2] and "error" not in replies[2]
    init_ok = "result" in replies[1] and "error" not in replies[1]
    handshake = {
        "ok": bool(init_ok and ping_ok and len(tool_names) >= 8),
        "protocol_version": (
            replies[1].get("result", {}).get("protocolVersion")
            if isinstance(replies[1].get("result"), dict)
            else None
        ),
        "tool_count": len(tool_names),
        "tool_names": tool_names,
        "sil_enabled": "sim_capabilities" in tool_names,
    }

    if not run_validate:
        reason = "Skipped via --skip-validate" if skip_validate else f"Demo spec not found at {demo_dir}"
        validate = {"status": "SKIPPED", "ok": True, "note": reason}
    else:
        call_reply = replies[4]
        call_res = call_reply.get("result") if isinstance(call_reply, dict) else None
        structured = call_res.get("structuredContent") if isinstance(call_res, dict) else None
        is_err = bool(call_res.get("isError")) if isinstance(call_res, dict) else True
        val_status = structured.get("status") if isinstance(structured, dict) else None
        if not is_err and val_status == "PASS":
            validate = {"status": "PASS", "ok": True, "project": str(demo_dir)}
        else:
            validate = {
                "status": "FAIL",
                "ok": False,
                "project": str(demo_dir),
                "reply": call_reply,
            }
    return handshake, validate


def _cmd_doctor(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="sim-ys mcp doctor", description="Run offline local MCP diagnostics.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON report")
    parser.add_argument("--skip-validate", action="store_true", help="Skip demo sim_validate smoke check")
    parser.add_argument("--repo", help="Explicit SIM_YS repository root")
    ns, code = _parse_args(parser, args)
    if code is not None or ns is None:
        return code if code is not None else 2

    repo = _resolve_repo(ns.repo)
    py_ok = sys.version_info >= (3, 10)
    deps = _check_dependencies()

    lib_path = find_core_library(repo)
    core_check: dict[str, object] = {
        "ok": False,
        "library_path": str(lib_path) if lib_path else None,
        "abi_version": None,
        "version": None,
    }
    if lib_path is not None:
        try:
            core_check["abi_version"] = abi_version(lib_path)
            core_check["version"] = version_string(lib_path)
            core_check["ok"] = True
        except Exception as exc:
            core_check["error"] = f"{type(exc).__name__}: {exc}"

    toolchain_check = _detect_c_toolchain()

    if py_ok and deps["jsonschema"]["ok"]:
        handshake_check, validate_check = _run_stdio_smoke(repo, ns.skip_validate)
    else:
        reasons = []
        if not py_ok:
            reasons.append(f"Python >= 3.10 required (got {platform.python_version()})")
        if not deps["jsonschema"]["ok"]:
            reasons.append("jsonschema not installed")
        msg = "; ".join(reasons)
        handshake_check = {"ok": False, "skipped": True, "error": msg}
        validate_check = {"status": "SKIPPED", "ok": True, "note": msg}

    all_ok = bool(
        py_ok
        and deps["jsonschema"]["ok"]
        and core_check["ok"]
        and handshake_check["ok"]
        and validate_check["ok"]
    )
    status = "PASS" if all_ok else "BLOCKED"

    next_actions: list[str] = []
    if not py_ok or not deps["jsonschema"]["ok"]:
        setup_cmd = ".\\setup_env.ps1 -CN" if os.name == "nt" else "./setup_env.sh --cn"
        next_actions.append(f"Run {setup_cmd} and use .venv Python/sim-ys.")
    if not core_check["ok"]:
        next_actions.append("Build core library with 'cmake -S . -B build_cmake -DCMAKE_BUILD_TYPE=Release && cmake --build build_cmake --parallel', or extract prebuilt lib/ into the repo root.")
    if all_ok:
        next_actions.append("sim-ys mcp config --client all")
        next_actions.append("sim-ys mcp install --client cursor --apply")

    report = {
        "status": status,
        "api_key_required": False,
        "network_required": False,
        "repo_root": str(repo),
        "resolved_mcp_command": _resolve_mcp_command(repo),
        "checks": {
            "python": {
                "ok": py_ok,
                "version": platform.python_version(),
                "executable": sys.executable,
            },
            "dependencies": deps,
            "core_library": core_check,
            "c_toolchain": toolchain_check,
            "stdio_handshake": handshake_check,
            "validate_smoke": validate_check,
        },
        "next_actions": next_actions,
    }

    if ns.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"SIM_YS MCP Doctor: {status} (Zero API Key · 100% Local)")
        print(f"  Repo root       : {repo}")
        print(f"  [ {'PASS' if py_ok else 'FAIL'} ] Python          : {platform.python_version()} ({sys.executable})")
        for name in ("jsonschema", "numpy", "scipy", "pycparser"):
            info = deps[name]
            tag = "PASS" if info["ok"] else ("FAIL" if info["required"] else "WARN")
            ver = info.get("version") if info["ok"] else info.get("error")
            print(f"  [ {tag:4s} ] {name:<16}: {ver}")
        core_tag = "PASS" if core_check["ok"] else "FAIL"
        core_detail = (
            f"ABI v{core_check['abi_version']} ({core_check['version']}) @ {core_check['library_path']}"
            if core_check["ok"]
            else (core_check.get("error") or "libsim_ys_core not found")
        )
        print(f"  [ {core_tag:4s} ] Core library    : {core_detail}")
        tc_tag = "PASS" if toolchain_check["ok"] else "INFO"
        tc_detail = (
            f"{toolchain_check['compiler']} ({toolchain_check['path']})"
            if toolchain_check["ok"]
            else "Not found (optional — not needed for precompiled Open-Core / MNA)"
        )
        print(f"  [ {tc_tag:4s} ] C toolchain     : {tc_detail}")
        hs_tag = "PASS" if handshake_check["ok"] else "FAIL"
        hs_detail = (
            f"{handshake_check.get('tool_count')} tools (SIL={'yes' if handshake_check.get('sil_enabled') else 'no'}, proto={handshake_check.get('protocol_version')})"
            if handshake_check["ok"]
            else str(handshake_check.get("error") or "handshake failed")
        )
        print(f"  [ {hs_tag:4s} ] stdio handshake : {hs_detail}")
        val_tag = validate_check["status"]
        print(f"  [ {val_tag:4s} ] validate smoke  : {validate_check.get('project') or validate_check.get('note', '')}")
        if next_actions:
            print("Next steps:")
            for item in next_actions:
                print(f"  - {item}")
    return 0 if all_ok else 1


def _build_client_configs(
    repo: Path, cmd_parts: list[str], *, profile: str = "full"
) -> dict[str, dict[str, object]]:
    command = cmd_parts[0]
    args = cmd_parts[1:]
    cwd = str(repo)
    json_entry: dict[str, object] = {"command": command, "args": args, "cwd": cwd}
    claude_parts = ["claude", "mcp", "add", "--transport", "stdio", "sim-ys"]
    toml_args = ", ".join(json.dumps(item) for item in args)
    toml_lines = [
        "[mcp_servers.sim-ys]",
        f"command = {json.dumps(command)}",
        f"args = [{toml_args}]",
        f"cwd = {json.dumps(cwd)}",
        "tool_timeout_sec = 900",
    ]
    if profile == "core":
        json_entry["env"] = {"SIM_YS_MCP_PROFILE": "core"}
        claude_parts.extend(["-e", "SIM_YS_MCP_PROFILE=core"])
        toml_lines.extend(["", "[mcp_servers.sim-ys.env]", 'SIM_YS_MCP_PROFILE = "core"'])
    claude_parts.extend(["--", command, *args])
    json_doc = {"mcpServers": {"sim-ys": json_entry}}
    toml_block = "\n".join(toml_lines)

    return {
        "claude": {
            "method": "cli",
            "command_line": _format_shell_cmd(claude_parts),
            "argv": claude_parts,
            "entry": json_entry,
        },
        "codex": {
            "method": "toml",
            "default_path": str(Path.home() / ".codex" / "config.toml"),
            "toml": toml_block,
            "entry": {**json_entry, "tool_timeout_sec": 900},
        },
        "cursor": {
            "method": "json",
            "project_path": str(repo / ".cursor" / "mcp.json"),
            "user_path": str(Path.home() / ".cursor" / "mcp.json"),
            "json": json_doc,
        },
        "antigravity": {
            "method": "json",
            "default_path": str(Path.home() / ".gemini" / "antigravity" / "mcp_config.json"),
            "json": json_doc,
        },
    }


def _cmd_config(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="sim-ys mcp config", description="Print MCP client configurations.")
    parser.add_argument("--client", choices=(*CLIENTS, "all"), default="all", help="Target AI client")
    parser.add_argument(
        "--profile",
        choices=("full", "core"),
        default="full",
        help="MCP tool profile: 'full' (all tools) or 'core' (11 AI-native tools via SIM_YS_MCP_PROFILE=core)",
    )
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    parser.add_argument("--exe", help="Override path to sim-ys executable")
    parser.add_argument("--repo", help="Override SIM_YS repository root")
    ns, code = _parse_args(parser, args)
    if code is not None or ns is None:
        return code if code is not None else 2

    repo = _resolve_repo(ns.repo)
    cmd_parts = _resolve_mcp_command(repo, ns.exe)
    all_configs = _build_client_configs(repo, cmd_parts, profile=ns.profile)
    selected_keys = list(CLIENTS) if ns.client == "all" else [ns.client]
    selected = {k: all_configs[k] for k in selected_keys}

    payload = {
        "api_key_required": False,
        "network_required": False,
        "profile": ns.profile,
        "repo_root": str(repo),
        "command": cmd_parts[0],
        "args": cmd_parts[1:],
        "clients": selected,
        "first_run_prompt": FIRST_RUN_PROMPT,
    }
    if ns.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print("SIM_YS Local MCP Configuration (Zero API Key · 100% Local)")
    print(f"Repository : {repo}")
    print(f"Command    : {cmd_parts[0]} {' '.join(cmd_parts[1:])}")
    print("")
    if "claude" in selected:
        print("[Claude Code] Run in your project directory:")
        print(f"  {selected['claude']['command_line']}")
        print("")
    if "cursor" in selected:
        print(f"[Cursor] Merge into {selected['cursor']['project_path']} (or {selected['cursor']['user_path']}):")
        print(json.dumps(selected["cursor"]["json"], indent=2, ensure_ascii=False))
        print("")
    if "antigravity" in selected:
        print(f"[Antigravity] Merge into {selected['antigravity']['default_path']} (or View raw config):")
        print(json.dumps(selected["antigravity"]["json"], indent=2, ensure_ascii=False))
        print("")
    if "codex" in selected:
        print(f"[Codex] Add to {selected['codex']['default_path']}:")
        print(selected["codex"]["toml"])
        print("")
    print("[Ready-to-Paste First-Run Prompt]")
    print(FIRST_RUN_PROMPT)
    return 0


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _merge_json_mcp_config(existing_text: str | None, entry: dict[str, object]) -> tuple[str, str]:
    if existing_text is None or not existing_text.strip():
        data: dict[str, object] = {}
        action = "create"
    else:
        parsed = json.loads(existing_text)
        if not isinstance(parsed, dict):
            raise ValueError("Existing JSON root must be an object.")
        data = parsed
        action = "update"
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise ValueError("Existing 'mcpServers' field must be a JSON object.")
    if "sim-ys" not in servers and action == "update":
        action = "merge"
    servers["sim-ys"] = entry
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n", action


_TOML_HEADER_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")


def _merge_codex_toml(existing_text: str | None, toml_block: str) -> tuple[str, str]:
    block = toml_block.strip() + "\n"
    if existing_text is None or not existing_text.strip():
        return block, "create"
    lines = existing_text.splitlines(keepends=True)
    start_idx = None
    end_idx = len(lines)
    for idx, line in enumerate(lines):
        match = _TOML_HEADER_RE.match(line)
        if not match:
            continue
        section = match.group(1).strip()
        if start_idx is None:
            if section == "mcp_servers.sim-ys":
                start_idx = idx
        else:
            if section == "mcp_servers.sim-ys.env":
                continue
            end_idx = idx
            break
    if start_idx is not None:
        prefix = "".join(lines[:start_idx])
        suffix = "".join(lines[end_idx:])
        if suffix and not suffix.startswith("\n"):
            block = block + "\n"
        return prefix + block + suffix, "update"
    base = existing_text.rstrip()
    return base + "\n\n" + block, "merge"


def _cmd_install(args: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="sim-ys mcp install",
        description="Preview (default) or safely apply SIM_YS MCP registration into an AI client.",
    )
    parser.add_argument("--client", required=True, choices=CLIENTS, help="Target AI client")
    parser.add_argument(
        "--profile",
        choices=("full", "core"),
        default="full",
        help="MCP tool profile: 'full' (all tools) or 'core' (11 AI-native tools via SIM_YS_MCP_PROFILE=core)",
    )
    parser.add_argument("--scope", choices=("project", "user"), default="project", help="Cursor config scope")
    parser.add_argument("--target", help="Explicit target config file path")
    parser.add_argument("--apply", action="store_true", help="Write changes (omit for safe dry-run preview)")
    parser.add_argument("--dry-run", action="store_true", help="Force dry-run preview even if --apply is passed")
    parser.add_argument("--exe", help="Override path to sim-ys executable")
    parser.add_argument("--repo", help="Override SIM_YS repository root")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    ns, code = _parse_args(parser, args)
    if code is not None or ns is None:
        return code if code is not None else 2

    repo = _resolve_repo(ns.repo)
    cmd_parts = _resolve_mcp_command(repo, ns.exe)
    configs = _build_client_configs(repo, cmd_parts, profile=ns.profile)
    do_apply = bool(ns.apply and not ns.dry_run)

    if ns.client == "claude":
        claude_cfg = configs["claude"]
        if not do_apply:
            result = {
                "status": "DRY_RUN",
                "client": "claude",
                "applied": False,
                "command_line": claude_cfg["command_line"],
                "next_action": "Re-run with --apply (or run the command above inside your project).",
            }
            if ns.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print("[DRY-RUN] Claude Code MCP registration command:")
                print(f"  {claude_cfg['command_line']}")
                print("Re-run with --apply to invoke `claude mcp add` directly.")
            return 0
        claude_bin = shutil.which("claude")
        if not claude_bin:
            result = {
                "status": "ERROR",
                "client": "claude",
                "applied": False,
                "message": "`claude` CLI not found on PATH.",
                "command_line": claude_cfg["command_line"],
            }
            if ns.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print("sim-ys mcp install: `claude` CLI not found on PATH.", file=sys.stderr)
                print(f"Run manually: {claude_cfg['command_line']}", file=sys.stderr)
            return 2
        argv = [claude_bin, *claude_cfg["argv"][1:]]
        proc = subprocess.run(argv, cwd=repo, capture_output=True, text=True)
        if proc.returncode != 0:
            if ns.json:
                print(json.dumps({
                    "status": "ERROR",
                    "client": "claude",
                    "applied": False,
                    "returncode": proc.returncode,
                    "stderr": proc.stderr.strip(),
                }, indent=2, ensure_ascii=False))
            else:
                print(proc.stderr or proc.stdout, file=sys.stderr)
            return proc.returncode or 1
        if ns.json:
            print(json.dumps({"status": "APPLIED", "client": "claude", "applied": True, "stdout": proc.stdout.strip()}, indent=2, ensure_ascii=False))
        else:
            print(f"Applied Claude Code MCP config: {claude_cfg['command_line']}")
        return 0

    if ns.target:
        target_path = Path(ns.target).expanduser().resolve()
    elif ns.client == "cursor":
        target_path = (repo / ".cursor" / "mcp.json") if ns.scope == "project" else (Path.home() / ".cursor" / "mcp.json")
    elif ns.client == "antigravity":
        target_path = Path.home() / ".gemini" / "antigravity" / "mcp_config.json"
    else:
        target_path = Path.home() / ".codex" / "config.toml"

    existing_text: str | None = None
    if target_path.exists():
        if not target_path.is_file():
            msg = f"Target exists and is not a file: {target_path}"
            if ns.json:
                print(json.dumps({"status": "ERROR", "message": msg}, indent=2, ensure_ascii=False))
            else:
                print(f"sim-ys mcp install: {msg}", file=sys.stderr)
            return 2
        existing_text = target_path.read_text(encoding="utf-8")

    try:
        if ns.client in ("cursor", "antigravity"):
            entry = configs[ns.client]["json"]["mcpServers"]["sim-ys"]
            new_text, action = _merge_json_mcp_config(existing_text, entry)
        else:
            new_text, action = _merge_codex_toml(existing_text, str(configs["codex"]["toml"]))
    except (ValueError, json.JSONDecodeError) as exc:
        msg = f"Refusing to overwrite malformed config at {target_path}: {exc}"
        if ns.json:
            print(json.dumps({"status": "ERROR", "target": str(target_path), "message": msg}, indent=2, ensure_ascii=False))
        else:
            print(f"sim-ys mcp install: {msg}", file=sys.stderr)
        return 2

    if do_apply:
        _atomic_write_text(target_path, new_text)

    status = "APPLIED" if do_apply else "DRY_RUN"
    result = {
        "status": status,
        "client": ns.client,
        "action": action,
        "applied": do_apply,
        "target": str(target_path),
        "preview": new_text,
    }
    if ns.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        prefix = f"[{status}] ({action}) {target_path}"
        print(prefix)
        print(new_text.rstrip())
        if not do_apply:
            print(f"\nNo files modified. Re-run with `--apply` to write {target_path}.")
    return 0


def dispatch_mcp(args: list[str]) -> int:
    if not args:
        from .mcp_server import main as serve

        return int(serve() or 0)
    sub = args[0]
    if sub in ("-h", "--help", "help"):
        print(MCP_USAGE.strip())
        return 0
    rest = args[1:]
    if sub == "doctor":
        return _cmd_doctor(rest)
    if sub == "config":
        return _cmd_config(rest)
    if sub == "install":
        return _cmd_install(rest)
    print(f"sim-ys mcp: unknown subcommand {sub!r}\n\n{MCP_USAGE.strip()}", file=sys.stderr)
    return 2
