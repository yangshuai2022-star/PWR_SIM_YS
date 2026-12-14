"""Resolve locally registered workspaces and freeze the approved Host inputs."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

from .jobs import Failure
from .records import PROJECT, digest, fingerprint, model_files, read, save, store

IGNORE = {".git", ".venv", "__pycache__", "node_modules", ".svn"}


def registry():
    data = json.loads(os.getenv("SIM_YS_WORKSPACES", "{}"))
    if not isinstance(data, dict) or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", k) for k in data):
        raise Failure("INVALID_REGISTRY", "Check local SIM_YS_WORKSPACES.")
    return data


def directory(raw):
    path = Path(raw).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise Failure("WORKSPACE_CHANGED", "Register an absolute directory.", blocked=True)
    # macOS exposes /tmp and /var through fixed system aliases.
    if sys.platform == "darwin" and path.parts[1:2] in (("tmp",), ("var",)):
        path = Path("/private").joinpath(*path.parts[1:])
    if not path.is_dir() or path.resolve() != path or path.is_symlink():
        raise Failure("WORKSPACE_CHANGED", "Register a real directory.", blocked=True)
    return path.resolve()


def workspace(alias):
    spec = registry().get(alias)
    if not spec:
        raise Failure("UNREGISTERED", "Register the alias locally using SIM_YS_WORKSPACES.", blocked=True)
    root = directory(spec["root"])
    config = directory(spec["config"]) if spec.get("config") else None
    if store().is_relative_to(root) or (config and store().is_relative_to(config)):
        raise Failure("OUTPUT_SCOPE", "Set SIM_YS_RUN_ROOT outside inputs.", blocked=True)
    if not config and any((root / name).exists() for name in ("project.json", "scan.json")):
        raise Failure(
            "CONFIG_SCOPE", "Register the firmware root and reviewed config separately.", blocked=True
        )
    if config:
        for name in ("project.json", "scan.json", "cases.json"):
            if (config / name).is_symlink():
                raise Failure("LINKED_INPUT", "Linked configuration is not permitted.")
        if (config / read(config / "project.json")["firmware"]).resolve() != root:
            raise Failure("WRONG_PROJECT", "Config firmware differs from registered root.")
    return dict(
        spec,
        root=root,
        config=config,
        alias=alias,
        scope=fingerprint([alias, str(root), str(config), os.getenv("SIM_YS_CALLER", "local")]),
    )


def tree(root):
    files = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(set(dirs) - IGNORE)
        for name in dirs + sorted(names):
            path = Path(base) / name
            if path.is_symlink():
                raise Failure("LINKED_INPUT", "Use a workspace without linked inputs.", blocked=True)
            if name in dirs:
                continue
            if (
                path.suffix.lower() in {".c", ".h", ".cla", ".hpp", ".cc", ".cpp", ".inc", ".inl"}
                or name == "compile_commands.json"
            ):
                files[path.relative_to(root).as_posix()] = digest(path)
    return files


def manifest(ws):
    root, cfg = ws["root"], ws["config"]
    data = {"source": tree(root), "scope": ws["scope"]}
    if cfg:
        project = read(cfg / "project.json")
        extras = {}
        for name in ["project.json", "cases.json", "scan.json", project.get("adapter")]:
            if not name:
                continue
            path = cfg / name
            if not path.resolve().is_relative_to(cfg) or path.resolve() != path or Path(name).is_absolute():
                raise Failure("CONFIG_SCOPE", "Invalid local config reference.")
            if path.is_file():
                extras[name] = digest(path)
        data.update(config=extras, model=model_files(project.get("model")))
    return data


def database(ws):
    cfg = ws["config"]
    if cfg and (cfg / "scan.json").is_file():
        return read(cfg / "scan.json").get("database")
    return ws.get("database")


def project_id(ws, target):
    return "prj_" + fingerprint([ws["scope"], target])


def resolve_project(project):
    for alias in registry():
        try:
            ws = workspace(alias)
        except (Failure, OSError, KeyError, ValueError):
            continue
        for db in [
            database(ws),
            None,
            *[p.relative_to(ws["root"]).as_posix() for p in ws["root"].rglob("compile_commands.json")],
        ]:
            if project_id(ws, db) == project:
                return ws, db
    raise Failure("UNKNOWN_PROJECT", "Inspect the registered workspace again.", blocked=True)


def compiler():
    cc = shutil.which(os.getenv("CC", "cc"))
    if not cc:
        raise Failure("NO_COMPILER", "Configure a trusted GNU GCC executable in CC.", blocked=True)
    return {
        "cc": digest(Path(cc).resolve()),
        "python": sys.version,
        "runtime": {
            p.name: digest(p)
            for p in sorted(
                [
                    *PROJECT.parent.glob("project*.py"),
                    PROJECT.parent / "run_life.py",
                    PROJECT.parent / "run_ode.py",
                ]
            )
        },
    }


def freeze(ws, snapshot, dest):
    root, config = ws["root"], ws["config"]
    for parent, kind, child in [(root, "source", "firmware"), (config, "config", "config")]:
        for name, sha in snapshot[kind].items():
            src = parent / name
            path = dest / child / name
            if not path.resolve().is_relative_to(dest / child) or not src.resolve().is_relative_to(parent):
                raise Failure("INPUT_SCOPE", "Input path changed.")
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, path)
            if digest(path) != sha:
                raise Failure("STALE_PLAN", "Inputs changed while freezing.", blocked=True)
    cfg = read(dest / "config/project.json")
    cfg["firmware"] = "../firmware"
    save(dest / "config/project.json", cfg)
    return dest / "config"


def frozen_hash(dest):
    if any(p.is_symlink() for sub in ("config", "firmware") for p in [dest / sub, *(dest / sub).rglob("*")]):
        raise Failure("LINKED_INPUT", "Frozen inputs contain a link.")
    return fingerprint(
        {
            p.relative_to(dest).as_posix(): digest(p)
            for sub in ("config", "firmware")
            for p in sorted((dest / sub).rglob("*"))
            if p.is_file()
        }
    )
