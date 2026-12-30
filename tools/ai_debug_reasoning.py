"""Build bounded engineering evidence bundles for an external theory model."""

from __future__ import annotations

import csv
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import numpy as np

from tools.analyze_wfs import analyze_wfs
from tools.diagnose_run import _csv_fra_metrics
from tools.physics_eye import analyze_wfs_physics


PROTOCOL = "sim_ys.ai_debug_reasoning.v1"


def _fact(identifier: str, status: str, kind: str, value: Any, *, unit: str | None = None,
          source: str, derived_from: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": identifier,
        "status": status,
        "kind": kind,
        "value": value,
        "unit": unit,
        "source": source,
        "derived_from": derived_from or [],
    }


def _local_record(identifier: str, kind: str, path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    return {
        "id": identifier,
        "kind": kind,
        "path": str(path),
        "sha256": sha256(raw).hexdigest(),
        "bytes": len(raw),
        "content_included": False,
    }


def _csv_observations(path: Path, add, uncertainties: list[str]) -> None:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows or not rows[0]:
        uncertainties.append(f"{path.name}: CSV has no data rows.")
        return
    columns = list(rows[0])
    numeric: dict[str, np.ndarray] = {}
    for column in columns:
        try:
            values = np.asarray([float(row[column]) for row in rows], dtype=float)
        except (KeyError, TypeError, ValueError):
            continue
        if np.isfinite(values).all():
            numeric[column] = values
            add("OBSERVED", "csv_metric", {"column": column, "min": float(values.min()),
                                               "max": float(values.max()), "final": float(values[-1])},
                source=f"csv:{path.name}")
    time_column = next((name for name in numeric if name.lower() in {"time_s", "time", "t_s"}), None)
    if time_column is None:
        uncertainties.append(f"{path.name}: CSV has no recognized time column or time unit.")
    elif numeric[time_column].size > 1 and np.any(np.diff(numeric[time_column]) < 0):
        uncertainties.append(f"{path.name}: recognized time column is not nondecreasing.")
    if not numeric:
        uncertainties.append(f"{path.name}: CSV has no finite numeric columns.")
    try:
        fra = _csv_fra_metrics(path)
    except (KeyError, ValueError):
        return
    for key, value in fra.items():
        if value is not None:
            add("INFERRED", "fra_metric", {key: value}, source=f"diagnose_run:{path.name}")


def collect_observations(
    problem: str,
    *,
    waveform: str | Path | None = None,
    image_observations: Any = None,
    source_paths: tuple[str | Path, ...] = (),
    log_paths: tuple[str | Path, ...] = (),
    inspected_evidence: Any = None,
) -> dict[str, Any]:
    """Collect local evidence without including local source or log content in theory payloads."""
    if not isinstance(problem, str) or not problem.strip():
        raise ValueError("problem must be nonempty text")
    evidence: list[dict[str, Any]] = []
    local_evidence: list[dict[str, Any]] = []
    uncertainties: list[str] = []

    def add(status: str, kind: str, value: Any, *, unit: str | None = None,
            source: str, derived_from: list[str] | None = None) -> str:
        identifier = f"E{len(evidence) + 1:03d}"
        evidence.append(_fact(identifier, status, kind, value, unit=unit, source=source,
                              derived_from=derived_from))
        return identifier

    if image_observations is not None:
        items = image_observations if isinstance(image_observations, list) else [image_observations]
        for item in items:
            if isinstance(item, (str, dict)):
                add("OBSERVED", "caller_image_observation", item, source="caller")
            else:
                uncertainties.append("An image observation was ignored because it was not text or an object.")
    else:
        uncertainties.append("No caller-supplied image observation is available.")

    if waveform is not None:
        path = Path(waveform)
        if not path.is_file():
            raise ValueError(f"waveform does not exist: {path}")
        suffix = path.suffix.lower()
        if suffix == ".wfs":
            analysis = analyze_wfs(path)
            add("OBSERVED", "waveform_time_range", {
                "start_s": analysis["time_start_s"], "stop_s": analysis["time_stop_s"],
                "channel_count": analysis["channel_count"],
            }, unit="s", source=f"analyze_wfs:{path.name}")
            metric_ids: list[str] = []
            for channel, metrics in analysis["channels"].items():
                unit = metrics.get("unit") or None
                if unit is None:
                    uncertainties.append(f"{path.name}:{channel} has no unit metadata.")
                metric_ids.append(add("OBSERVED", "waveform_channel", {
                    "channel": channel,
                    "window_mean": metrics["window_mean"], "window_p2p": metrics["window_p2p"],
                    "final": metrics["final"],
                }, unit=unit, source=f"analyze_wfs:{path.name}"))
            for gate in analysis["gate_pairs"]:
                add("OBSERVED", "gate_pair", gate, source=f"analyze_wfs:{path.name}")
            if analysis["solver_health"]:
                add("OBSERVED", "solver_health", analysis["solver_health"], source=f"analyze_wfs:{path.name}")
            try:
                physics = analyze_wfs_physics(path)
            except (KeyError, ValueError, OSError):
                uncertainties.append(f"{path.name}: physics-eye inference was unavailable.")
            else:
                add("INFERRED", "physics_eye", physics, source=f"physics_eye:{path.name}",
                    derived_from=metric_ids)
        elif suffix == ".csv":
            _csv_observations(path, add, uncertainties)
        else:
            raise ValueError("waveform must be a .wfs or .csv file")
    else:
        uncertainties.append("No raw waveform or CSV metrics were supplied.")

    for kind, paths in (("source", source_paths), ("log", log_paths)):
        for item in paths:
            path = Path(item)
            if not path.is_file():
                uncertainties.append(f"A supplied local {kind} file is unavailable.")
                continue
            identifier = f"L{len(local_evidence) + 1:03d}"
            local_evidence.append(_local_record(identifier, kind, path))
    if source_paths or log_paths:
        uncertainties.append("Local source and log content remains local until a user-curated excerpt is supplied.")

    if inspected_evidence is not None:
        if not isinstance(inspected_evidence, list):
            raise ValueError("inspected evidence must be a list of observations")
        records = {item["id"]: item for item in local_evidence}
        for finding in inspected_evidence:
            identifier = finding.get("file_id") if isinstance(finding, dict) else None
            record = records.get(identifier) if isinstance(identifier, str) else None
            if record is None:
                raise ValueError("each inspected observation must cite a registered source or log file ID")
            if not isinstance(finding.get("summary"), str) or not finding["summary"].strip():
                raise ValueError("each inspected observation must contain a nonempty summary")
            add("OBSERVED", f"caller_{record['kind']}_observation", finding["summary"], source=identifier)

    return {
        "protocol": PROTOCOL,
        "problem": problem,
        "evidence": evidence,
        "local_evidence": local_evidence,
        "uncertainties": uncertainties,
    }


def theory_request(observations: dict[str, Any], knowledge: Any) -> dict[str, Any]:
    """Prepare a JSON-only request for a theory model without local file contents."""
    if observations.get("protocol") != PROTOCOL or not isinstance(observations.get("evidence"), list):
        raise ValueError("observations do not match the AI debug protocol")
    if not isinstance(knowledge, (dict, list)):
        raise ValueError("knowledge inventory must be an object or list")
    return {
        "protocol": PROTOCOL,
        "task": "Evaluate alternative hypotheses without treating evidence as causal proof.",
        "instructions": [
            "Return competing hypotheses with both pro and con evidence IDs.",
            "Mark every causal-chain node as inferred and cite its supporting evidence IDs.",
            "State uncertainties, one discriminating test, a repair direction, and a falsifier for each hypothesis.",
            "Do not request or assume local source or log content that is absent from this bundle.",
        ],
        "problem": observations["problem"],
        "evidence": observations["evidence"],
        "uncertainties": observations["uncertainties"],
        "knowledge_inventory": knowledge,
        "response_contract": {
            "hypotheses": [{
                "id": "H1", "claim": "string", "evidence_for": ["E001"],
                "evidence_against": ["E002"],
                "causal_chain": [{"id": "C1", "status": "INFERRED", "statement": "string", "supports": ["E001"]}],
                "uncertainties": ["string"],
                "discriminating_test": {"description": "string", "evidence_ids": ["E001"]},
                "repair_direction": "string", "falsifier": "string",
            }],
        },
    }


def validate_hypotheses(response: dict[str, Any], observations: dict[str, Any]) -> dict[str, Any]:
    """Validate hypothesis cross-references and preserve causal claims as inferences."""
    errors: list[str] = []
    facts = observations.get("evidence", [])
    fact_ids = {fact["id"] for fact in facts if isinstance(fact, dict)
                and isinstance(fact.get("id"), str)}

    def known_ids(values):
        return isinstance(values, list) and all(
            isinstance(value, str) and value in fact_ids for value in values
        )

    hypotheses = response.get("hypotheses") if isinstance(response, dict) else None
    if not isinstance(hypotheses, list) or not hypotheses:
        return {"valid": False, "errors": ["response requires a nonempty hypotheses list"], "hypotheses": []}
    identifiers: set[str] = set()
    validated: list[dict[str, Any]] = []
    for item in hypotheses:
        if not isinstance(item, dict):
            errors.append("hypothesis must be an object")
            continue
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in identifiers:
            errors.append("hypothesis IDs must be unique nonempty strings")
            continue
        identifiers.add(identifier)
        for field in ("claim", "repair_direction", "falsifier"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                errors.append(f"{identifier}.{field} must be nonempty text")
        pro = item.get("evidence_for")
        con = item.get("evidence_against")
        if not isinstance(pro, list) or not isinstance(con, list):
            errors.append(f"{identifier} requires evidence_for and evidence_against lists")
        elif not known_ids(pro) or not known_ids(con):
            errors.append(f"{identifier} references unknown evidence")
        elif set(pro) & set(con):
            errors.append(f"{identifier} reuses evidence as both pro and con")
        if not isinstance(item.get("uncertainties"), list) or not item["uncertainties"]:
            errors.append(f"{identifier} requires uncertainties")
        test = item.get("discriminating_test")
        if not isinstance(test, dict) or not isinstance(test.get("description"), str) or not test["description"].strip():
            errors.append(f"{identifier} requires a discriminating test description")
        elif not known_ids(test.get("evidence_ids")):
            errors.append(f"{identifier} discriminating test references unknown evidence")
        chain = item.get("causal_chain")
        if not isinstance(chain, list) or not chain:
            errors.append(f"{identifier} requires a causal chain")
        else:
            for node in chain:
                if not isinstance(node, dict) or node.get("status") != "INFERRED":
                    errors.append(f"{identifier} causal nodes must be inferred objects, not evidence aliases")
                    continue
                if not isinstance(node.get("statement"), str) or not node["statement"].strip():
                    errors.append(f"{identifier} causal node requires a statement")
                if not known_ids(node.get("supports")):
                    errors.append(f"{identifier} causal node references unknown evidence")
        validated.append(item)
    return {"valid": not errors, "errors": errors, "hypotheses": validated}
