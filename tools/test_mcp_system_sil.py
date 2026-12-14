"""R19 real-stdio System SIL acceptance entry.

Run directly to build isolated normal and OMIT_TRIP fixtures, exercise the MCP
server, compare it with the existing CLI artifacts, and emit offline reports for the phase and lifecycle suites.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "tools" / "system_sil" / "project.py"
DEMO = ROOT / "tools" / "system_sil" / "system" / "chain_demo"
PHASES = {
    "between": 350002333,
    "ends_on_tick": 350999998,
    "spans_tick": 350999999,
    "starts_on_tick": 351000000,
    "after_tick": 351000001,
    "long": 350002333,
}
WIDTHS = {key: 2 for key in PHASES} | {"long": 2_000_000}
MASKED_FIRST_LATCH = {
    "between": None,
    "ends_on_tick": None,
    "spans_tick": (351000000, "system"),
    "starts_on_tick": (351000000, "system"),
    "after_tick": None,
    "long": (351000000, "system"),
}


def _lifecycle_cases():
    """Independent normal-build cases for every declared state-machine edge."""
    full = _read(DEMO / "first_run.json")["first_run"]
    lock = next(rule for rule in full["event_checks"] if rule["id"] == "TRIP_LOCK")
    cases = {}
    for phase, path, at_ms, end_ms in (
        ("off", [0], 0, 20),
        ("precharge", [0, 10], 5, 20),
        ("bus_ramp", [0, 10, 20], 60, 80),
        ("soft_start", [0, 10, 20, 30], 105, 140),
    ):
        at = at_ms * 1_000_000
        inputs = [[0, "request", 1]] if phase != "off" else []
        for action in ("stop", "fault") if inputs else ("fault",):
            fault = action == "fault"
            state = 90 if fault else 0
            expected = {"system": state, "latched": int(fault), "gate": 0, "pfc_gate": 0, "dab_gate": 0}
            case = {
                "title": f"{phase} {action}",
                "ms": end_ms,
                "inputs": inputs + [[at, "pin", 1] if fault else [at, "request", 0]],
                "path": [*path, state],
                "checks": [[at, expected], [end_ms * 1_000_000, expected]],
            }
            if fault:
                case["event_checks"] = [lock]
            cases[f"{phase}_{action}"] = case
    cases["full_lifecycle"] = full
    return cases


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def _write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _first_latch_after(trace, event="trip"):
    with Path(trace).open(encoding="utf8") as stream:
        rows = list(csv.DictReader(stream))
    anchor = next(index for index, row in enumerate(rows) if row["event"] == event)
    for index, row in enumerate(rows[anchor:], anchor):
        previous = rows[index - 1]["latched"] if index else "0"
        if row["latched"] == "1" and previous == "0":
            return int(row["ns"]), row["event"], index + 1, index + 2
    return None


def _cli(*args, env):
    completed = subprocess.run(
        [sys.executable, str(PROJECT), *map(str, args)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if completed.returncode not in (0, 1, 2):
        raise RuntimeError(completed.stderr or completed.stdout)
    return completed


def _phase_cases():
    base = _read(DEMO / "first_run.json")["first_run"]
    cases = {}
    for name, start in PHASES.items():
        item = json.loads(json.dumps(base))
        for row in item["inputs"]:
            if row[1] == "pin":
                row[0] = start if row[2] else start + WIDTHS[name]
        for hold in item.get("holds", []):
            if hold[0] == 350002333:
                hold[0] = start
        item["title"] = "R19 phase " + name
        cases[name] = item
    return cases


class JsonRpc:
    def __init__(self, env):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "sim_ys.mcp_server"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.next_id = 1

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=15)

    def send(self, method, params=None, reply=True):
        request = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if reply:
            request["id"] = self.next_id
            self.next_id += 1
        self.proc.stdin.write(json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.proc.stdin.flush()
        if not reply:
            return None
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("MCP server closed: " + self.proc.stderr.read()[-1200:])
        response = json.loads(line)
        if response["id"] != request["id"]:
            raise AssertionError("response ID mismatch")
        if "error" in response:
            raise AssertionError(response["error"])
        return response["result"]

    def tool(self, name, arguments):
        result = self.send("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise AssertionError(result)
        data = result.get("structuredContent", {}).get("data")
        if not isinstance(data, dict):
            raise AssertionError("missing structuredContent.data: " + repr(result)[:500])
        return data


class McpSystemSilAcceptance(unittest.TestCase):
    artifact_root = None

    @classmethod
    def setUpClass(cls):
        cls.temp = None
        if cls.artifact_root is None:
            cls.temp = tempfile.TemporaryDirectory(prefix="sim_ys_mcp_r19_")
            cls.root = Path(cls.temp.name)
        else:
            cls.root = Path(cls.artifact_root).resolve()
            if cls.root.exists():
                raise RuntimeError("--out must name a new directory")
            cls.root.mkdir(parents=True)
        cls.run_root = cls.root / "runs"
        cls.fw = cls.root / "fw"
        shutil.copytree(DEMO, cls.fw)
        cls.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SIM_YS_RUN_ROOT=str(cls.run_root))
        cls.env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT), str(ROOT / "python"), str(ROOT / "scope"), cls.env.get("PYTHONPATH", "")]
        )
        cls.configs = {}
        for variant in ("normal", "masked", "lifecycle"):
            config = cls.root / (variant + "-config")
            init = _cli("init", cls.fw, "--out", config, env=cls.env)
            if init.returncode != 0:
                raise RuntimeError(init.stderr or init.stdout)
            project = _read(config / "project.json")
            if variant == "masked":
                project["defines"] = ["OMIT_TRIP"]
            _write(config / "project.json", project)
            _write(config / "cases.json", _lifecycle_cases() if variant == "lifecycle" else _phase_cases())
            cls.configs[variant] = config
        cls.env["SIM_YS_WORKSPACES"] = json.dumps(
            {
                name: {"root": str(cls.fw), "config": str(config), "compile": True, "execute": True}
                for name, config in cls.configs.items()
            }
        )

        # Existing CLI is the golden path.  These reports stay outside firmware.
        cls.cli = {}
        for variant, config in cls.configs.items():
            output = cls.root / (variant + "-cli")
            result = _cli("test", config, "--audit", "--compare", "--out", output, env=cls.env)
            cls.cli[variant] = (output, result.returncode)

    @classmethod
    def tearDownClass(cls):
        if cls.temp is not None:
            cls.temp.cleanup()

    def setUp(self):
        self.rpc = JsonRpc(self.env)
        init = self.rpc.send(
            "initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "r19-test"}}
        )
        self.assertEqual(init["protocolVersion"], "2025-11-25")
        self.rpc.send("notifications/initialized", reply=False)
        tools = self.rpc.send("tools/list")["tools"]
        self.assertTrue(
            {"sim_project_inspect", "sim_system_prepare", "sim_system_run", "sim_inspect_event"}.issubset(
                {item["name"] for item in tools}
            )
        )

    def tearDown(self):
        self.rpc.close()

    def _run(self, workspace, baseline=None, case_ids=None):
        inspected = self.rpc.tool("sim_project_inspect", {"workspace_id": workspace})
        self.assertIn("project_id", inspected)
        self.assertIn("source_sha256", inspected)
        prepared = self.rpc.tool(
            "sim_system_prepare",
            {
                "project_id": inspected["project_id"],
                "source_sha256": inspected["source_sha256"],
                "mode": "audit",
                "request_key": "prepare-" + workspace,
            },
        )
        self.assertEqual(prepared.get("status"), "READY", prepared)
        arguments = {
            "plan_id": prepared["plan_id"],
            "plan_sha256": prepared["plan_sha256"],
            "case_ids": case_ids or list(PHASES),
            "request_key": "run-" + workspace,
            "compare_steps": True,
        }
        if baseline:
            arguments["baseline_run_id"] = baseline
        run = self.rpc.tool("sim_system_run", arguments)
        for key in ("run_id", "assertions", "identity", "case_status", "cases", "report_ref", "manifest_ref"):
            self.assertIn(key, run)
        report = self.run_root / run["run_id"] / "output" / "report.html"
        self.assertTrue(report.is_file(), report)
        self.assertEqual(inspected["source_sha256"], run["identity"]["firmware_hash"])
        return run

    def test_six_phase_cli_and_mcp_verdicts(self):
        normal = self._run("normal")
        masked = self._run("masked", normal["run_id"])
        self.assertEqual(normal["assertions"], "PASS")
        self.assertEqual(masked["assertions"], "FAIL")
        for variant, run in (("normal", normal), ("masked", masked)):
            output, rc = self.cli[variant]
            cli = _read(output / "results.json")["results"]
            self.assertEqual(rc, 0 if variant == "normal" else 1)
            self.assertEqual({key: value["status"] for key, value in cli.items()}, run["case_status"])
            self.assertEqual(set(run["case_status"]), set(PHASES))
            self.assertEqual(len(run["cases"]), len(PHASES))
            mcp_output = self.run_root / run["run_id"] / "output"
            build, results = _read(mcp_output / "build.json"), _read(mcp_output / "results.json")
            self.assertEqual(build["binary_sha256"], run["identity"]["binary_hash"])
            self.assertEqual(build["source_sha256"], _read(output / "build.json")["source_sha256"])
            self.assertEqual(build["sources"]["app.c"], _sha256(self.fw / "app.c"))
            self.assertEqual(len(run["identity"]["firmware_hash"]), 64)
            self.assertEqual(results["suite_sha256"], run["identity"]["case_hash"])
            self.assertTrue((mcp_output / "report.html").is_file())
            self.assertTrue((mcp_output / "manifest.json").is_file())
            manifest = _read(mcp_output / "manifest.json")
            self.assertEqual(manifest["run_id"], run["run_id"])
            self.assertEqual(set(manifest["case_ids"]), set(PHASES))
            self.assertTrue((self.run_root / run["report_ref"]).is_file())
            self.assertTrue((self.run_root / run["manifest_ref"]).is_file())
            self.assertEqual(_read(self.run_root / run["manifest_ref"])["identity"], run["identity"])
            self.assertEqual(build["defines"], [] if variant == "normal" else ["OMIT_TRIP"])
            analysis = _read(mcp_output / "analysis.json")
            changed = analysis.get("diff", {}).get("changed", [])
            if variant == "masked":
                self.assertTrue(
                    any(item["id"].endswith("::FaultISR") and item["after"] == [] for item in changed)
                )
            for evidence in run["cases"]:
                case = evidence["case_id"]
                rule = next(x for x in results["results"][case]["event_evidence"] if x["id"] == "TRIP_LOCK")
                self.assertEqual(
                    (rule["risk"], rule["count"], rule["status"]),
                    ("FM-PROT-002", 1, "PASS" if variant == "normal" else "FAIL"),
                )
                self.assertEqual(rule["sample"]["ns"], PHASES[case])
                with (mcp_output / case / "trace.csv").open(encoding="utf8") as stream:
                    events = [
                        (row["event"], int(row["ns"]))
                        for row in csv.DictReader(stream)
                        if row["event"] in ("trip", "clear")
                    ]
                self.assertEqual(events, [("trip", PHASES[case]), ("clear", PHASES[case] + WIDTHS[case])])
                self.assertIn("risk_failures", evidence)
                self.assertIn("first_violation_seq", evidence)
                trace = mcp_output / evidence["case_id"] / "trace.csv"
                self.assertEqual(_sha256(trace), results["results"][evidence["case_id"]]["trace_sha256"])
                self.assertEqual(
                    results["results"][evidence["case_id"]]["trace_sha256"],
                    cli[evidence["case_id"]]["trace_sha256"],
                )
            suite = ElementTree.parse(output / "junit.xml").getroot()
            self.assertEqual(int(suite.get("failures")), 0 if variant == "normal" else len(PHASES))

    def test_starts_on_tick_preserves_same_timestamp_order(self):
        normal = self._run("normal")
        masked = self._run("masked", normal["run_id"])
        event = self.rpc.tool(
            "sim_inspect_event",
            {
                "run_id": masked["run_id"],
                "case_id": "starts_on_tick",
                "event": "trip",
                "occurrence": 1,
                "before": 1,
                "after": 3,
                "signals": ["system", "latched", "pfc_cmd", "dab_cmd", "pfc_gate", "dab_gate", "gate"],
            },
        )
        self.assertEqual(event["event_verdict"], "FAIL")
        for selector in ({"first_violation": True}, {"seq": 2180}, {"rule_id": "TRIP_LOCK"}):
            point = self.rpc.tool(
                "sim_inspect_event",
                {
                    "run_id": masked["run_id"],
                    "case_id": "starts_on_tick",
                    **selector,
                },
            )
            self.assertEqual((point["anchor_seq"], point["event_verdict"]), (2180, "FAIL"))
            self.assertIn("TRIP_LOCK", point["violation_reason"])
        rows = event["rows"]
        self.assertEqual([row["event"] for row in rows], ["dab", "trip", "system", "dab", "clear"])
        trip, system = rows[1], rows[2]
        self.assertEqual(
            (trip["t_ns"], trip["seq"], trip["csv_line"], trip["event"]), ("351000000", 2180, 2181, "trip")
        )
        self.assertEqual(
            (trip["signals"]["system"], trip["signals"]["latched"], trip["signals"]["gate"]), (40, 0, 0)
        )
        self.assertEqual(
            (system["t_ns"], system["seq"], system["event"], system["signals"]["latched"]),
            ("351000000", 2181, "system", 1),
        )
        self.assertEqual(event["anchor_seq"], 2180)
        self.assertEqual(event["match"]["rule_id"], "TRIP_LOCK")
        self.assertTrue(event["trace_sha256"])
        self.assertTrue(event["binary_sha256"])
        output = self.run_root / masked["run_id"] / "output"
        result = _read(output / "results.json")["results"]["starts_on_tick"]
        trace = output / "starts_on_tick" / "trace.csv"
        self.assertEqual(_sha256(trace), event["trace_sha256"])
        self.assertEqual(_read(output / "build.json")["binary_sha256"], event["binary_sha256"])
        latch = _first_latch_after(trace)
        self.assertIsNotNone(latch)
        self.assertEqual(latch, (351000000, "system", 2181, 2182))
        self.assertEqual(result["first_deviation"]["csv_line"], 2181)

    def test_all_six_latch_sources_are_reproducible(self):
        normal = self._run("normal")
        masked = self._run("masked", normal["run_id"])
        for variant, run in (("normal", normal), ("masked", masked)):
            output = self.run_root / run["run_id"] / "output"
            for case_id, start in PHASES.items():
                latch = _first_latch_after(output / case_id / "trace.csv")
                if variant == "normal":
                    self.assertEqual(latch[:2], (start, "trip"))
                else:
                    self.assertEqual(None if latch is None else latch[:2], MASKED_FIRST_LATCH[case_id])

    def test_normal_lifecycle_covers_all_declared_edges(self):
        run = self._run("lifecycle", case_ids=list(_lifecycle_cases()))
        self.assertEqual(run["assertions"], "PASS")
        self.assertEqual(run["coverage"], "COMPLETE")
        self.assertEqual((run["declared_edges"], run["covered_edges"], run["missed_edges"]), (14, 14, 0))
        self.assertEqual(run["uncovered_transitions"], [])
        self.assertEqual(run["evidence"], "COMPLETE")
        output = self.run_root / run["run_id"] / "output"
        record = _read(output / "record.json")
        self.assertEqual((record["declared_edges"], record["missed_edges"]), (14, 0))
        results = _read(output / "results.json")["results"]
        cli, rc = self.cli["lifecycle"]
        self.assertEqual(rc, 0)
        cli_cases = _read(cli / "results.json")["results"]
        self.assertEqual(set(cli_cases), set(results))
        for case_id, result in results.items():
            self.assertEqual(result["trace_sha256"], cli_cases[case_id]["trace_sha256"])
        expected = {
            "off_fault": [0, 90],
            "precharge_stop": [0, 10, 0],
            "precharge_fault": [0, 10, 90],
            "bus_ramp_stop": [0, 10, 20, 0],
            "bus_ramp_fault": [0, 10, 20, 90],
            "soft_start_stop": [0, 10, 20, 30, 0],
            "soft_start_fault": [0, 10, 20, 30, 90],
        }
        for case_id, states in expected.items():
            self.assertEqual(results[case_id]["status"], "PASS")
            self.assertEqual(results[case_id]["states"], states)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write JUnit and summary outside the temporary fixture")
    args = parser.parse_args(argv)
    if args.out:
        McpSystemSilAcceptance.artifact_root = args.out
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(McpSystemSilAcceptance)
    names = [str(test) for test in suite]
    if args.out and args.out.exists():
        parser.error("--out must name a new directory")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if args.out:
        root = ElementTree.Element(
            "testsuite",
            name="mcp_system_sil",
            tests=str(result.testsRun),
            failures=str(len(result.failures)),
            errors=str(len(result.errors)),
        )
        failed = {str(t) for t, _ in [*result.failures, *result.errors]}
        for name in names:
            if name not in failed and result.testsRun:
                ElementTree.SubElement(root, "testcase", name=name)
        for test, text in [*result.failures, *result.errors]:
            node = ElementTree.SubElement(root, "testcase", name=str(test))
            ElementTree.SubElement(node, "failure").text = text
        ElementTree.ElementTree(root).write(args.out / "junit.xml", encoding="utf-8")
        reports = sorted(str(path.relative_to(args.out)) for path in args.out.rglob("report.html"))
        _write(
            args.out / "summary.json",
            {
                "tests": result.testsRun,
                "failures": len(result.failures),
                "errors": len(result.errors),
                "status": "PASS" if result.wasSuccessful() else "FAIL",
                "junit_ref": "junit.xml",
                "reports": reports,
                "runs": [
                    {
                        key: record[key]
                        for key in (
                            "workspace_id",
                            "run_id",
                            "assertions",
                            "coverage",
                            "covered_edges",
                            "declared_edges",
                            "evidence",
                        )
                    }
                    for path in sorted(args.out.glob("runs/sil_*/output/record.json"))
                    for record in [_read(path)]
                ],
            },
        )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
