#!/usr/bin/env python3
"""Validate the SIM_YS v1 spec and diagnosis contracts with the standard library."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from functools import cache
import json
import math
import operator
from pathlib import Path
import re
import sys


_ROOT = Path(__file__).resolve().parents[1]
_SPEC_SCHEMA = _ROOT / "user_config" / "sim_spec.schema.json"
_DIAGNOSIS_SCHEMA = _ROOT / "tools" / "schemas" / "diagnosis.schema.json"
_JSON_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _matches_type(value: object, kind: str) -> bool:
    if kind == "number":
        return _is_number(value)
    if kind == "integer":
        if isinstance(value, float):
            return value.is_integer()
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, _JSON_TYPES[kind])


def _json_errors(value: object, path: str) -> Iterator[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(key, str):
                yield from _json_errors(child, f"{path}.{key}")
            else:
                yield f"{path}: object keys must be strings"
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _json_errors(child, f"{path}[{index}]")
    elif isinstance(value, float) and not math.isfinite(value):
        yield f"{path}: expected a finite number"
    elif value is not None and not isinstance(value, (str, bool, int, float)):
        yield f"{path}: expected a JSON value"


@cache
def _read_schema(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _shape_errors(value: object, rule: dict, definitions: dict, path: str) -> Iterator[str]:
    # Only the Draft-07 keywords used by these two repository schemas are evaluated here.
    if "$ref" in rule:
        name = rule["$ref"].rsplit("/", 1)[-1]
        yield from _shape_errors(value, definitions[name], definitions, path)
        return

    if "type" in rule:
        types = rule["type"]
        kinds = [types] if isinstance(types, str) else types
        if not any(_matches_type(value, kind) for kind in kinds):
            yield f"{path}: expected {' or '.join(kinds)}"
            return
    if "const" in rule and value != rule["const"]:
        yield f"{path}: expected {rule['const']!r}"
    if "enum" in rule and value not in rule["enum"]:
        yield f"{path}: expected one of {', '.join(rule['enum'])}"

    if "allOf" in rule:
        for branch in rule["allOf"]:
            yield from _shape_errors(value, branch, definitions, path)
    if "anyOf" in rule:
        branches = rule["anyOf"]
        failures = [list(_shape_errors(value, branch, definitions, path)) for branch in branches]
        if all(failures):
            yield f"{path}: does not match any allowed shape"
    if "oneOf" in rule:
        branches = rule["oneOf"]
        failures = [list(_shape_errors(value, branch, definitions, path)) for branch in branches]
        matches = sum(1 for errors in failures if not errors)
        if matches == 1:
            pass
        elif matches > 1:
            yield f"{path}: matches more than one allowed shape"
        else:
            # For tagged element objects, report the fields of the branch whose
            # type constant matches; this gives users actionable field paths.
            chosen = None
            if isinstance(value, dict):
                for branch, errors in zip(branches, failures):
                    resolved = branch
                    if "$ref" in resolved:
                        resolved = definitions[resolved["$ref"].rsplit("/", 1)[-1]]
                    props = resolved.get("properties", {})
                    for tag in ("type", "kind"):
                        prop = props.get(tag, {})
                        if (isinstance(prop, dict) and "const" in prop
                                and prop["const"] == value.get(tag)):
                            chosen = errors
                            break
                    if chosen is not None:
                        break
            if chosen is not None:
                yield from chosen
            else:
                allowed = []
                for branch in branches:
                    resolved = branch
                    if "$ref" in resolved:
                        resolved = definitions[resolved["$ref"].rsplit("/", 1)[-1]]
                    props = resolved.get("properties", {})
                    for tag in ("type", "kind"):
                        prop = props.get(tag, {})
                        if isinstance(prop, dict) and "const" in prop:
                            allowed.append(str(prop["const"]))
                            break
                if allowed:
                    actual = value.get("type", value.get("kind")) if isinstance(value, dict) else None
                    yield f"{path}: unsupported type/kind {actual!r}; expected one of {', '.join(allowed)}"
                else:
                    yield f"{path}: does not match any allowed shape"

    if isinstance(value, dict):
        for key in rule.get("required", []):
            if key not in value:
                yield f"{path}.{key}: required"
        properties = rule.get("properties", {})
        additional = rule.get("additionalProperties", True)
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if "propertyNames" in rule:
                yield from _shape_errors(key, rule["propertyNames"], definitions, f"{path} key {key!r}")
            child_rule = properties.get(key, additional)
            if child_rule is False:
                yield f"{child_path}: unexpected property"
            elif isinstance(child_rule, dict):
                yield from _shape_errors(child, child_rule, definitions, child_path)
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            yield f"{path}: expected at least {rule['minItems']} items"
        if "maxItems" in rule and len(value) > rule["maxItems"]:
            yield f"{path}: expected at most {rule['maxItems']} items"
        if "items" in rule:
            for index, child in enumerate(value):
                yield from _shape_errors(child, rule["items"], definitions, f"{path}[{index}]")
    elif isinstance(value, str):
        if len(value) < rule.get("minLength", 0):
            yield f"{path}: expected at least {rule['minLength']} characters"
        if "pattern" in rule and re.fullmatch(rule["pattern"], value) is None:
            yield f"{path}: must match {rule['pattern']}"
    elif _is_number(value):
        for keyword, violates, relation in (
            ("minimum", operator.lt, ">="),
            ("maximum", operator.gt, "<="),
            ("exclusiveMinimum", operator.le, ">"),
        ):
            if keyword in rule and violates(value, rule[keyword]):
                yield f"{path}: must be {relation} {rule[keyword]}"

    if "if" in rule:
        condition_error = next(_shape_errors(value, rule["if"], definitions, path), None)
        branch = "then" if condition_error is None else "else"
        if branch in rule:
            yield from _shape_errors(value, rule[branch], definitions, path)


def _contract_errors(document: object, schema_path: Path) -> list[str]:
    try:
        errors = list(_json_errors(document, "$"))
        if errors:
            return errors
        schema = _read_schema(schema_path)
        return list(_shape_errors(document, schema, schema["definitions"], "$"))
    except RecursionError:
        return ["JSON nesting is too deep"]
    except (OSError, ValueError) as exc:
        return [f"Cannot read schema {schema_path.name}: {exc}"]


def _path_parts(path: str) -> tuple[str, ...]:
    return tuple((part.lstrip("0") or "0") if part.isdecimal() else part for part in path.lower().split("."))


def _paths_overlap(path: tuple[str, ...], other: tuple[str, ...]) -> bool:
    width = min(len(path), len(other))
    return path[:width] == other[:width] or path[-width:] == other[-width:]


def _touches_locked(path: tuple[str, ...], locked: tuple[str, ...]) -> bool:
    # Runner qualifiers can rename the path to a locked field or its parent.
    return _paths_overlap(path, locked) or locked[-1] in path or path[-1] in locked[:-1]


def _override_leaves(overrides: dict, prefix: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], object]]:
    for key, value in overrides.items():
        path = prefix + _path_parts(key)
        if isinstance(value, dict) and value:
            yield from _override_leaves(value, path)
        else:
            yield path, value


def _unique_ids(items: list, section: str, errors: list[str]) -> set[str]:
    seen: set[str] = set()
    for index, item in enumerate(items):
        item_id = item["id"]
        if item_id in seen:
            errors.append(f"{section}[{index}].id: duplicate ID {item_id!r}")
        seen.add(item_id)
    return seen


def validate_sim_spec_dict(spec: dict) -> tuple[list[str], list[str]]:
    """Return structural and cross-field errors, followed by warnings."""
    errors = _contract_errors(spec, _SPEC_SCHEMA)
    if errors:
        return errors, []

    locked_paths = {key: _path_parts(key) for key in spec["locked_hardware"]}
    bounded_tunables = []
    for index, item in enumerate(spec["tunable_surface"]):
        path = _path_parts(item["path"])
        for key, locked in locked_paths.items():
            if _touches_locked(path, locked):
                errors.append(f"tunable_surface[{index}].path {item['path']!r}: overlaps locked_hardware key {key!r}")
        lo, hi = item.get("min"), item.get("max")
        if lo is not None and hi is not None and lo > hi:
            errors.append(f"tunable_surface[{index}]: min must be <= max")
        if lo is not None or hi is not None:
            bounded_tunables.append((item["path"], path, lo, hi))

    scenario_ids = _unique_ids(spec["scenarios"], "scenarios", errors)
    for index, scenario in enumerate(spec["scenarios"]):
        if "steady_window_s" in scenario:
            start, stop = scenario["steady_window_s"]
            if start >= stop:
                errors.append(f"scenarios[{index}].steady_window_s: start must be < stop")
            if "t_stop_s" in scenario and stop > scenario["t_stop_s"]:
                errors.append(f"scenarios[{index}].steady_window_s: stop must be <= t_stop_s")
        seen_paths = set()
        for path, value in _override_leaves(scenario["overrides"]):
            label = f"scenarios[{index}].overrides.{'.'.join(path)}"
            if path in seen_paths:
                errors.append(f"{label}: duplicate override path")
            seen_paths.add(path)
            for key, locked in locked_paths.items():
                if _touches_locked(path, locked):
                    errors.append(f"{label}: overlaps locked_hardware key {key!r}")
            for name, tunable, lo, hi in bounded_tunables:
                if _paths_overlap(path, tunable):
                    if not _is_number(value) or (lo is not None and value < lo) or (hi is not None and value > hi):
                        errors.append(f"{label}: must be numeric and within the bounds of {name!r}")

    _unique_ids(spec["assertions"], "assertions", errors)
    scenario_stops = {scenario["id"]: scenario.get("t_stop_s") for scenario in spec["scenarios"]}
    window_metrics = {"vout_min", "vout_max", "vout_p2p", "vout_steady_mean"}
    for index, assertion in enumerate(spec["assertions"]):
        if assertion["op"] == "between" and assertion["min"] > assertion["max"]:
            errors.append(f"assertions[{index}]: between requires min <= max")
        for scenario_id in assertion.get("scenarios", []):
            if scenario_id not in scenario_ids:
                errors.append(f"assertions[{index}].scenarios: unknown scenario ID {scenario_id!r}")
        if "window_s" in assertion:
            window = assertion["window_s"]
            start, stop = window
            if not (_is_number(start) and _is_number(stop)
                    and math.isfinite(start) and math.isfinite(stop)):
                errors.append(f"assertions[{index}].window_s: endpoints must be finite numbers")
                continue
            if start >= stop:
                errors.append(f"assertions[{index}].window_s: start must be < stop")
            if assertion["metric"] not in window_metrics:
                errors.append(
                    f"assertions[{index}].window_s: unsupported metric {assertion['metric']!r} "
                    f"(expected one of {', '.join(sorted(window_metrics))})")
            applicable = assertion.get("scenarios") or list(scenario_stops)
            for scenario_id in applicable:
                stop_limit = scenario_stops.get(scenario_id)
                if _is_number(stop_limit) and stop > stop_limit:
                    errors.append(
                        f"assertions[{index}].window_s: stop {stop:g} exceeds scenario "
                        f"{scenario_id!r} t_stop_s {stop_limit:g}")
    return errors, []


def validate_diagnosis_dict(diag: dict, max_bytes: int = 4096) -> tuple[list[str], list[str]]:
    """Return diagnosis errors and warnings using the compact UTF-8 byte budget."""
    errors = _contract_errors(diag, _DIAGNOSIS_SCHEMA)
    if errors:
        return errors, []

    for index, window in enumerate(diag["suggested_zoom_windows"]):
        if window["t_start_s"] >= window["t_stop_s"]:
            errors.append(f"suggested_zoom_windows[{index}]: t_start_s must be < t_stop_s")
    for index, assertion in enumerate(diag["assertions"]):
        if "window_s" in assertion and assertion["window_s"][0] >= assertion["window_s"][1]:
            errors.append(f"assertions[{index}].window_s: start must be < stop")
    try:
        size = len(json.dumps(diag, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (ValueError, RecursionError) as exc:
        errors.append(f"Cannot encode compact UTF-8 JSON: {exc}")
    else:
        if size > max_bytes:
            errors.append(f"Compact JSON is {size} bytes and exceeds the {max_bytes}-byte budget")
    return errors, []


def _object_with_unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _validate_file(path: Path, *, kind: str, max_bytes: int = 4096) -> tuple[list[str], list[str]]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object_with_unique_keys)
    except (OSError, ValueError, RecursionError) as exc:
        return [f"Cannot read JSON file {path}: {exc}"], []
    if kind == "diagnosis":
        return validate_diagnosis_dict(document, max_bytes=max_bytes)
    return validate_sim_spec_dict(document)


def validate_sim_spec_file(path: Path) -> tuple[list[str], list[str]]:
    """Read and validate a sim_spec.v1 JSON file."""
    return _validate_file(path, kind="spec")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("json_path", type=Path)
    parser.add_argument("--kind", choices=("spec", "diagnosis"), default="spec")
    parser.add_argument("--max-bytes", type=int, default=4096, help="Compact UTF-8 budget for diagnosis JSON.")
    args = parser.parse_args(argv)

    errors, warnings = _validate_file(args.json_path, kind=args.kind, max_bytes=args.max_bytes)
    for warning in warnings:
        print(f"[WARNING] {warning}", file=sys.stderr)
    for error in errors:
        print(f"[ERROR] {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"Validation passed for {args.json_path} ({len(warnings)} warning(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
