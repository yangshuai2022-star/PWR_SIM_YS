"""Bounded, evidence-preserving System SIL event queries."""

from __future__ import annotations

import csv
import json
import math
import re
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_DEFAULT_SIGNALS = (
    "system",
    "stage",
    "fault",
    "latched",
    "pin",
    "gate",
    "pfc_cmd",
    "dab_cmd",
    "pfc_gate",
    "dab_gate",
)
_SPARSE_EVENTS = {"pfc", "dab"}
_MARK_STRIDE = 256
_EVENT_STRIDE = 64
_CACHE_LIMIT = 4
_MAX_EVENT_KEYS = 1024


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid JSON evidence {path.name}") from exc


def _safe_child(folder: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not _ID.fullmatch(relative):
        raise ValueError("case_id must be an identifier")
    case_folder = folder / relative
    path = case_folder / "trace.csv"
    if (
        case_folder.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or path.resolve().parent != case_folder.resolve()
    ):
        raise ValueError("case trace must be a regular file directly below the run folder")
    return path


def _number(value: str, field: str):
    if field == "ns":
        if not re.fullmatch(r"[0-9]+", value):
            raise ValueError("ns must be an integer decimal string")
        return int(value)
    try:
        result = float(value)
    except ValueError as exc:
        raise ValueError(f"non-numeric trace value {field}") from exc
    if not math.isfinite(result):
        raise ValueError(f"non-finite trace value {field}")
    return int(result) if result.is_integer() else result


def _record(raw: dict[str, str], line: int, signals: tuple[str, ...]) -> dict:
    row = {"csv_line": line, "ns": _number(raw["ns"], "ns"), "event": raw["event"]}
    row.update({field: _number(raw[field], field) for field in signals})
    return row


def _risks(folder: Path, case_id: str, rule_id: str | None):
    path = folder / "risk_evidence.json"
    if path.is_symlink() or not path.is_file():
        return []
    rules = _read_json(path).get("cases", {}).get(case_id, [])
    return [rule for rule in rules if rule_id is None or rule.get("id") == rule_id]


def _event_verdict(rules, row):
    """Use the raw selected row, never a later same-timestamp state."""
    matched = [rule for rule in rules if rule.get("event") == row["event"]]
    if not matched:
        return "NOT_EVALUATED", None
    for rule in matched:
        expect = rule.get("expect", {})
        if any(not _matches(row["signals"].get(key), value) for key, value in expect.items()):
            return "FAIL", rule
    return "PASS", matched[0]


def _matches(actual, expected):
    if isinstance(expected, list) and len(expected) == 2:
        return actual is not None and expected[0] <= actual <= expected[1]
    return actual == expected


def _key(path: Path, expected_hash: str):
    if path.is_symlink():
        raise OSError("trace.csv became a symlink")
    stat = path.stat()
    return (
        str(path),
        stat.st_dev,
        stat.st_ino,
        stat.st_ctime_ns,
        stat.st_mtime_ns,
        stat.st_size,
        expected_hash,
    )


def _cells(line: bytes, header: tuple[str, ...]):
    try:
        values = next(csv.reader([line.decode("utf-8-sig").rstrip("\r\n")]))
    except (UnicodeDecodeError, csv.Error, StopIteration) as exc:
        raise ValueError("invalid CSV trace row") from exc
    if len(values) != len(header):
        raise ValueError("trace row has a different field count")
    return dict(zip(header, values))


class _TraceIndex:
    def __init__(self, path: Path, expected_hash: str, cache_key):
        self.path, self.expected_hash, self.cache_key = path, expected_hash, cache_key
        self.header = ()
        self.marks = []
        self.events = {}
        self.rows = 0

    def build(self):
        hasher = sha256()
        last_ns = None
        with self.path.open("rb") as stream:
            header_line = stream.readline()
            hasher.update(header_line)
            try:
                self.header = tuple(next(csv.reader([header_line.decode("utf-8-sig").rstrip("\r\n")])))
            except (UnicodeDecodeError, csv.Error, StopIteration) as exc:
                raise ValueError("invalid CSV trace header") from exc
            if len(self.header) != len(set(self.header)) or not {"ns", "event"}.issubset(self.header):
                raise ValueError("trace.csv requires unique ns and event columns")
            while line := stream.readline():
                offset = stream.tell() - len(line)
                hasher.update(line)
                self.rows += 1
                raw = _cells(line, self.header)
                ns = _number(raw["ns"], "ns")
                if last_ns is not None and ns < last_ns:
                    raise ValueError("trace records are out of time order at csv line " + str(self.rows + 1))
                last_ns = ns
                if (self.rows - 1) % _MARK_STRIDE == 0:
                    self.marks.append((self.rows, offset))
                event = raw["event"]
                if len(event) > 128:
                    raise ValueError("trace event name is too long")
                entry = self.events.get(event)
                if entry is None and len(self.events) >= _MAX_EVENT_KEYS:
                    continue
                count = (entry or {}).get("count", 0) + 1
                entry = self.events.setdefault(event, {"count": 0, "marks": []})
                entry["count"] = count
                if (count - 1) % _EVENT_STRIDE == 0:
                    entry["marks"].append((count, self.rows, offset))
        if hasher.hexdigest() != self.expected_hash:
            raise ValueError("trace.csv hash does not match results.json")
        if _key(self.path, self.expected_hash) != self.cache_key:
            raise ValueError("trace.csv changed while indexing")

    def _mark(self, seq: int):
        return self.marks[(seq - 1) // _MARK_STRIDE]

    def rows_range(self, start: int, stop: int, signals: tuple[str, ...]):
        start, stop = max(1, start), min(self.rows, stop)
        _, offset = self._mark(start)
        result = []
        with self.path.open("rb") as stream:
            stream.seek(offset)
            sequence = self._mark(start)[0]
            while sequence <= stop:
                line = stream.readline()
                if not line:
                    raise ValueError("trace truncated during query")
                if sequence >= start:
                    record = _record(_cells(line, self.header), sequence + 1, signals)
                    result.append(
                        {
                            "seq": sequence,
                            "csv_line": sequence + 1,
                            "t_ns": str(record.pop("ns")),
                            "event": record.pop("event"),
                            "signals": record,
                        }
                    )
                sequence += 1
        return result

    def event_seq(self, event: str, occurrence: int):
        entry = self.events.get(event)
        if entry is None:
            return self._scan_event(event, occurrence, 1, self.marks[0][1])
        if occurrence > entry["count"]:
            return None
        mark = next(mark for mark in reversed(entry["marks"]) if mark[0] <= occurrence)
        count, sequence, offset = mark
        with self.path.open("rb") as stream:
            stream.seek(offset)
            while True:
                line = stream.readline()
                if not line:
                    raise ValueError("trace truncated during event query")
                raw = _cells(line, self.header)
                if raw["event"] == event:
                    if count == occurrence:
                        return sequence
                    count += 1
                sequence += 1

    def _scan_event(self, event: str, occurrence: int, count: int, offset: int):
        sequence = 1
        with self.path.open("rb") as stream:
            stream.seek(offset)
            while line := stream.readline():
                raw = _cells(line, self.header)
                if raw["event"] == event:
                    if count == occurrence:
                        return sequence
                    count += 1
                sequence += 1
        return None


def _index(path: Path, expected_hash: str):
    try:
        cache_key = _key(path, expected_hash)
    except OSError as exc:
        raise ValueError("trace.csv is missing") from exc
    return _indexed_trace(path, expected_hash, cache_key)


@lru_cache(maxsize=_CACHE_LIMIT)
def _indexed_trace(path, expected_hash, cache_key):
    result = _TraceIndex(path, expected_hash, cache_key)
    result.build()
    return result


def inspect_event(
    folder: Path,
    *,
    case_id: str,
    event: str | None = None,
    occurrence: int = 1,
    before_events: int = 3,
    after_events: int = 5,
    signals: list[str] | None = None,
    csv_line: int | None = None,
    rule_id: str | None = None,
    first_violation: bool = False,
) -> dict:
    """Query one recorded event without treating unrecorded ISR work as absent."""
    selectors = sum(value is not None for value in (event, csv_line, rule_id))
    if type(first_violation) is not bool or selectors + first_violation != 1:
        raise ValueError("choose exactly one of event, csv_line, rule_id or first_violation")
    if event is not None and not _ID.fullmatch(event):
        raise ValueError("event must be an identifier")
    if type(occurrence) is not int or occurrence < 1:
        raise ValueError("occurrence must be a positive integer")
    if type(csv_line) is not int and csv_line is not None:
        raise ValueError("csv_line must be an integer")
    if csv_line is not None and csv_line < 2:
        raise ValueError("csv_line must name a data row")
    if any(type(value) is not int or not 0 <= value <= 16 for value in (before_events, after_events)):
        raise ValueError("before_events and after_events must be integers in 0..16")
    if signals is not None and (
        not isinstance(signals, list)
        or len(signals) > 24
        or len(set(signals)) != len(signals)
        or any(not isinstance(x, str) or not _ID.fullmatch(x) for x in signals)
    ):
        raise ValueError("signals must be up to 24 unique identifiers")

    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("folder must be a regular run directory")
    folder = folder.resolve()
    results_path = folder / "results.json"
    if results_path.is_symlink() or not results_path.is_file():
        raise ValueError("results.json is required")
    results = _read_json(results_path)
    case = results.get("results", {}).get(case_id)
    if not isinstance(case, dict):
        raise ValueError("unknown case_id")
    if results.get("model") == "li_tppfc":
        return {
            "status": "INCONCLUSIVE",
            "case_id": case_id,
            "limitations": ["LI sparse windows cannot certify individual events"],
            "rows": [],
        }
    try:
        trace = _safe_child(folder, case_id)
    except ValueError as exc:
        return {"status": "INTEGRITY_ERROR", "case_id": case_id, "rows": [], "limitations": [str(exc)]}
    observation = results.get("observation")
    expected_hash = case.get("trace_sha256")
    if not isinstance(expected_hash, str):
        return {
            "status": "INTEGRITY_ERROR",
            "case_id": case_id,
            "rows": [],
            "limitations": ["trace.csv hash does not match results.json"],
        }
    try:
        indexed = _index(trace, expected_hash)
    except ValueError as exc:
        status = (
            "INCONCLUSIVE" if str(exc).startswith("trace records are out of time order") else "INTEGRITY_ERROR"
        )
        return {"status": status, "case_id": case_id, "rows": [], "limitations": [str(exc)]}
    deviation = case.get("first_deviation")
    if first_violation:
        if not deviation:
            return {
                "status": "NOT_OBSERVED",
                "case_id": case_id,
                "rows": [],
                "trace_sha256": expected_hash,
                "limitations": [
                    "No recorded row identifies a first violation. Check the case verdict and missing triggers."
                ],
            }
        csv_line = deviation["csv_line"]
    risks = _risks(folder, case_id, rule_id)
    if rule_id is not None and not risks:
        return {
            "status": "NOT_OBSERVED",
            "case_id": case_id,
            "rule_id": rule_id,
            "rows": [],
            "limitations": ["risk rule is absent from recorded evidence"],
        }
    sample = None
    if rule_id is not None:
        sample = risks[0].get("sample")
        if not isinstance(sample, dict) or type(sample.get("csv_line")) is not int:
            return {
                "status": "NOT_OBSERVED",
                "case_id": case_id,
                "rule": risks[0],
                "rows": [],
                "limitations": ["risk rule has no observed event sample"],
            }
        csv_line = sample["csv_line"]
    requested = tuple(signals) if signals is not None else ()
    expected_fields = tuple(
        dict.fromkeys(
            key
            for rule in risks
            if event is None or rule.get("event") == event
            for key in rule.get("expect", {})
        )
    )
    header = set(indexed.header)
    if signals is None:
        requested = tuple(signal for signal in _DEFAULT_SIGNALS if signal in header)
    requested = tuple(dict.fromkeys((*requested, *expected_fields)))
    unbound = (set(requested) & {"ctrl_i", "ctrl_aux"}) - set(case.get("observed_internal_fields", []))
    if unbound:
        return {
            "status": "INCONCLUSIVE", "case_id": case_id, "rows": [],
            "limitations": ["No verified binding for " + ", ".join(sorted(unbound))],
        }
    if not set(requested).issubset(header):
        raise ValueError("requested signal is absent from trace.csv")
    if event is not None:
        sequence = indexed.event_seq(event, occurrence)
    else:
        sequence = csv_line - 1
        if sequence > indexed.rows:
            sequence = None
    if sequence is None:
        status = "INCONCLUSIVE" if event in _SPARSE_EVENTS else "NOT_OBSERVED"
        limitation = (
            "PFC and DAB rows are sparse; absence outside an observation window does not prove non-execution"
            if status == "INCONCLUSIVE"
            else "the selected event is absent from the recorded trace"
        )
        return {
            "status": status,
            "case_id": case_id,
            "event": event,
            "occurrence": occurrence,
            "rows": [],
            "limitations": [limitation],
        }
    rows = indexed.rows_range(sequence - before_events, sequence + after_events, requested)
    selected_row = next(row for row in rows if row["seq"] == sequence)
    anchor = deviation if first_violation else sample
    if anchor and (
        ("ns" in anchor and str(anchor["ns"]) != selected_row["t_ns"])
        or (rule_id is not None and selected_row["event"] != risks[0]["event"])
    ):
        return {
            "status": "INTEGRITY_ERROR",
            "case_id": case_id,
            "rows": [],
            "limitations": ["Recorded sample and trace disagree."],
        }
    match = None
    verdict, rule = _event_verdict(risks, selected_row)
    if rule is not None:
        expectation = rule.get("expect", {})
        match = {
            "rule_id": rule["id"],
            "risk": rule.get("risk"),
            "expect": expectation,
            "actual": {key: selected_row["signals"].get(key) for key in expectation},
            "status": verdict,
            "sample": rule.get("sample"),
        }
    limitations = ["rows are recorded observations; missing rows do not prove task non-execution"]
    if not any(row["event"] in _SPARSE_EVENTS for row in rows):
        limitations.append("PFC and DAB rows are sparse in this runner")
    if isinstance(observation, dict):
        limitations.append(
            "detailed PFC/DAB recording window "
            + str(observation.get("start_ns"))
            + ".."
            + str(observation.get("stop_ns"))
            + " ns"
        )
    if rows and rows[0]["csv_line"] > 2:
        limitations.append("previous recorded row is not necessarily the immediately preceding task execution")
    return {
        "status": "OK",
        "case_id": case_id,
        "event": selected_row["event"],
        "anchor_seq": selected_row["seq"],
        "violation_reason": deviation.get("reason")
        if deviation and deviation["csv_line"] == selected_row["csv_line"]
        else None,
        "event_verdict": verdict,
        "csv_line": selected_row["csv_line"],
        "trace_sha256": expected_hash,
        "rows": rows,
        "match": match,
        "truncated": sequence <= before_events or sequence + after_events > indexed.rows,
        "limitations": limitations,
    }
