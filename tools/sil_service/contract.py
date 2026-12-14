"""Single source for the seven local System SIL MCP tools and their validators."""

from __future__ import annotations

from jsonschema import Draft202012Validator

TEXT = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[^\\x00-\\x1f]+$"}
TOKEN = dict(TEXT, pattern="^[A-Za-z0-9_.:-]+$")
HASH = dict(TEXT, pattern="^[a-f0-9]{64}$")
FLAG = {"type": "boolean"}
WINDOW = {"type": "integer", "minimum": 0, "maximum": 16}
CASES = {"type": "array", "minItems": 1, "maxItems": 32, "uniqueItems": True, "items": TEXT}
MODEL = {"enum": ["buck", "pfc_dab"], "type": "string"}
DRAFT = "https://json-schema.org/draft/2020-12/schema"


def tool(name, description, required, props, result, **constraints):
    inputs = {
        "$schema": DRAFT,
        "type": "object",
        "properties": props,
        **constraints,
        "required": required,
        "additionalProperties": False,
    }
    output = {
        "$schema": DRAFT,
        "type": "object",
        "required": ["schema", "outcome", "data", "next_actions"],
        "additionalProperties": False,
        "properties": {
            "schema": {"const": "sil.v1"},
            "outcome": {"enum": ["OK", "BLOCKED", "ERROR"]},
            "code": TOKEN,
            "field": TEXT,
            "message": {"type": "string"},
            "retryable": FLAG,
            "data": {"type": "object", "properties": result},
            "next_actions": {"type": "array", "items": TOKEN},
        },
        "if": {"properties": {"outcome": {"const": "OK"}}},
        "then": {"properties": {"data": {"required": list(result)}}},
        "else": {"required": ["code"]},
    }
    for schema in (inputs, output):
        Draft202012Validator.check_schema(schema)
    return {"name": name, "description": description, "inputSchema": inputs, "outputSchema": output}


TOOLS = [
    tool(
        "sim_capabilities",
        "List registered workspace aliases, model limits and observable System SIL events.",
        [],
        {"model": MODEL},
        {"models": {"type": "object"}, "workspaces": {"type": "array"}},
    ),
    tool(
        "sim_project_inspect",
        "Statically inspect a registered firmware alias. Never compile or run. Retain project_id and source_sha256.",
        ["workspace_id"],
        {"workspace_id": TOKEN, "target": TEXT, "build_config": TEXT},
        {"project_id": TOKEN, "source_sha256": HASH},
    ),
    tool(
        "sim_system_prepare",
        "Create a draft or audit a locally approved config with Host GCC. READY does not execute firmware.",
        ["project_id", "source_sha256", "mode", "request_key"],
        {
            "project_id": TOKEN,
            "source_sha256": HASH,
            "mode": {"enum": ["draft", "audit"], "type": "string"},
            "request_key": TOKEN,
            "config_ref": TOKEN,
            "suite_ref": TOKEN,
        },
        {"status": {"enum": ["DRAFT", "READY", "BUILD_FAILED"]}},
    ),
    tool(
        "sim_system_run",
        "Run an approved Host SIL plan. Reuse request_key on retries. Inspect assertions independently of execution.",
        ["plan_id", "plan_sha256", "case_ids", "request_key"],
        {
            "plan_id": TOKEN,
            "plan_sha256": HASH,
            "case_ids": CASES,
            "request_key": TOKEN,
            "compare_steps": FLAG,
            "baseline_run_id": TOKEN,
            "observe_start_ns": {"type": "integer", "minimum": 0, "maximum": 60000000000},
            "observe_stop_ns": {"type": "integer", "minimum": 0, "maximum": 60000000000},
        },
        {
            "run_id": TOKEN,
            "build": {"enum": ["PASS", "FAIL", "NOT_RUN"]},
            "execution": {"enum": ["PASS", "FAIL", "CANCELLED", "NOT_RUN"]},
            "assertions": {"enum": ["PASS", "FAIL", "INCONCLUSIVE", "NOT_RUN"]},
            "coverage": {"enum": ["COMPLETE", "PARTIAL", "UNKNOWN", "NOT_REQUESTED"]},
            "evidence": {"enum": ["COMPLETE", "PARTIAL", "MISSING", "INVALID"]},
        },
    ),
    tool(
        "sim_inspect_event",
        "Select one event (optional occurrence), seq (1-based), rule_id or first_violation=true. A missing sample does not prove non-execution.",
        ["run_id", "case_id"],
        {
            "run_id": TOKEN,
            "case_id": TEXT,
            "event": TEXT,
            "seq": {"type": "integer", "minimum": 1},
            "rule_id": TEXT,
            "first_violation": {"type": "boolean", "const": True},
            "occurrence": {"type": "integer", "minimum": 1},
            "before": WINDOW,
            "after": WINDOW,
            "signals": dict(CASES, maxItems=24, items=TOKEN),
        },
        {
            "run_id": TOKEN,
            "case_id": TEXT,
            "rows": {
                "type": "array",
                "maxItems": 33,
                "items": {
                    "type": "object",
                    "required": ["seq", "csv_line", "t_ns", "event", "signals"],
                    "properties": {
                        "t_ns": {"type": "string", "pattern": "^[0-9]+$"},
                        "seq": {"type": "integer", "minimum": 1},
                        "csv_line": {"type": "integer", "minimum": 2},
                        "event": TEXT,
                        "signals": {"type": "object"},
                    },
                },
            },
            "event_verdict": {"enum": ["PASS", "FAIL", "NOT_EVALUATED", "NOT_OBSERVED", "INCONCLUSIVE"]},
        },
        oneOf=[{"required": [key]} for key in ("event", "seq", "rule_id", "first_violation")],
        dependentRequired={"occurrence": ["event"]},
    ),
    tool(
        "sim_system_explore",
        "Explore parameter boundaries, worst-case metrics, or state coverage from an audited plan and shrink counterexamples.",
        ["plan_id", "plan_sha256", "request_key", "base_case_id", "strategy", "axes"],
        {
            "plan_id": TOKEN,
            "plan_sha256": HASH,
            "request_key": TOKEN,
            "base_case_id": TEXT,
            "strategy": {"enum": ["bracket", "coarse_to_fine", "coverage"], "type": "string"},
            "axes": {
                "type": "array",
                "minItems": 0,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "required": ["name", "target", "min", "max", "coarse_step"],
                    "properties": {
                        "name": TEXT,
                        "target": {
                            "enum": ["input_time_ns", "input_value", "pulse_width_ns", "restart_gap_ns", "ms"],
                            "type": "string",
                        },
                        "input_index": {"type": "integer", "minimum": 0},
                        "event_key": TEXT,
                        "occurrence": {"type": "integer", "minimum": 1},
                        "min": {"type": "number"},
                        "max": {"type": "number"},
                        "coarse_step": {"type": "number", "exclusiveMinimum": 0},
                        "fine_step": {"type": "number", "exclusiveMinimum": 0},
                        "tolerance": {"type": "number", "exclusiveMinimum": 0},
                    },
                    "additionalProperties": False,
                },
            },
            "metric": {
                "type": "object",
                "required": ["column"],
                "properties": {
                    "column": TEXT,
                    "agg": {"enum": ["max", "min"], "type": "string"},
                    "window_ns": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {"type": "integer", "minimum": 0},
                    },
                },
                "additionalProperties": False,
            },
            "max_runs": {"type": "integer", "minimum": 1, "maximum": 128},
            "shrink": FLAG,
            "compare_selected": FLAG,
        },
        {
            "run_id": TOKEN,
            "strategy": TEXT,
            "total_runs": {"type": "integer", "minimum": 0},
            "pass_count": {"type": "integer", "minimum": 0},
            "fail_count": {"type": "integer", "minimum": 0},
            "selected_case_ids": {"type": "array", "items": TEXT},
            "covered_edges": {"type": "integer", "minimum": 0},
            "declared_edges": {"type": "integer", "minimum": 0},
            "replay_suite_ref": TEXT,
            "report_ref": TEXT,
            "manifest_ref": TEXT,
        },
    ),
    tool(
        "sim_system_handoff",
        "Hand off a Tier 1 average System SIL window to Tier 2 TR-BDF2 switching + DSP peripheral SIL (CMPSS/XBAR/TZ/Deadband).",
        ["run_id", "case_id", "request_key"],
        {
            "run_id": TOKEN,
            "case_id": TEXT,
            "request_key": TOKEN,
            "trigger_ns": {"type": "integer", "minimum": 0},
            "pre_ms": {"type": "number", "minimum": 0.05, "maximum": 5.0},
            "post_ms": {"type": "number", "minimum": 0.1, "maximum": 15.0},
            "deadband_ns": {"type": "number", "minimum": 0.0, "maximum": 2000.0},
            "cmp_prop_delay_ns": {"type": "number", "minimum": 0.0, "maximum": 1000.0},
            "cmp_leb_ns": {"type": "number", "minimum": 0.0, "maximum": 2000.0},
            "cmp_threshold_a": {"type": "number", "exclusiveMinimum": 0},
            "isr_exec_delay_ns": {"type": "number", "minimum": 0.0, "maximum": 50000.0},
            "r_line_ohm": {"type": "number", "minimum": 0.0, "maximum": 10.0},
        },
        {
            "handoff_id": TOKEN,
            "tier1_run_id": TOKEN,
            "tier1_case_id": TEXT,
            "verdict": {
                "enum": [
                    "AGREE_TRIPPED",
                    "AGREE_NOMINAL",
                    "DIVERGENCE_PULSE_FILTERED",
                    "DIVERGENCE_HW_LATCHED_SW_MISSED",
                    "DIVERGENCE_STRESS_DELTA",
                ]
            },
            "hardware_tz_ost_latched": FLAG,
            "cmp_pin_tripped": FLAG,
            "cmp_ocp_tripped": FLAG,
            "shoot_through_samples": {"type": "integer", "minimum": 0},
            "adc_overruns": {"type": "integer", "minimum": 0},
            "wfs_ref": TEXT,
            "report_ref": TEXT,
            "manifest_ref": TEXT,
        },
    ),
]
VALIDATORS = {
    t["name"]: (Draft202012Validator(t["inputSchema"]), Draft202012Validator(t["outputSchema"])) for t in TOOLS
}
