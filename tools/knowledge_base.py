#!/usr/bin/env python3
"""S10: Personal Engineering Knowledge & Executable Regression Case Store.

Stores structured power-electronics failure cases, root-cause chains, eliminated
hypotheses, fixes, and executable replay specs locally under knowledge_base/.
Schema: sim_ys.knowledge_case.v1
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_KB_DIR = ROOT / "knowledge_base"
SCHEMA = "sim_ys.knowledge_case.v1"
INDEX_SCHEMA = "sim_ys.knowledge_index.v1"


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", text.strip().lower()).strip("_")
    return cleaned or "case"


def _tokenize(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9_]+", text.lower()) if len(tok) >= 2}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _index_path(kb_dir: Path) -> Path:
    return kb_dir / "index.json"


def _load_index(kb_dir: Path) -> dict[str, Any]:
    path = _index_path(kb_dir)
    if not path.is_file():
        return {"schema": INDEX_SCHEMA, "cases": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_index(kb_dir: Path, idx: dict[str, Any]) -> None:
    kb_dir.mkdir(parents=True, exist_ok=True)
    idx["schema"] = INDEX_SCHEMA
    idx["updated_at"] = _now_iso()
    idx["cases"] = sorted(idx.get("cases", []), key=lambda c: (c.get("domain", ""), c.get("case_id", "")))
    tmp = _index_path(kb_dir).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(idx, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(_index_path(kb_dir))


def rebuild_index(kb_dir: Path | str = DEFAULT_KB_DIR) -> dict[str, Any]:
    kb_path = Path(kb_dir).resolve()
    entries: list[dict[str, Any]] = []
    cases_root = kb_path / "cases"
    if cases_root.is_dir():
        for f in sorted(cases_root.rglob("*.json")):
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if doc.get("schema") != SCHEMA:
                continue
            rel = f.relative_to(kb_path).as_posix()
            entries.append({
                "case_id": doc["case_id"],
                "domain": doc.get("domain", "general"),
                "title": doc.get("title", doc["case_id"]),
                "topology": doc.get("topology", ""),
                "tags": doc.get("tags", []),
                "evidence_grade": doc.get("evidence_grade", "UNKNOWN"),
                "path": rel,
                "sha256": hashlib.sha256(f.read_bytes()).hexdigest()[:16],
            })
    idx = {"schema": INDEX_SCHEMA, "cases": entries}
    _save_index(kb_path, idx)
    return idx


def add_case(case_doc: dict[str, Any], *, kb_dir: Path | str = DEFAULT_KB_DIR) -> dict[str, Any]:
    """Validate and persist a knowledge case into knowledge_base/cases/<domain>/<case_id>.json."""
    kb_path = Path(kb_dir).resolve()
    domain = _slug(str(case_doc.get("domain") or "general"))
    case_id = _slug(str(case_doc.get("case_id") or case_doc.get("title") or "case"))
    if not case_doc.get("title") or not case_doc.get("problem"):
        raise ValueError("Knowledge case requires non-empty 'title' and 'problem'")
    record: dict[str, Any] = {
        "schema": SCHEMA,
        "case_id": case_id,
        "domain": domain,
        "title": str(case_doc["title"]),
        "topology": str(case_doc.get("topology") or ""),
        "tags": [str(t) for t in case_doc.get("tags", [])],
        "problem": str(case_doc["problem"]),
        "project_ref": str(case_doc.get("project_ref") or ""),
        "hardware_params": dict(case_doc.get("hardware_params") or {}),
        "failure_signature": dict(case_doc.get("failure_signature") or {}),
        "fault_chain": list(case_doc.get("fault_chain") or []),
        "eliminated_hypotheses": list(case_doc.get("eliminated_hypotheses") or []),
        "root_cause": str(case_doc.get("root_cause") or "UNKNOWN"),
        "fix_summary": str(case_doc.get("fix_summary") or ""),
        "replay": dict(case_doc.get("replay") or {}),
        "evidence_grade": str(case_doc.get("evidence_grade") or "INFERRED"),
        "unverified_scope": list(case_doc.get("unverified_scope") or [
            "Software/model evidence only; hardware bench validation required before release."
        ]),
        "recorded_at": str(case_doc.get("recorded_at") or _now_iso()),
    }
    if record["evidence_grade"] not in ("VERIFIED", "INFERRED", "UNKNOWN"):
        raise ValueError("evidence_grade must be VERIFIED, INFERRED, or UNKNOWN")
    out_dir = kb_path / "cases" / domain
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{case_id}.json"
    tmp = out_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out_file)
    rebuild_index(kb_path)
    return {"case": record, "path": str(out_file)}


def get_case(case_id: str, *, kb_dir: Path | str = DEFAULT_KB_DIR) -> dict[str, Any]:
    kb_path = Path(kb_dir).resolve()
    idx = _load_index(kb_path)
    if not idx.get("cases"):
        idx = rebuild_index(kb_path)
    for entry in idx.get("cases", []):
        if entry.get("case_id") == case_id:
            return json.loads((kb_path / entry["path"]).read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Knowledge case not found: {case_id}")


def search_cases(
    query: str = "",
    *,
    domain: str | None = None,
    tags: list[str] | None = None,
    limit: int = 10,
    kb_dir: Path | str = DEFAULT_KB_DIR,
) -> dict[str, Any]:
    kb_path = Path(kb_dir).resolve()
    idx = _load_index(kb_path)
    if not idx.get("cases") and (kb_path / "cases").is_dir():
        idx = rebuild_index(kb_path)
    q_tokens = _tokenize(query)
    tag_filter = {t.lower() for t in (tags or [])}
    hits: list[dict[str, Any]] = []
    for entry in idx.get("cases", []):
        if domain and entry.get("domain", "").lower() != domain.lower():
            continue
        case_path = kb_path / entry["path"]
        if not case_path.is_file():
            continue
        doc = json.loads(case_path.read_text(encoding="utf-8"))
        doc_tags = {str(t).lower() for t in doc.get("tags", [])}
        if tag_filter and not tag_filter.issubset(doc_tags):
            continue
        if q_tokens:
            blob = " ".join([
                doc.get("case_id", ""),
                doc.get("domain", ""),
                doc.get("title", ""),
                doc.get("topology", ""),
                doc.get("problem", ""),
                doc.get("root_cause", ""),
                doc.get("fix_summary", ""),
                " ".join(doc.get("tags", [])),
            ])
            b_tokens = _tokenize(blob)
            overlap = q_tokens & b_tokens
            # Substring match fallback for CJK/compact tokens
            blob_low = blob.lower()
            sub_hits = sum(1 for tok in query.lower().split() if tok and tok in blob_low)
            score = len(overlap) + 0.5 * sub_hits
            if score <= 0:
                continue
        else:
            score = 1.0
        hits.append({
            "case_id": doc["case_id"],
            "domain": doc["domain"],
            "title": doc["title"],
            "topology": doc.get("topology", ""),
            "tags": doc.get("tags", []),
            "root_cause": doc.get("root_cause", ""),
            "fix_summary": doc.get("fix_summary", ""),
            "evidence_grade": doc.get("evidence_grade", "UNKNOWN"),
            "project_ref": doc.get("project_ref", ""),
            "replay": doc.get("replay", {}),
            "score": round(score, 3),
        })
    hits.sort(key=lambda r: (-r["score"], r["case_id"]))
    return {
        "schema": "sim_ys.knowledge_search.v1",
        "kb_dir": str(kb_path),
        "query": query,
        "count": len(hits[:limit]),
        "total_indexed": len(idx.get("cases", [])),
        "results": hits[:limit],
    }


def replay_case(case_id: str, *, kb_dir: Path | str = DEFAULT_KB_DIR, dry_run: bool = False) -> dict[str, Any]:
    """Execute the stored regression replay command (strictly inside repo root)."""
    doc = get_case(case_id, kb_dir=kb_dir)
    replay = doc.get("replay") or {}
    cmd = replay.get("argv")
    if isinstance(cmd, list) and cmd:
        if dry_run:
            return {"case_id": case_id, "dry_run": True, "argv": cmd, "status": "READY"}
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180)
        return {
            "case_id": case_id,
            "argv": cmd,
            "returncode": proc.returncode,
            "status": "PASS" if proc.returncode == 0 else "FAIL",
            "stdout_tail": proc.stdout[-1500:],
            "stderr_tail": proc.stderr[-800:],
        }
    spec_rel = replay.get("netlist")
    if spec_rel:
        netlist = (ROOT / spec_rel).resolve()
        if not netlist.is_file():
            return {"case_id": case_id, "status": "MISSING_NETLIST", "netlist": str(netlist)}
        from tools.sim_daemon import SimDaemonPool
        t_stop = float(replay.get("t_stop_s", 0.004))
        overrides = replay.get("overrides") or {}
        if dry_run:
            return {"case_id": case_id, "dry_run": True, "netlist": str(netlist), "t_stop_s": t_stop, "overrides": overrides}
        with SimDaemonPool(workers=1) as pool:
            res = pool.run_cold(str(netlist), t_stop_s=t_stop, overrides=overrides)
        return {"case_id": case_id, "status": "PASS" if res.get("ok") else "FAIL", "result": res}
    return {"case_id": case_id, "status": "NO_REPLAY_SPEC"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SIM_YS personal engineering knowledge base")
    parser.add_argument("--kb-dir", type=Path, default=DEFAULT_KB_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_search = sub.add_parser("search", help="Search knowledge cases")
    p_search.add_argument("query", nargs="?", default="")
    p_search.add_argument("--domain", default=None)
    p_search.add_argument("--tag", action="append", default=[])
    p_search.add_argument("--limit", type=int, default=10)

    p_get = sub.add_parser("get", help="Show one case")
    p_get.add_argument("case_id")

    p_add = sub.add_parser("add", help="Add a case from JSON file")
    p_add.add_argument("case_json", type=Path)

    p_replay = sub.add_parser("replay", help="Replay a stored regression case")
    p_replay.add_argument("case_id")
    p_replay.add_argument("--dry-run", action="store_true")

    sub.add_parser("reindex", help="Rebuild index.json")
    args = parser.parse_args(argv)

    if args.cmd == "search":
        print(json.dumps(search_cases(args.query, domain=args.domain, tags=args.tag, limit=args.limit, kb_dir=args.kb_dir), indent=2, ensure_ascii=False))
    elif args.cmd == "get":
        print(json.dumps(get_case(args.case_id, kb_dir=args.kb_dir), indent=2, ensure_ascii=False))
    elif args.cmd == "add":
        doc = json.loads(args.case_json.read_text(encoding="utf-8"))
        print(json.dumps(add_case(doc, kb_dir=args.kb_dir), indent=2, ensure_ascii=False))
    elif args.cmd == "replay":
        res = replay_case(args.case_id, kb_dir=args.kb_dir, dry_run=args.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("status") in ("PASS", "READY") else 1
    elif args.cmd == "reindex":
        print(json.dumps(rebuild_index(args.kb_dir), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
