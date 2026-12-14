"""Durable local run records. A stored verdict concerns its captured inputs only."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .inspect_project import ROOT
from .inspect_project import PROJECT as PROJECT
from .prerequisites import MODEL_INPUTS, core_library

ID = re.compile(r"sil_[0-9a-f]{32}")
SCHEMA = "sim_ys.sil.run.v1"


def now():
    return datetime.now(timezone.utc).isoformat()


def store():
    return Path(os.environ.get("SIM_YS_RUN_ROOT", ROOT / "work/system-sil-runs")).expanduser().resolve()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, document):
    tmp = path.with_name("." + uuid4().hex)
    tmp.write_text(json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf8")
    tmp.replace(path)


def digest(path):
    stat = path.stat()
    return _hash(path, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


@lru_cache(maxsize=4096)
def _hash(path, *identity):
    with path.open("rb") as f:
        h = sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def locate(run_id):
    if not isinstance(run_id, str) or not ID.fullmatch(run_id):
        raise ValueError("invalid System SIL run_id")
    job = store() / run_id
    folder = job / "output"
    if job.resolve() != job or folder.resolve() != folder:
        raise ValueError("linked run directory")
    return job, folder


def model_files(model):
    selected = list(MODEL_INPUTS.get(model, ()))
    if model == "buck":
        selected.append(core_library(os.environ))
    return {
        p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else p.name: digest(p)
        for p in selected
        if p.is_file()
    }


def summarize(folder, config, run_id, snapshot):
    doc = read(folder / "results.json")
    build = read(folder / "build.json")
    cases = read(config / "cases.json")
    if (
        doc["build"] != build
        or doc["suite_sha256"] != digest(config / "cases.json")
        or build["project_sha256"] != digest(config / "project.json")
        or set(cases) != set(doc["results"])
    ):
        raise ValueError("run receipt and inputs disagree")
    if (folder / "analysis.json").exists() and read(folder / "analysis.json")["binary_sha256"] != build[
        "binary_sha256"
    ]:
        raise ValueError("analysis belongs to another binary")
    for name in ("cases.json", "project.json"):
        (folder / name).write_bytes((config / name).read_bytes())
    cfg = read(config / "project.json")
    cfg.pop("firmware")
    assertion_keys = {"path", "checks", "holds", "responses", "event_checks"}
    rules = {k: {a: v for a, v in c.items() if a in assertion_keys} for k, c in cases.items()}
    stimuli = {k: {a: v for a, v in c.items() if a not in assertion_keys | {"title"}} for k, c in cases.items()}
    assertions = {k: cfg.pop(k) for k in ("edges", "forbid") if k in cfg}
    cfg.pop("names", None)
    files = {
        p.relative_to(folder).as_posix(): digest(p)
        for p in folder.rglob("*")
        if p.is_file() and not p.is_symlink()
    }
    traces = {}
    summaries = []
    first = None
    for case_id, r in doc["results"].items():
        if not case_id.isidentifier():
            raise ValueError("invalid case id")
        if "trace_sha256" in r:
            name = case_id + "/trace.csv"
            if digest(folder / name) != r["trace_sha256"]:
                raise ValueError("trace changed during run")
            files[name] = traces[case_id] = r["trace_sha256"]
        event = r.get("first_deviation")
        if first is None and r["status"] == "FAIL":
            first = {
                "case_id": case_id,
                "reason": (event or {}).get("reason", str(r["errors"][:1]))[:320],
                "csv_line": event and event["csv_line"],
                "ns": event and int(event["ns"]),
            }
        risk = r.get("event_evidence", [])
        summaries.append(
            {
                "case_id": case_id,
                "status": r["status"],
                "states": r["states"][:24],
                "state_count": len(r["states"]),
                "risk_checks": len(risk),
                "risk_failures": sum(x["status"] == "FAIL" for x in risk),
                "risk_not_observed": sum(x["status"] == "NOT_OBSERVED" for x in risk),
                "first_violation_seq": event["csv_line"] - 1 if event else None,
                "reason": str(r["errors"][0])[:180] if r["errors"] else None,
            }
        )
    has_risks = any(row["risk_checks"] for row in summaries)
    if has_risks and not (folder / "risk_evidence.json").is_file():
        raise IntegrityError("Risk evidence artifact is missing.")
    if (folder / "risk_evidence.json").is_file():
        proof = read(folder / "risk_evidence.json")
        if (
            proof["binary_sha256"] != build["binary_sha256"]
            or proof["suite_sha256"] != doc["suite_sha256"]
            or proof["traces"] != {k: traces[k] for k in proof["cases"]}
            or proof["cases"]
            != {k: r["event_evidence"] for k, r in doc["results"].items() if r.get("event_evidence")}
        ):
            raise ValueError("inconsistent risk evidence")
    states = {r["status"] for r in summaries}
    status = "BLOCKED" if "BLOCKED" in states else "FAIL" if "FAIL" in states else "PASS"
    model_hash = fingerprint(snapshot["model"])
    fw_hash = fingerprint(snapshot["source"])
    build_hash = fingerprint(
        [build[k] for k in ("compiler", "effective_units", "target", "adapter_sha256", "generated")]
    )
    experiment = fingerprint([model_hash, fw_hash, build_hash, cfg, stimuli])
    identity = {
        "experiment_id": experiment,
        "firmware_hash": fw_hash,
        "model_hash": model_hash,
        "build_hash": build_hash,
        "binary_hash": build["binary_sha256"],
        "case_hash": doc["suite_sha256"],
        "assertion_hash": fingerprint([assertions, rules]),
        "project_hash": build["project_sha256"],
    }
    declared = set(map(tuple, assertions.get("edges", [])))
    missed = declared - set(map(tuple, doc["observed"]))
    if missed != set(map(tuple, doc["missed"])):
        raise IntegrityError("Coverage differs from the declared transitions.")
    coverage = "UNKNOWN" if not declared else "PARTIAL" if missed or status == "BLOCKED" else "COMPLETE"
    partial = status == "BLOCKED" or any(row["risk_not_observed"] for row in summaries)
    missing_rules = any(not any(r.values()) for r in rules.values()) and not assertions.get("forbid")
    return {
        "run_id": run_id,
        "schema": SCHEMA,
        "status": status,
        "model": doc["model"],
        "identity": identity,
        "execution": "COMPLETED" if status != "BLOCKED" else "INCOMPLETE",
        "build": "PASS",
        "assertions": "FAIL"
        if "FAIL" in states
        else "INCONCLUSIVE"
        if status == "BLOCKED" or missing_rules
        else "PASS",
        "audit": "COMPLETED" if "analysis.json" in files else "NOT_RUN",
        "hardware": "NOT_PERFORMED",
        "coverage": coverage,
        "evidence": "PARTIAL" if partial or missing_rules else "COMPLETE",
        "declared_edges": len(declared) or None,
        "covered_edges": len(declared) - len(missed) if declared else None,
        "uncovered_transitions": sorted(map(list, missed))[:32],
        "transitions_truncated": len(missed) > 32,
        "missed_edges": len(doc["missed"]),
        "first_failure": first,
        "cases": summaries,
        "case_count": len(summaries),
        "report": "report.html",
        "files": files,
        "observation": doc.get("observation"),
        "trace_hashes": traces,
    }


class IntegrityError(ValueError):
    pass


def verified(run_id):
    job, folder = locate(run_id)
    if not (job / "run.json").is_file() or (job / "run.json").is_symlink():
        raise IntegrityError("unknown run")
    state = read(job / "run.json")
    if state["run_id"] != job.name:
        raise IntegrityError("run identity mismatch")
    if "records" not in state:
        return folder, state
    if run_id not in state.get("records", {}):
        raise ValueError("unknown run variant")
    path = folder / "record.json"
    if not path.is_file() or path.is_symlink() or digest(path) != state["records"][run_id]:
        raise IntegrityError("record missing or changed")
    record = read(path)
    if record["run_id"] != run_id:
        raise IntegrityError("record does not belong to run")
    for name, sha in record["files"].items():
        item = folder / name
        if (
            not item.resolve().is_relative_to(folder)
            or item.resolve() != item
            or not item.is_file()
            or digest(item) != sha
        ):
            raise IntegrityError("artifact missing or changed: " + name)
    return folder, record
