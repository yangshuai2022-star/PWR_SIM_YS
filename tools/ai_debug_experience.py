"""Offline, reviewed-only experience catalog validation, import, and retrieval."""

import argparse
import copy
import json
import re
from pathlib import Path

CATALOG_SCHEMA = "sim_ys.experience_catalog.v1"
CASE_SCHEMA = "sim_ys.experience_case.v1"
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.-]*|[\u3400-\u9fff]+")


def _tokens(value):
    if isinstance(value, (list, tuple, set)):
        value = " ".join(str(item) for item in value)
    return set(_TOKEN.findall(str(value).lower()))


def _read_json_or_fence(source):
    if isinstance(source, dict):
        return copy.deepcopy(source)
    path = Path(source)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    match = re.search(r"```json\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if not match:
        raise ValueError("Markdown source requires one fenced JSON object")
    return json.loads(match.group(1))


def validate_case(record):
    """Validate one reviewed-only case without modifying it or its provenance."""
    errors = []
    if not isinstance(record, dict):
        return {"status": "INVALID", "errors": ["record must be an object"]}
    required = ("schema", "id", "title", "topology", "issue_type", "waveform_signatures",
                "operating_conditions", "evidence", "provenance", "applicability")
    for key in required:
        if key not in record:
            errors.append(f"missing {key}")
    if record.get("schema") != CASE_SCHEMA:
        errors.append("unsupported case schema")
    if not isinstance(record.get("id"), str) or not _ID.fullmatch(record.get("id", "")):
        errors.append("id must match lowercase safe case-id syntax")
    for key in ("title", "topology", "issue_type"):
        if not isinstance(record.get(key), str) or not record.get(key).strip():
            errors.append(f"{key} must be a non-empty string")
    if not isinstance(record.get("waveform_signatures"), list) or not record.get("waveform_signatures"):
        errors.append("waveform_signatures must be a non-empty list")
    if not isinstance(record.get("operating_conditions"), dict) or not record.get("operating_conditions"):
        errors.append("operating_conditions must be a non-empty object")
    evidence = record.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        errors.append("evidence must be a non-empty list")
    elif any(not isinstance(item, dict) or not str(item.get("path", "")).strip() or
             not str(item.get("claim", "")).strip() for item in evidence):
        errors.append("every evidence item requires path and claim")
    provenance = record.get("provenance")
    if not isinstance(provenance, dict):
        errors.append("provenance must be an object")
    else:
        if provenance.get("human_reviewed") is not True:
            errors.append("provenance.human_reviewed must be true")
        if provenance.get("verification_status") != "VERIFIED":
            errors.append("provenance.verification_status must be VERIFIED; no auto-upgrade")
        for key in ("reviewer", "reviewed_on"):
            if not isinstance(provenance.get(key), str) or not provenance[key].strip():
                errors.append(f"provenance.{key} must be non-empty")
    applicability = record.get("applicability")
    if not isinstance(applicability, dict) or not str(applicability.get("scope", "")).strip() or \
            not str(applicability.get("limitations", "")).strip():
        errors.append("applicability requires non-empty scope and limitations")
    return {"status": "VALID" if not errors else "INVALID", "errors": errors}


def _catalog_path(root):
    return Path(root) / "index.json"


def _load_catalog(root):
    path = _catalog_path(root)
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"cannot read catalog: {exc}"]
    if not isinstance(catalog, dict) or catalog.get("schema") != CATALOG_SCHEMA or \
            not isinstance(catalog.get("cases"), list):
        return None, ["invalid catalog schema"]
    return catalog, []


def _condition_matches(case_conditions, requested):
    if not isinstance(requested, dict):
        return False
    return all(str(case_conditions.get(key)).lower() == str(value).lower()
               for key, value in requested.items())


def search_experience(root, query):
    """Retrieve deterministic reviewed cases; never infers a match or writes data."""
    if not isinstance(query, dict):
        return {"status": "INVALID_QUERY", "matches": [], "errors": ["query must be an object"]}
    catalog, errors = _load_catalog(root)
    if errors:
        return {"status": "INVALID_CATALOG", "matches": [], "errors": errors}
    terms = _tokens(query.get("keywords", query.get("text", "")))
    matches = []
    for case in catalog["cases"]:
        validity = validate_case(case)
        if validity["status"] != "VALID":
            continue
        if query.get("topology") and str(case["topology"]).lower() != str(query["topology"]).lower():
            continue
        if query.get("issue_type") and str(case["issue_type"]).lower() != str(query["issue_type"]).lower():
            continue
        signatures = {str(item).lower() for item in case["waveform_signatures"]}
        requested_signature = query.get("waveform_signature")
        if requested_signature and str(requested_signature).lower() not in signatures:
            continue
        requested_condition = query.get("operating_condition")
        if requested_condition and not _condition_matches(case["operating_conditions"], requested_condition):
            continue
        haystack = _tokens([case.get("title", ""), case.get("summary", ""), case["topology"],
                            case["issue_type"], *case.get("keywords", []), *case["waveform_signatures"]])
        if terms and not terms <= haystack:
            continue
        matched = {"keywords": sorted(terms & haystack)}
        for key in ("topology", "issue_type", "waveform_signature", "operating_condition"):
            if key in query:
                matched[key] = query[key]
        score = len(matched["keywords"]) + sum(key in query for key in
            ("topology", "issue_type", "waveform_signature", "operating_condition"))
        matches.append({"case_id": case["id"], "title": case["title"], "score": score,
                        "matched": matched, "evidence": copy.deepcopy(case["evidence"]),
                        "provenance": copy.deepcopy(case["provenance"]),
                        "applicability": copy.deepcopy(case["applicability"])})
    matches.sort(key=lambda item: (-item["score"], item["case_id"]))
    return {"status": "MATCH" if matches else "NO_MATCH", "matches": matches}


def import_case(source, root, **_unused):
    """Explicitly import one validated human-reviewed case into an existing catalog."""
    try:
        record = _read_json_or_fence(source)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"status": "INVALID", "errors": [str(exc)]}
    validity = validate_case(record)
    if validity["status"] != "VALID":
        return validity
    catalog, errors = _load_catalog(root)
    if errors:
        return {"status": "INVALID_CATALOG", "errors": errors}
    if any(item.get("id") == record["id"] for item in catalog["cases"]):
        return {"status": "ALREADY_PRESENT", "case_id": record["id"]}
    catalog["cases"].append(record)
    catalog["cases"].sort(key=lambda item: item["id"])
    path = _catalog_path(root)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    return {"status": "IMPORTED", "case_id": record["id"], "catalog": str(path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser("validate")
    validate.add_argument("source")
    importer = subparsers.add_parser("import")
    importer.add_argument("source")
    importer.add_argument("--root", required=True)
    search = subparsers.add_parser("search")
    search.add_argument("--root", required=True)
    search.add_argument("--keywords")
    search.add_argument("--topology")
    search.add_argument("--issue-type")
    search.add_argument("--waveform-signature")
    args = parser.parse_args()
    if args.command == "validate":
        try:
            result = validate_case(_read_json_or_fence(args.source))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            result = {"status": "INVALID", "errors": [str(exc)]}
    elif args.command == "import":
        result = import_case(args.source, args.root)
    else:
        query = {key: value for key, value in {"keywords": args.keywords, "topology": args.topology,
                 "issue_type": args.issue_type, "waveform_signature": args.waveform_signature}.items()
                 if value is not None}
        result = search_experience(args.root, query)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
