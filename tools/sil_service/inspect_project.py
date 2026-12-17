"""Read-only System SIL project discovery and declared observation limits."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "tools" / "system_sil" / "project.py"
MODELS = ("buck", "pfc_dab", "li_tppfc")
MAX_ITEMS = 24


def observation_contract(model=None):
    """Return declared model and trace coverage. Missing records are never execution proof."""
    if model not in (None, *MODELS):
        raise ValueError("unsupported model " + str(model))
    common = {
        "source_analysis": "SUPPORTED",
        "host_build": "UNKNOWN",
        "hardware": "NOT_PERFORMED",
        "limits": ["Host evidence does not establish board timing or protection behavior."],
    }
    records = {
        "buck": {
            "model": "Buck switching model",
            "trace": "task and controller records are case-dependent",
            "event_order": "input, system, control, PWM",
            "pwm_pin_waveform": "AVAILABLE",
        },
        "pfc_dab": {
            "model": "PFC plus DAB averaged model",
            "trace": "system/frame/events are recorded; PFC/DAB variable rows are sparse",
            "event_order": "feedback, input, frame, system, PFC, DAB",
            "pwm_pin_waveform": "NOT_MODELED",
        },
        "li_tppfc": {
            "model": "LI host adapter",
            "trace": "native sparse windows only",
            "event_order": "NOT_FULLY_OBSERVED",
            "pwm_pin_waveform": "NOT_MODELED",
        },
    }
    chosen = records if model is None else {model: records[model]}
    return {"schema": "sim_ys.system_sil.capabilities.v1", "models": chosen, **common}


def capabilities(model=None):
    """Public R19 name for the declared System SIL capability contract."""
    return observation_contract(model)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _firmware_root(project):
    config = project / "project.json"
    if not config.is_file():
        return project, None
    data = _read(config)
    firmware = Path(data.get("firmware", ""))
    root = firmware if firmware.is_absolute() else (project / firmware)
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("configured firmware directory missing")
    return root, data


def _run(args, output):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    completed = subprocess.run(
        [sys.executable, str(PROJECT), *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=45
    )
    if completed.returncode not in (0, 2):
        raise RuntimeError((completed.stderr or completed.stdout).strip()[:800])
    path = output / "intake_status.json"
    if not path.is_file():
        raise RuntimeError("System SIL did not produce intake status")
    return _read(path), completed.returncode


def _location(issue):
    location = issue.get("location", {})
    answer = {
        "id": issue.get("id"),
        "evidence": issue.get("evidence", "UNKNOWN"),
        "blocking": bool(issue.get("blocking")),
        "summary": issue.get("summary", "")[:260],
        "action": issue.get("action", "")[:260],
    }
    if location:
        answer["location"] = {key: location[key] for key in ("path", "line", "field") if key in location}
    return answer


def inspect_project(project_dir, database=None, model=None, audit=False):
    """Inspect a firmware project through the existing read-only System SIL entrypoint."""
    project = Path(project_dir).expanduser().resolve()
    if not project.is_dir() or project.is_symlink():
        raise ValueError("project_dir must be a real directory")
    if model not in (None, *MODELS):
        raise ValueError("unsupported model " + str(model))
    firmware, config = _firmware_root(project)
    saved_scan = _read(project / "scan.json") if (project / "scan.json").is_file() else {}
    effective_model = model or (config or {}).get("model")
    effective_database = database or saved_scan.get("database")
    if database is not None and (not isinstance(database, str) or not database or Path(database).is_absolute()):
        raise ValueError("database must be a non-empty project-relative path")
    with TemporaryDirectory(prefix="sim_ys_inspect_") as temp:
        out = Path(temp) / "intake"
        args = ["init", str(firmware), "--out", str(out)]
        if effective_database:
            args += ["--database", effective_database]
        if effective_model:
            args += ["--model", effective_model]
        status, code = _run(args, out)
        scan = _read(out / "scan.json")
        analysis = None
        if audit and effective_database:
            audit_out = Path(temp) / "audit"
            audit_status, _ = _run(
                ["analyze", str(firmware), "--database", effective_database, "--out", str(audit_out)], audit_out
            )
            analysis = {
                "status": audit_status["status"],
                "evidence": audit_status.get("evidence", {}).get("target_preprocess", {}),
                "issues": [_location(i) for i in audit_status.get("issues", [])[:MAX_ITEMS]],
            }
    obj = status.get("object", {})
    issues = [_location(issue) for issue in status.get("issues", [])[:MAX_ITEMS]]
    result = {
        "schema": "sim_ys.system_sil.project_inspection.v1",
        "status": status.get("status", "BLOCKED"),
        "project": str(project),
        "firmware": str(firmware),
        "configured_model": config.get("model") if config else None,
        "requested_model": model,
        "target": {
            "database": effective_database or obj.get("database"),
            "analysis": "REQUESTED" if audit else "NOT_REQUESTED",
        },
        "source_candidates": [
            {
                "name": item["name"],
                "file": item["file"],
                "line": item["line"],
                "roles": item.get("roles", []),
                "evidence": "SOURCE_CANDIDATE",
            }
            for item in scan.get("functions", [])[:MAX_ITEMS]
        ],
        "configuration_warnings": list((config or {}).get("review", []))[:MAX_ITEMS],
        "issues": issues,
        "capabilities": observation_contract(effective_model),
        "limits": [
            "Source candidates are not proof of target reachability.",
            "No firmware command, link, simulation, flash, or hardware operation was run.",
            "Target preprocessing is only performed when audit=true and database is selected.",
        ],
        "toolchain": {
            "python": sys.version.split()[0],
            "gcc": bool(shutil.which(os.environ.get("CC", "cc"))),
            "pycparser": _module_available("pycparser"),
        },
    }
    if analysis is not None:
        result["target_analysis"] = analysis
    while len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) > 6144:
        if len(result["issues"]) > 4:
            result["issues"].pop()
        elif len(result["source_candidates"]) > 4:
            result["source_candidates"].pop()
        elif result["configuration_warnings"]:
            result["configuration_warnings"].pop()
        else:
            result["limits"] = [
                "Result bounded to 6 KiB. Use a selected source location or target analysis for detail."
            ]
            break
        result["truncated"] = True
    return result


def _module_available(name):
    try:
        __import__(name)
        return True
    except ImportError:
        return False
