#!/usr/bin/env python3
"""Run independently modeled TI reference designs and retain fresh SIM_YS results."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from uuid import uuid4
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEMOS = ROOT / "demo/ti_digitalpower_sdk"
DEFAULT_OUT = ROOT / "build/ti-reference-runs"
SCHEMA = "sim_ys.ti_reference_demo.v1"
RUN_SCHEMA = "sim_ys.ti_reference_demo_run.v1"
DEMO_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
FIELDS = ("id", "design_id", "title", "topology", "control_mode", "target_device", "reference_url", "fidelity")


def _load_demo(path: Path) -> tuple[dict, Path]:
    record = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(record, dict) or record.get("schema") != SCHEMA
            or any(not isinstance(record.get(field), str) or not record[field].strip() for field in FIELDS)):
        raise ValueError(f"无效的 TI 参考仿真定义：{path.name}")
    if not DEMO_ID.fullmatch(record["id"]) or path.parent.name != record["id"]:
        raise ValueError(f"TI 参考仿真 ID 与目录不匹配：{path.parent.name}")
    if not record["reference_url"].startswith("https://www.ti.com/"):
        raise ValueError(f"{record['id']} 缺少 TI 官方设计链接")
    scenarios = record.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError(f"{record['id']} 缺少仿真工况")
    names = set()
    for scenario in scenarios:
        if (not isinstance(scenario, dict) or not isinstance(scenario.get("id"), str)
                or not DEMO_ID.fullmatch(scenario["id"]) or scenario["id"] in names
                or not isinstance(scenario.get("title"), str) or not scenario["title"].strip()):
            raise ValueError(f"{record['id']} 的仿真工况无效")
        names.add(scenario["id"])
    runner = path.with_name("run.py")
    if record.get("runner") != runner.name or not runner.is_file():
        raise ValueError(f"{record['id']} 缺少本地仿真运行入口")
    return record, runner


def list_demos() -> list[dict]:
    """List runnable models independently of the TI firmware inventory."""
    models = []
    for path in sorted(DEMOS.glob("*/demo.json")):
        record, _runner = _load_demo(path)
        models.append({**{field: record[field] for field in FIELDS}, "scenarios": record["scenarios"]})
    return models


def _waveform(value, run_dir: Path) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    path = Path(value).resolve()
    if path.suffix.lower() != ".wfs" or not path.is_relative_to(run_dir) or not path.is_file():
        return None
    try:
        with ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            members = set(archive.namelist())
    except (BadZipFile, KeyError, ValueError, OSError):
        return None
    if (not isinstance(manifest, dict) or manifest.get("format") != "waveform-scope"
            or manifest.get("version") != 1):
        return None
    signals, axes = manifest.get("signals"), manifest.get("time_axes")
    if (not isinstance(signals, list) or not signals or not isinstance(axes, dict) or not axes
            or not set(axes) <= members
            or any(not isinstance(signal, dict) or not isinstance(signal.get("axis"), str)
                   or not isinstance(signal.get("array"), str) or signal["axis"] not in axes
                   or signal["array"] not in members for signal in signals)):
        return None
    return path


def _source_revision() -> str | None:
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def run_demo(demo_id: str, scenario_id: str, output_root: Path) -> dict:
    """Run one checked-in model in a new directory and publish its local report."""
    if not isinstance(demo_id, str) or not DEMO_ID.fullmatch(demo_id):
        raise ValueError("无效的 TI 参考仿真 ID")
    manifest_path = DEMOS / demo_id / "demo.json"
    if not manifest_path.is_file():
        raise ValueError(f"没有这个 TI 参考仿真：{demo_id}")
    demo, runner = _load_demo(manifest_path)
    if scenario_id not in {scenario["id"] for scenario in demo["scenarios"]}:
        raise ValueError(f"{demo_id} 没有工况 {scenario_id!r}")

    run_id = uuid4().hex
    run_dir = Path(output_root).resolve() / run_id
    run_dir.mkdir(parents=True)
    report_path = run_dir / "report.json"
    command = [sys.executable, str(runner), "--scenario", scenario_id, "--out-dir", str(run_dir / "artifacts")]
    report = {
        "schema": RUN_SCHEMA, "run_id": run_id, "demo_id": demo_id, "design_id": demo["design_id"],
        "scenario_id": scenario_id, "status": "FAIL", "fidelity": demo["fidelity"],
        "model_kind": "INDEPENDENT_PUBLIC_REFERENCE_MODEL", "platform": platform.platform(),
        "wfs_path": None, "metrics": {}, "checks": [], "report_path": str(report_path),
        "reference_url": demo["reference_url"], "sim_ys_revision": _source_revision(),
        "model_files_sha256": {path.relative_to(runner.parent).as_posix(): sha256(path.read_bytes()).hexdigest()
                               for path in sorted(runner.parent.rglob("*"))
                               if path.is_file() and path.suffix in {".py", ".json", ".c", ".h"}},
    }
    cache_dir = Path(output_root).resolve() / "_build_cache"
    environment = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "SIM_YS_DEMO_BUILD_CACHE": os.environ.get("SIM_YS_DEMO_BUILD_CACHE", str(cache_dir)),
    }
    try:
        completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=240, check=False)
        (run_dir / "stdout.log").write_text(completed.stdout, encoding="utf-8")
        (run_dir / "stderr.log").write_text(completed.stderr, encoding="utf-8")
        report["returncode"] = completed.returncode
        payload = json.loads(completed.stdout)
        json.dumps(payload, allow_nan=False)
        if not isinstance(payload, dict) or payload.get("status") not in {"PASS", "FAIL"}:
            raise ValueError("运行入口未返回有效结果")
        waveform = _waveform(payload.get("wfs_path"), run_dir)
        if waveform is not None:
            report["wfs_path"] = str(waveform)
        checks = payload.get("checks")
        metrics = payload.get("metrics")
        if isinstance(metrics, dict):
            report["metrics"] = metrics
        if isinstance(checks, list):
            report["checks"] = checks
        configuration = payload.get("configuration_sha256")
        if isinstance(configuration, dict):
            report["configuration_sha256"] = configuration
        checks_pass = report["checks"] and all(isinstance(check, dict) and check.get("passed") is True
                                               for check in report["checks"])
        if completed.returncode == 0 and payload["status"] == "PASS" and waveform and checks_pass and report["metrics"]:
            report["status"] = "PASS"
        elif isinstance(payload.get("error"), str):
            report["error"] = payload["error"]
        else:
            report["error"] = "本次求解、波形或验收检查失败，详细信息见运行日志。"
    except subprocess.TimeoutExpired:
        report["error"] = "本次仿真超过 240 秒。"
    except (OSError, ValueError) as error:
        report["error"] = str(error)
    temporary = report_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(report_path)
    return report


def find_run(output_root: Path, run_id: str) -> dict:
    """Resolve a local run and limit access to artifacts from that run."""
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError("无效的仿真运行 ID")
    run_dir = (Path(output_root).resolve() / run_id).resolve()
    if run_dir.parent != Path(output_root).resolve():
        raise ValueError("仿真运行目录无效")
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("schema") != RUN_SCHEMA or report.get("run_id") != run_id:
        raise ValueError("仿真报告无效")
    waveform = _waveform(report.get("wfs_path"), run_dir)
    report["wfs_path"] = str(waveform) if waveform else None
    return report


def _format_demo_list(models: list[dict]) -> str:
    if not models:
        return "No TI reference demos installed."
    id_w = max(len(m["id"]) for m in models)
    des_w = max(len(m["design_id"]) for m in models)
    lines = [f"Available TI Reference Power Demos ({len(models)} models):"]
    for m in models:
        sc_ids = ", ".join(s["id"] for s in m["scenarios"])
        lines.append(f"  {m['id']:<{id_w}}  {m['design_id']:<{des_w}}  scenarios: {sc_ids}")
    first = models[0]
    first_sc = first["scenarios"][0]["id"]
    lines.append("")
    lines.append("Quick run (omit --scenario to run the first scenario):")
    lines.append(f"  sim-ys demo run {first['id']} --scenario {first_sc}")
    lines.append("  sim-ys demo list --json   # full metadata JSON")
    return "\n".join(lines)


def _format_demo_run(report: dict) -> str:
    lines = [
        f"Demo Run: {report['demo_id']} / {report['scenario_id']} -> {report['status']}",
        f"  Design   : {report['design_id']}",
        f"  Report   : {report['report_path']}",
    ]
    if report.get("wfs_path"):
        lines.append(f"  Waveform : {report['wfs_path']}")
    checks = report.get("checks") or []
    if checks:
        passed = sum(1 for c in checks if isinstance(c, dict) and c.get("passed") is True)
        lines.append(f"  Checks   : {passed}/{len(checks)} passed")
    metrics = report.get("metrics") or {}
    if metrics:
        preview = ", ".join(
            f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}"
            for k, v in list(metrics.items())[:6]
        )
        lines.append(f"  Metrics  : {preview}")
    if report.get("error"):
        lines.append(f"  Error    : {report['error']}")
    if report.get("wfs_path"):
        lines.append(f"Next: sim-ys scope {report['wfs_path']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p_list = commands.add_parser("list", help="List the installed reference models")
    p_list.add_argument("--json", action="store_true", help="Print full JSON catalog")
    run = commands.add_parser("run", help="Solve one scenario and save WFS and metrics")
    run.add_argument("demo")
    run.add_argument("--scenario", default=None, help="Scenario ID (defaults to first declared scenario)")
    run.add_argument("--output-root", "--out-dir", dest="output_root", type=Path, default=DEFAULT_OUT)
    run.add_argument("--open", "--open-scope", dest="open_scope", action="store_true",
                     help="Open the recorded .wfs directly in Waveform Scope")
    run.add_argument("--json", action="store_true", help="Print machine-readable JSON report")
    verify = commands.add_parser("verify", help="Run every installed demo scenario")
    verify.add_argument("--output-root", "--out-dir", dest="output_root", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            result = list_demos()
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(_format_demo_list(result))
            return 0
        if args.command == "run":
            scenario_id = args.scenario
            if scenario_id is None:
                manifest_path = DEMOS / args.demo / "demo.json"
                if not manifest_path.is_file():
                    raise ValueError(f"没有这个 TI 参考仿真：{args.demo}")
                demo_doc, _ = _load_demo(manifest_path)
                scenario_id = demo_doc["scenarios"][0]["id"]
            result = run_demo(args.demo, scenario_id, args.output_root)
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(_format_demo_run(result))
            if args.open_scope and result.get("wfs_path") and Path(result["wfs_path"]).is_file():
                subprocess.run(
                    [sys.executable, str(ROOT / "tools" / "open_scope.py"), result["wfs_path"]],
                    cwd=ROOT, check=False,
                )
            return int(result["status"] != "PASS")
        models = list_demos()
        reports = (run_demo(model["id"], scenario["id"], args.output_root)
                   for model in models for scenario in model["scenarios"])
        result = [{field: report[field] for field in ("demo_id", "scenario_id", "status", "report_path")}
                  for report in reports]
        failed = not result or any(report["status"] != "PASS" for report in result)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
