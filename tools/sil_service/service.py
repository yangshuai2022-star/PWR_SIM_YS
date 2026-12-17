"""Local sil.v1 orchestration. Only registered, reviewed plans can reach Host C."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sqlite3
from pathlib import Path
from uuid import uuid4

from tools.system_sil.project_scan import PORTS, binding_gaps

from .contract import VALIDATORS
from .events import inspect_event
from .inspect_project import capabilities, inspect_project
from .jobs import Failure, once, run_cli
from .prerequisites import handoff_prerequisites, prerequisites
from .records import (
    IntegrityError,
    digest,
    fingerprint,
    now,
    read,
    save,
    store,
    summarize,
    verified,
)
from .workspace import (
    compiler,
    database,
    freeze,
    frozen_hash,
    manifest,
    project_id,
    registry,
    resolve_project,
    workspace,
)


def ok(data, *actions):
    return {"outcome": "OK", "data": data, "next_actions": list(actions)}


def blocked(code, message, **data):
    return {"outcome": "BLOCKED", "code": code, "message": message, "data": data}


def guide(response, action, *needs, tool=None, **arguments):
    intake = {"action": action, "needs": list(needs)}
    if tool:
        required = VALIDATORS[tool][0].schema["required"]
        intake.update(tool=tool, arguments=arguments, needs=[k for k in required if k not in arguments])
        response["next_actions"] = [tool]
    else:
        response["next_actions"] = []
    response["data"]["intake"] = intake
    return response


def review_needs(project, cases):
    needs = []
    if project.get("review"):
        needs.append("review")
    if not project.get("model"):
        needs.append("model")
    elif project["model"] != "li_tppfc" and not project.get("periods_ns"):
        needs.append("periods_ns")
    if project.get("model") in PORTS:
        if not project.get("sources"):
            needs.append("sources")
        if sum(k in project for k in ("adapter", "context_adapter", "bindings")) != 1:
            needs.append("adapter")
        elif "bindings" in project:
            needs.extend("bindings." + key for key in binding_gaps(project))
    if not isinstance(cases, dict) or not cases:
        needs.append("cases")
    elif any(not isinstance(case, dict) or (project.get("model") != "li_tppfc" and not case.get("path"))
             for case in cases.values()):
        needs.append("cases.path")
    return needs


def audit_tasks(analysis, build):
    functions = {f["id"]: f for f in analysis["functions"] if f["unit"] in build["sources"]}
    for task in analysis["tasks"][:16]:
        reachable = [functions[key] for key in task["reachable"] if key in functions]
        yield {
            **{k: task[k] for k in ("entry", "at", "role", "period_ns", "origin", "empty") if k in task},
            "static_firmware": [{k: f[k] for k in ("id", "at", "empty")} for f in reachable[:4]],
            "reachable_count": len(reachable),
            "unresolved": task["unresolved"][:4],
        }


def available(args):
    data = capabilities(args.get("model"))
    for model, item in data["models"].items():
        item.update(
            prerequisites=prerequisites(model),
            max_run_ms=60000 if model != "li_tppfc" else None,
            control_execution="SUPPORTED" if model != "li_tppfc" else "PARTIAL",
            sample_precision="PARTIAL",
            fault_latch="PARTIAL",
            dead_time="UNKNOWN",
            closed_loop="SUPPORTED" if model != "li_tppfc" else "UNKNOWN",
            comparator="UNSUPPORTED",
            preemption="UNSUPPORTED",
            pwm_shadow="UNKNOWN",
            asynchronous_pin="SUPPORTED" if model != "li_tppfc" else "UNKNOWN",
            event_evidence="PARTIAL" if model != "li_tppfc" else "UNSUPPORTED",
        )
    data["host_build"] = "UNKNOWN" if shutil.which(os.getenv("CC", "cc")) else "UNSUPPORTED"
    data["source_analysis"] = "SUPPORTED"
    data.update(
        workspaces=[
            {"workspace_id": k, "compile": v.get("compile") is True, "execute": v.get("execute") is True}
            for k, v in sorted(registry().items())
        ],
        tools=list(VALIDATORS),
        backend="System SIL R19",
        wall_timeout_s=timeout(),
        compiler_available=bool(shutil.which(os.getenv("CC", "cc"))),
        pycparser_available=bool(importlib.util.find_spec("pycparser")),
        registration="Set SIM_YS_WORKSPACES in the trusted local launcher.",
    )
    if not data["workspaces"]:
        data["registration_example"] = {
            "firmware": {"root": "<absolute firmware directory>", "compile": False, "execute": False}
        }
        return guide(ok(data), "REGISTER_WORKSPACE", "SIM_YS_WORKSPACES")
    return guide(ok(data), "SELECT_WORKSPACE", tool="sim_project_inspect")


def timeout():
    return max(1, min(3600, int(os.getenv("SIM_YS_TIMEOUT_S", "120"))))


def inspect(args):
    ws = workspace(args["workspace_id"])
    snapshot = manifest(ws)
    options = [k for k in snapshot["source"] if Path(k).name == "compile_commands.json"]
    selections = [args[k] for k in ("target", "build_config") if k in args]
    registered = database(ws)
    target = None
    for choice in selections or ([registered] if registered else []):
        matches = [choice] if choice in options else [p for p in options if Path(p).parent.name == choice]
        if len(matches) != 1 or (target and matches[0] != target):
            return guide(blocked("UNKNOWN_TARGET", "Select one unambiguous build.", targets=options[:24]),
                         "SELECT_TARGET", "target")
        target = matches[0]
    if not target and len(options) == 1:
        target = options[0]
    result = inspect_project(ws["config"] or ws["root"], database=target)
    for key in ("project", "firmware"):
        result.pop(key, None)
    result.update(
        project_id=project_id(ws, target),
        source_sha256=fingerprint(snapshot["source"]),
        inspection_sha256=fingerprint([target, snapshot]),
        issue_scope="STATIC_CANDIDATES",
        targets=options[:24],
        workspace_id=ws["alias"],
    )
    needs = ["config"]
    if ws["config"]:
        config = read(ws["config"] / "project.json")
        cases = read(ws["config"] / "cases.json") if "cases.json" in snapshot["config"] else {}
        needs = review_needs(config, cases)
        result.update(
            periods_ns=config.get("periods_ns"),
            period_source="project.json",
            defines=config.get("defines", [])[:32],
            sources=config.get("sources", [])[:32],
            selected_bindings={
                k: v[0] for k, v in config.get("bindings", {}).items() if isinstance(v, list) and v and v[0]
            },
        )
        result.update(
            config_ref=ws.get("config_ref", "registered"), suite_ref=ws.get("suite_ref", "registered")
        )
    if len(options) > 1 and not target:
        return guide(blocked("REVIEW_REQUIRED", "Select the user's active build.", **result),
                     "SELECT_TARGET", "target")
    if ws["config"] and target != registered:
        return guide(blocked("TARGET_MISMATCH", "Register the configuration for the selected target.", **result),
                     "REVIEW_CONFIG", "database")
    if needs:
        return guide(blocked("REVIEW_REQUIRED", "Review configuration and independent expectations.", **result),
                     "REVIEW_CONFIG", *needs)
    if ws.get("compile") is not True:
        return guide(ok(result), "ENABLE_COMPILE", "compile")
    return guide(ok(result), "AUDIT", tool="sim_system_prepare", mode="audit",
                 project_id=result["project_id"], source_sha256=result["source_sha256"],
                 inspection_sha256=result["inspection_sha256"])


def prepare(args, cancel):
    ws, target = resolve_project(args["project_id"])
    snapshot = manifest(ws)
    if fingerprint(snapshot["source"]) != args["source_sha256"] or (
        "inspection_sha256" in args and args["inspection_sha256"] != fingerprint([target, snapshot])
    ):
        return blocked("STALE_PLAN", "Reinspect changed inputs.")
    for ref in ("config_ref", "suite_ref"):
        if ref in args and args[ref] != ws.get(ref, "registered"):
            raise Failure("UNKNOWN_REFERENCE", "Use a registered " + ref)

    if args["mode"] == "audit" and ws["config"] and ws.get("compile") is True:
        model = read(ws["config"] / "project.json").get("model")
        if model:
            checks = prerequisites(model)
            if checks["blockers"]:
                return blocked(**checks["blockers"][0], prerequisites=checks)

    def action():
        plan_id = "plan_" + uuid4().hex
        path = store() / plan_id
        path.mkdir()
        if not ws["config"]:
            draft = inspect_project(ws["root"], database=target)
            save(path / "draft.json", {"issues": draft["issues"], "candidates": draft["source_candidates"]})
            return blocked(
                "REVIEW_REQUIRED",
                "Register reviewed periods, mappings and cases.",
                status="DRAFT",
                config_ref=plan_id,
                issues=draft["issues"],
            )
        if target != database(ws) or (
            not target and sum(Path(k).name == "compile_commands.json" for k in snapshot["source"]) > 1
        ):
            return blocked("TARGET_MISMATCH", "Register the configuration for the selected target.")
        cfg = freeze(ws, snapshot, path)
        project = read(cfg / "project.json")
        cases = read(cfg / "cases.json") if (cfg / "cases.json").is_file() else {}
        needs = review_needs(project, cases)
        if needs:
            code = "MISSING_REQUIREMENT" if needs == ["cases.path"] else "REVIEW_REQUIRED"
            return guide(blocked(code, "Review configuration and expected paths.", status="DRAFT"),
                         "REVIEW_CONFIG", *needs)
        if args["mode"] == "draft":
            return ok(
                {
                    "status": "DRAFT",
                    "config_ref": ws.get("config_ref", "registered"),
                    "case_ids": list(cases)[:32],
                },
                "sim_system_prepare",
            )
        if ws.get("compile") is not True:
            return blocked("COMPILE_NOT_AUTHORIZED", "Compile permission is disabled.")
        toolchain = compiler()
        frozen = frozen_hash(path)
        audit = path / "audit"
        rc = run_cli(["doctor", cfg, "--audit", "--out", audit], path / "audit.log", cancel, timeout())
        if rc in ("CANCELLED", "TIMEOUT"):
            return blocked(rc, "Host audit did not complete.", config_ref=plan_id)
        if not (audit / "intake_status.json").is_file():
            raise Failure("AUDIT_INCOMPLETE", "Worker exited without a stage receipt.")
        if rc or not (audit / "build.json").is_file() or not (audit / "analysis.json").is_file():
            return ok(
                {
                    "status": "BUILD_FAILED",
                    "build": "PASS" if (audit / "build.json").exists() else "FAIL",
                    "execution": "NOT_RUN",
                    "assertions": "NOT_RUN",
                    "audit": "FAIL",
                    "log_ref": plan_id + "/audit.log",
                }
            )
        build, analysis = read(audit / "build.json"), read(audit / "analysis.json")
        if (
            analysis.get("incomplete")
            or analysis["binary_sha256"] != build["binary_sha256"]
            or not build["binary_sha256"]
            or frozen != frozen_hash(path)
            or manifest(ws) != snapshot
        ):
            return blocked("STALE_PLAN", "Audit inputs changed or evidence incomplete.")
        plan = {
            "plan_id": plan_id,
            "project_id": args["project_id"],
            "workspace_id": ws["alias"],
            "scope": ws["scope"],
            "input_sha256": fingerprint(snapshot),
            "source_sha256": args["source_sha256"],
            "frozen": frozen,
            "toolchain": toolchain,
            "model": project["model"],
            "audit_binary": build["binary_sha256"],
            "case_ids": list(cases),
            "target": target,
            "audit_hash": digest(audit / "analysis.json"),
        }
        save(path / "plan.json", plan)
        return ok(
            {
                "status": "READY",
                "plan_id": plan_id,
                "plan_sha256": fingerprint(plan),
                "case_ids": list(cases)[:32],
                "case_titles": {k: str(cases[k].get("title", ""))[:96] for k in list(cases)[:32]},
                "case_count": len(cases),
                "config_ref": plan_id,
                "model": plan["model"],
                "build": "PASS",
                "execution": "NOT_RUN",
                "binary_sha256": plan["audit_binary"],
                "audit_ref": plan_id + "/audit/analysis.json",
                "task_evidence": list(audit_tasks(analysis, build)),
                "build_ref": plan_id + "/audit/build.json",
                "host_target": build["target"],
                "audit_issues": analysis.get("issues", [])[:8],
                "empty_functions": [x["id"] for x in analysis["functions"] if x.get("empty")][:16],
                "limits": ["Static Host GCC reachability only. No firmware execution. External headers are not frozen."],
            },
            "sim_system_run",
        )

    response = once(
        ws["scope"],
        "prepare",
        dict(args, inputs=fingerprint(snapshot), compile=ws.get("compile") is True),
        0,
        action,
    )
    if response["outcome"] == "OK":
        data = response["data"]
        if data["status"] == "BUILD_FAILED":
            return guide(response, "REVIEW_BUILD", "log_ref")
        if ws.get("compile") is not True:
            return guide(response, "ENABLE_COMPILE", "compile")
        if data["status"] == "DRAFT":
            return guide(response, "AUDIT", tool="sim_system_prepare", mode="audit",
                         project_id=args["project_id"], source_sha256=args["source_sha256"],
                         inspection_sha256=fingerprint([target, snapshot]))
        if ws.get("execute") is not True:
            return guide(response, "ENABLE_EXECUTE", "execute")
        return guide(response, "SELECT_CASES", tool="sim_system_run",
                     plan_id=data["plan_id"], plan_sha256=data["plan_sha256"])
    return response


def check_plan(args):
    if not re.fullmatch(r"plan_[a-f0-9]{32}", args["plan_id"]):
        raise Failure("UNKNOWN_PLAN", "Invalid plan reference.")
    path = store() / args["plan_id"]
    if path.resolve() != path or not (path / "plan.json").is_file():
        raise Failure("UNKNOWN_PLAN", "No audited plan.")
    plan = read(path / "plan.json")
    if plan["plan_id"] != path.name or fingerprint(plan) != args["plan_sha256"]:
        raise Failure("PLAN_MISMATCH", "Plan identity does not match.")
    ws = workspace(plan["workspace_id"])
    if ws["scope"] != plan["scope"] or any(ws.get(k) is not True for k in ("execute", "compile")):
        raise Failure(
            "RUN_NOT_AUTHORIZED", "Execution requires local compile and execute permission.", blocked=True
        )
    checks = prerequisites(plan["model"])
    if checks["blockers"]:
        raise Failure(**checks["blockers"][0], blocked=True)
    if (
        fingerprint(manifest(ws)) != plan["input_sha256"]
        or frozen_hash(path) != plan["frozen"]
        or compiler() != plan["toolchain"]
        or digest(path / "audit/analysis.json") != plan["audit_hash"]
    ):
        raise Failure(
            "STALE_PLAN", "Source, configuration, model or compiler changed. Reinspect.", blocked=True
        )
    required_cases = args.get("case_ids") or ([args["base_case_id"]] if "base_case_id" in args else [])
    if not set(required_cases).issubset(plan["case_ids"]):
        raise Failure("UNKNOWN_CASE", "Only audited cases can run.")
    return ws, path, plan


def historical(run_id):
    folder, record = verified(run_id)
    ws = workspace(record["workspace_id"])
    if record["scope_id"] != ws["scope"]:
        raise Failure("UNAUTHORIZED_RUN", "Historical workspace registration changed.")
    return folder, record, ws


def run(args, cancel):
    ws, path, plan = check_plan(args)
    window = (args.get("observe_start_ns"), args.get("observe_stop_ns"))
    if window != (None, None) and (
        None in window or plan["model"] != "pfc_dab" or not 0 <= window[1] - window[0] <= 10000000
    ):
        raise Failure("INVALID_WINDOW", "Select up to 10 ms of double-stage observations.")
    if plan["model"] == "li_tppfc" and args.get("compare_steps"):
        return blocked("UNSUPPORTED", "LI has no step comparison.")
    baseline = None
    if args.get("baseline_run_id"):
        baseline, previous, other = historical(args["baseline_run_id"])
        if other["root"] != ws["root"] or previous["model"] != plan["model"]:
            raise Failure("BASELINE_SCOPE", "Baseline requires the same authorized firmware and model.")

    def action():
        run_id = "sil_" + uuid4().hex
        dest = store() / run_id
        dest.mkdir()
        out = dest / "output"
        cfg = dest / "config"
        shutil.copytree(path / "config", cfg)
        shutil.copytree(path / "firmware", dest / "firmware")
        if frozen_hash(dest) != plan["frozen"]:
            raise Failure("STALE_PLAN", "Frozen inputs changed.", blocked=True)
        suite = read(cfg / "cases.json")
        save(cfg / "cases.json", {key: suite[key] for key in args["case_ids"]})
        before = frozen_hash(dest)
        state = {
            "run_id": run_id,
            "workspace_id": ws["alias"],
            "scope_id": ws["scope"],
            "started": now(),
            "plan_id": path.name,
            "plan_sha256": args["plan_sha256"],
            "request_digest": fingerprint(args),
            "baseline_run_id": args.get("baseline_run_id"),
            "compare_steps": args.get("compare_steps", False),
        }
        save(dest / "run.json", dict(state, status="RUNNING"))
        cmd = ["test", cfg, "--audit", "--out", out]
        if args.get("compare_steps"):
            cmd.append("--compare")
        if baseline:
            cmd.extend(["--baseline", baseline])
        if window[0] is not None:
            cmd.extend(["--observe-start-ns", window[0], "--observe-stop-ns", window[1]])
        rc = run_cli(cmd, dest / "worker.log", cancel, timeout())
        state.update(finished=now(), exit_reason=str(rc))
        if before != frozen_hash(dest):
            save(dest / "run.json", dict(state, status="INVALID"))
            raise Failure("INTEGRITY_ERROR", "Run inputs changed during execution.")
        if rc not in (0, 1, 2) or not (out / "results.json").is_file():
            if rc not in ("TIMEOUT", "CANCELLED") and not (out / "intake_status.json").is_file():
                save(dest / "run.json", dict(state, status="INCOMPLETE"))
                raise Failure("MISSING_RECEIPT", "Runner exited without a stage receipt.")
            linked = (out / "build.json").is_file()
            data = {
                "run_id": run_id,
                "build": "PASS" if linked else "NOT_RUN" if rc == "CANCELLED" else "FAIL",
                "execution": "CANCELLED" if rc == "CANCELLED" else "FAIL" if linked else "NOT_RUN",
                "assertions": "NOT_RUN",
                "coverage": "UNKNOWN",
                "evidence": "MISSING",
                "exit_reason": str(rc),
            }
            save(dest / "run.json", dict(state, status="INCOMPLETE", result=data))
            if rc == "TIMEOUT":
                data["next_step"] = "Inspect the worker log and rerun the original case with the local CLI."
            return ok(data)
        snap = manifest(ws)
        if fingerprint(snap) != plan["input_sha256"]:
            save(dest / "run.json", dict(state, status="STALE_PLAN"))
            raise Failure("STALE_PLAN", "Workspace changed during execution.", blocked=True)
        record = summarize(out, cfg, run_id, snap)
        record.update(state)
        actual = read(out / "build.json")
        audited = read(path / "audit/build.json")
        keys = ("source_sha256", "defines", "adapter_sha256", "effective_units", "compiler", "project_sha256")
        if any(actual[k] != audited[k] for k in keys):
            save(dest / "run.json", dict(state, status="STALE_PLAN"))
            raise Failure("STALE_PLAN", "Build inputs differ from the audit.", blocked=True)
        if record["status"] != {0: "PASS", 1: "FAIL", 2: "BLOCKED"}[rc]:
            raise Failure("INTEGRITY_ERROR", "Runner status disagrees with case records.")
        docs = read(out / "results.json")["results"]
        record["manifest"] = [
            {
                "path": k,
                "sha256": v,
                "size": (out / k).stat().st_size,
                "type": Path(k).suffix[1:],
                "integrity": "VERIFIED",
            }
            for k, v in record["files"].items()
        ]
        save(
            out / "manifest.json",
            {
                "schema": "sil.v1",
                "run_id": run_id,
                "plan_sha256": args["plan_sha256"],
                "case_ids": args["case_ids"],
                "identity": record["identity"],
                "artifacts": record.pop("manifest"),
            },
        )
        record["files"]["manifest.json"] = digest(out / "manifest.json")
        save(out / "record.json", record)
        save(
            dest / "run.json",
            dict(state, status=record["status"], records={run_id: digest(out / "record.json")}),
        )
        data = {
            k: record[k]
            for k in (
                "run_id",
                "plan_sha256",
                "identity",
                "coverage",
                "build",
                "first_failure",
                "assertions",
                "declared_edges",
                "covered_edges",
                "missed_edges",
                "uncovered_transitions",
                "transitions_truncated",
                "evidence",
            )
        }
        if data["first_failure"]:
            point = data["first_failure"]
            point["t_ns"] = str(point.pop("ns")) if point["ns"] is not None else None
        data.update(
            execution="PASS" if record["execution"] == "COMPLETED" else "FAIL",
            case_status={k: v["status"] for k, v in docs.items()},
            cases=[
                {k: r[k] for k in ("case_id", "first_violation_seq", "risk_failures", "risk_not_observed")}
                for r in record["cases"]
            ],
            report_ref=run_id + "/output/report.html",
            manifest_ref=run_id + "/output/manifest.json",
            binary_matches_audit=plan["audit_binary"] == record["identity"]["binary_hash"],
            scope="HOST_SIL",
            results_ref=run_id + "/output/results.json",
            function_execution="NOT_INSTRUMENTED",
        )
        if len(docs) <= 4:
            for row in data["cases"]:
                row["host_schedule"] = docs[row["case_id"]].get("schedule") or None
        if data["first_failure"] and data["first_failure"]["csv_line"]:
            return guide(ok(data), "INSPECT_VIOLATION", tool="sim_inspect_event",
                         run_id=run_id, case_id=data["first_failure"]["case_id"], first_violation=True)
        return ok(data, "sim_inspect_event")

    result = once(ws["scope"], "run", args, int(ws.get("max_runs", 100)), action)
    if result.get("data", {}).get("manifest_ref"):
        historical(result["data"]["run_id"])
    return result


def explore(args, cancel):
    ws, path, plan = check_plan(args)
    if plan["model"] == "li_tppfc":
        return blocked("UNSUPPORTED", "Generic explore supports buck and pfc_dab.")
    if args["strategy"] in ("bracket", "coarse_to_fine") and not args["axes"]:
        raise Failure("INVALID_ARGUMENT", "axes must be non-empty for bracket or coarse_to_fine.")
    if args["strategy"] == "bracket" and len(args["axes"]) != 1:
        raise Failure("INVALID_ARGUMENT", "bracket requires exactly one axis.")

    def action():
        run_id = "sil_" + uuid4().hex
        dest = store() / run_id
        dest.mkdir()
        out = dest / "output"
        cfg = dest / "config"
        shutil.copytree(path / "config", cfg)
        shutil.copytree(path / "firmware", dest / "firmware")
        if frozen_hash(dest) != plan["frozen"]:
            raise Failure("STALE_PLAN", "Frozen inputs changed.", blocked=True)
        spec_path = dest / "explore_spec.json"
        save(
            spec_path,
            {
                "base_case": args["base_case_id"],
                "strategy": args["strategy"],
                "axes": args["axes"],
                "metric": args.get("metric"),
                "max_runs": args.get("max_runs", 32),
                "shrink": args.get("shrink", True),
                "compare_selected": args.get("compare_selected", True),
                "workers": 2,
            },
        )
        before = frozen_hash(dest)
        state = {
            "run_id": run_id,
            "workspace_id": ws["alias"],
            "scope_id": ws["scope"],
            "started": now(),
            "plan_id": path.name,
            "plan_sha256": args["plan_sha256"],
            "request_digest": fingerprint(args),
        }
        save(dest / "run.json", dict(state, status="RUNNING"))
        cmd = ["explore", cfg, "--spec", spec_path, "--audit", "--out", out, "--workers", "2"]
        if not args.get("compare_selected", True):
            cmd.append("--no-compare-selected")
        rc = run_cli(cmd, dest / "worker.log", cancel, timeout())
        state.update(finished=now(), exit_reason=str(rc))
        if before != frozen_hash(dest):
            save(dest / "run.json", dict(state, status="INVALID"))
            raise Failure("INTEGRITY_ERROR", "Explore inputs changed during execution.")
        if rc == 2:
            save(dest / "run.json", dict(state, status="BLOCKED"))
            return blocked("EXPLORE_BLOCKED", "Check the exploration inputs and probe bindings.",
                           log_ref=run_id + "/worker.log")
        if rc not in (0, 1) or not (out / "explore_summary.json").is_file() or not (out / "results.json").is_file():
            raise Failure("MISSING_RECEIPT", "Explore runner exited without required receipts.")
        snap = manifest(ws)
        if fingerprint(snap) != plan["input_sha256"]:
            save(dest / "run.json", dict(state, status="STALE_PLAN"))
            raise Failure("STALE_PLAN", "Workspace changed during execution.", blocked=True)
        # Bind replay_cases.json as the effective suite for summarize() + sim_inspect_event().
        (cfg / "cases.json").write_bytes((out / "replay_cases.json").read_bytes())
        record = summarize(out, cfg, run_id, snap)
        record.update(state)
        exp_sum = read(out / "explore_summary.json")
        if not exp_sum["search_complete"] or exp_sum["compare_disagreement"]:
            record["status"] = "BLOCKED"
        elif exp_sum["discovery_failures"]:
            record["status"] = "FAIL"
        actual = read(out / "build.json")
        audited = read(path / "audit/build.json")
        keys = ("source_sha256", "defines", "adapter_sha256", "effective_units", "compiler", "project_sha256")
        if any(actual[k] != audited[k] for k in keys):
            save(dest / "run.json", dict(state, status="STALE_PLAN"))
            raise Failure("STALE_PLAN", "Build inputs differ from the audit.", blocked=True)
        record["manifest"] = [
            {
                "path": k,
                "sha256": v,
                "size": (out / k).stat().st_size,
                "type": Path(k).suffix[1:],
                "integrity": "VERIFIED",
            }
            for k, v in record["files"].items()
        ]
        save(
            out / "manifest.json",
            {
                "schema": "sil.v1",
                "run_id": run_id,
                "plan_sha256": args["plan_sha256"],
                "case_ids": list(read(out / "replay_cases.json")),
                "identity": record["identity"],
                "artifacts": record.pop("manifest"),
            },
        )
        record["files"]["manifest.json"] = digest(out / "manifest.json")
        save(out / "record.json", record)
        save(
            dest / "run.json",
            dict(state, status=record["status"], records={run_id: digest(out / "record.json")}),
        )
        data = {
            "run_id": run_id,
            "strategy": exp_sum["strategy"],
            "blocked_count": exp_sum["blocked_count"],
            "observed_only_count": exp_sum["observed_only_count"],
            "discovery_failures": exp_sum["discovery_failures"],
            "status": record["status"],
            "search_complete": exp_sum["search_complete"],
            "compare_disagreement": exp_sum["compare_disagreement"],
            "total_runs": exp_sum["total_runs"],
            "pass_count": exp_sum["pass_count"],
            "fail_count": exp_sum["fail_count"],
            "brackets": exp_sum["brackets"][:8],
            "extremes": exp_sum["extremes"][:5],
            "shrunk_cases": [
                {
                    "shrunk_case_id": item["shrunk_case_id"],
                    "signature": item["signature"],
                    "original_inputs": item["original_inputs"],
                    "shrunk_inputs": item["shrunk_inputs"],
                    "original_ms": item["original_ms"],
                    "shrunk_ms": item["shrunk_ms"],
                }
                for item in exp_sum["shrunk_cases"][:4]
            ],
            "selected_case_ids": exp_sum["replay_case_ids"][:16],
            "covered_edges": exp_sum["covered_edges"],
            "declared_edges": exp_sum["declared_edges"],
            "replay_suite_ref": run_id + "/output/replay_cases.json",
            "report_ref": run_id + "/output/explore_report.html",
            "manifest_ref": run_id + "/output/manifest.json",
            "scope": "HOST_SIL",
        }
        if exp_sum["strategy"] == "coverage":
            data["observations_ref"] = run_id + "/output/coverage_observations.json"
        return ok(data, "sim_inspect_event")

    result = once(ws["scope"], "explore", args, int(ws.get("max_runs", 100)), action)
    if result.get("data", {}).get("manifest_ref"):
        historical(result["data"]["run_id"])
    return result


def handoff(args, cancel):
    folder, record, ws = historical(args["run_id"])
    if ws.get("execute") is not True or ws.get("compile") is not True:
        return blocked("RUN_NOT_AUTHORIZED", "Handoff requires local compile and execute permission.")
    checks = handoff_prerequisites()
    if checks["blockers"]:
        return blocked(**checks["blockers"][0], prerequisites=checks)
    if "cases" not in record:
        return blocked("UNSUPPORTED", "Handoff requires a Tier 1 system run.")
    if args["case_id"] not in {row["case_id"] for row in record["cases"]}:
        raise Failure("UNKNOWN_CASE", "Use a case from this run.")
    if record.get("model") not in ("pfc_dab", "buck"):
        return blocked("UNSUPPORTED", "Tier 2 handoff supports pfc_dab and buck runs.")

    def action():
        handoff_id = "sil_" + uuid4().hex
        dest = store() / handoff_id
        dest.mkdir()
        out = dest / "output"
        state = {
            "run_id": handoff_id,
            "workspace_id": ws["alias"],
            "scope_id": ws["scope"],
            "started": now(),
            "tier1_run_id": args["run_id"],
            "tier1_case_id": args["case_id"],
            "request_digest": fingerprint(args),
        }
        save(dest / "run.json", dict(state, status="RUNNING"))
        cmd = ["handoff", folder, "--case", args["case_id"], "--out", out]
        for flag, key in (
            ("--trigger-ns", "trigger_ns"),
            ("--pre-ms", "pre_ms"),
            ("--post-ms", "post_ms"),
            ("--deadband-ns", "deadband_ns"),
            ("--cmp-prop-delay-ns", "cmp_prop_delay_ns"),
            ("--cmp-leb-ns", "cmp_leb_ns"),
            ("--cmp-threshold-a", "cmp_threshold_a"),
            ("--isr-exec-delay-ns", "isr_exec_delay_ns"),
            ("--r-line-ohm", "r_line_ohm"),
        ):
            if key in args:
                cmd.extend([flag, args[key]])
        rc = run_cli(cmd, dest / "worker.log", cancel, timeout())
        state.update(finished=now(), exit_reason=str(rc))
        if rc not in (0, 1, 2) or not (out / "handoff_report.json").is_file():
            raise Failure("MISSING_RECEIPT", "Tier 2 handoff exited without a report.")
        rep = read(out / "handoff_report.json")
        files = {
            p.relative_to(out).as_posix(): digest(p)
            for p in out.rglob("*")
            if p.is_file() and not p.is_symlink()
        }
        manifest_doc = {
            "schema": "sil.v1",
            "handoff_id": handoff_id,
            "tier1_run_id": args["run_id"],
            "tier1_case_id": args["case_id"],
            "artifacts": [
                {
                    "path": k,
                    "sha256": v,
                    "size": (out / k).stat().st_size,
                    "type": Path(k).suffix[1:],
                    "integrity": "VERIFIED",
                }
                for k, v in files.items()
            ],
        }
        save(out / "manifest.json", manifest_doc)
        files["manifest.json"] = digest(out / "manifest.json")
        rec = {
            "run_id": handoff_id,
            "workspace_id": ws["alias"],
            "scope_id": ws["scope"],
            "status": rep["status"],
            "files": files,
        }
        save(out / "record.json", rec)
        save(dest / "run.json", dict(state, status=rec["status"], records={handoff_id: digest(out / "record.json")}))
        if rep["status"] == "BLOCKED":
            return blocked(
                "HANDOFF_INCONCLUSIVE", ", ".join(rep["comparison_blockers"]),
                handoff_id=handoff_id, tier1_run_id=args["run_id"], tier1_case_id=args["case_id"],
                verdict=rep["verdict"], status=rep["status"], model_scope=rep["model_scope"],
                comparison_blockers=rep["comparison_blockers"], tier1_extrema=rep["tier1_extrema"],
                report_ref=handoff_id + "/output/handoff_report.html",
                manifest_ref=handoff_id + "/output/manifest.json",
            )
        data = {
            "handoff_id": handoff_id,
            "status": rep["status"],
            "model_scope": rep["model_scope"],
            "invariants_ok": rep["invariants_ok"],
            "tier1_run_id": args["run_id"],
            "tier1_case_id": args["case_id"],
            "verdict": rep["verdict"],
            "hardware_tz_ost_latched": rep["hardware_tz_ost_latched"],
            "cmp_pin_tripped": rep["cmp_pin_tripped"],
            "cmp_ocp_tripped": rep["cmp_ocp_tripped"],
            "shoot_through_samples": rep["shoot_through_samples"],
            "adc_overruns": rep["adc_overruns"],
            "tier1_extrema": rep["tier1_extrema"],
            "tier2_extrema": rep["tier2_extrema"],
            "solver_health": rep["solver_health"],
            "wfs_ref": handoff_id + "/output/handoff.wfs",
            "report_ref": handoff_id + "/output/handoff_report.html",
            "manifest_ref": handoff_id + "/output/manifest.json",
            "scope": "TIER2_SWITCHING_PERIPHERAL",
        }
        return ok(data)

    return once(ws["scope"], "handoff", args, int(ws.get("max_runs", 100)), action)


def event(args):
    folder, record, _ = historical(args["run_id"])
    if "files" not in record or "cases" not in record:
        return blocked("NO_TRACE", "This job produced no verified trajectory.")
    if "cases" not in record:
        return blocked("UNSUPPORTED", "Handoff requires a Tier 1 system run.")
    if args["case_id"] not in {row["case_id"] for row in record["cases"]}:
        raise Failure("UNKNOWN_CASE", "Use a case from this run.")
    if args["case_id"] not in record["trace_hashes"] and record["model"] != "li_tppfc":
        return blocked("NO_TRACE", "No verified trace for this case.")
    data = inspect_event(
        folder,
        case_id=args["case_id"],
        event=args.get("event"),
        rule_id=args.get("rule_id"),
        csv_line=args["seq"] + 1 if "seq" in args else None,
        first_violation=args.get("first_violation", False),
        occurrence=args.get("occurrence", 1),
        before_events=args.get("before", 3),
        after_events=args.get("after", 5),
        signals=args.get("signals"),
    )
    if data["status"] == "INTEGRITY_ERROR":
        raise IntegrityError("Trace integrity failed.")
    data.setdefault("event_verdict", "NOT_OBSERVED" if data["status"] == "NOT_OBSERVED" else "INCONCLUSIVE")
    data.update(
        run_id=args["run_id"],
        binary_sha256=record["identity"]["binary_hash"],
        plan_sha256=record["plan_sha256"],
        scope="HOST_SIL",
        historical=True,
    )
    return ok(data)


def call(name, args, cancel=None):
    validator, output = VALIDATORS[name]
    try:
        error = next(validator.iter_errors(args), None)
        if error:
            raise Failure("INVALID_ARGUMENT", "Check " + error.json_path + " (" + str(error.validator) + ")")
        if name == "sim_capabilities":
            result = available(args)
        elif name == "sim_project_inspect":
            result = inspect(args)
        elif name == "sim_system_prepare":
            result = prepare(args, cancel)
        elif name == "sim_system_run":
            result = run(args, cancel)
        elif name == "sim_system_explore":
            result = explore(args, cancel)
        elif name == "sim_system_handoff":
            result = handoff(args, cancel)
        else:
            result = event(args)
    except Failure as e:
        result = {"outcome": "BLOCKED" if e.blocked else "ERROR", "code": e.code, "message": str(e), "data": {}}
    except IntegrityError as e:
        result = {"outcome": "ERROR", "code": "INTEGRITY_ERROR", "message": str(e), "data": {}}
    except (OSError, sqlite3.Error):
        result = blocked("LOCAL_IO", "Check registered input files and writable local evidence storage.")
    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
        result = {
            "outcome": "ERROR",
            "code": "INVALID_INPUT",
            "message": type(exc).__name__ + ": check local inputs.",
            "data": {},
        }
    if result["outcome"] == "OK" and name in ("sim_system_run", "sim_inspect_event", "sim_system_explore", "sim_system_handoff"):
        import json

        limit = 32768 if name == "sim_inspect_event" else 16384
        if len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf8")) > limit - 64:
            result = blocked(
                "OUTPUT_LIMIT",
                "Request fewer cases or a narrower window.",
                **{k: v for k, v in result["data"].items() if k in ("run_id", "handoff_id", "manifest_ref", "report_ref")},
            )
    if result["outcome"] == "BLOCKED" and "intake" not in result["data"]:
        recovery = {
            "UNREGISTERED": ("REGISTER_WORKSPACE", "SIM_YS_WORKSPACES"),
            "STALE_PLAN": ("REINSPECT", "workspace_id"),
            "UNKNOWN_PROJECT": ("REINSPECT", "workspace_id"),
            "REVIEW_REQUIRED": ("REVIEW_CONFIG", "config"),
            "TARGET_MISMATCH": ("REVIEW_CONFIG", "database"),
            "COMPILE_NOT_AUTHORIZED": ("ENABLE_COMPILE", "compile"),
        }
        if result["code"] in recovery:
            guide(result, *recovery[result["code"]])
    result.update(schema="sil.v1")
    result.setdefault("next_actions", [])
    if result["outcome"] == "ERROR":
        result.update(retryable=False, field="arguments")
    output.validate(result)
    return result
