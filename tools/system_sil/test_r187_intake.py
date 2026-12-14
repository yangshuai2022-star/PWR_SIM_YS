import json
from pathlib import Path
import shutil
import tempfile
import unittest

import project as p
import project_intake as intake


class IntakeStatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.fw = self.base / "firmware with spaces"
        shutil.copytree(p.SYSTEM / "unmapped", self.fw)

    def diagnose(self, target, baseline=None):
        out = self.base / target.lower()
        scan = p.scan.inspect(self.fw, f"{target}/compile_commands.json")
        from project_analysis import from_database
        analysis = from_database(self.fw.resolve(), scan)
        if baseline is not None:
            from project_analysis import diff
            analysis["diff"] = diff(baseline, analysis)
        cfg = {"model": None, "review": [], "firmware": str(self.fw)}
        status = intake.emit(out, scan, cfg, self.fw, "target", analysis=analysis)
        return status, analysis, out

    def test_unmapped_release_reports_actionable_blockers(self):
        status, _, out = self.diagnose("Release")
        self.assertEqual(status["status"], "BLOCKED")
        self.assertEqual(status["schema"], "sim_ys.system_sil.intake_status.v1")
        issues = {x["id"]: x for x in status["issues"]}
        self.assertIn("SYS-MODEL-001", issues)
        self.assertIn("SYS-STATE-001:demand", issues)
        demand = issues["SYS-STATE-001:demand"]
        self.assertEqual(demand["evidence"], "VERIFIED")
        self.assertEqual(demand["location"]["path"], "board.c")
        self.assertIn("500", demand["impact"])
        self.assertEqual(issues["SYS-PORT-001:ReadBusADC"]["location"],
                         {"path": "board.c", "line": 31})
        for channel, entry in (("3", "DriverTrip"), ("5", "Loop50k"), ("6", "Supervisor")):
            issue = issues[f"SYS-TIME-001:channel-{channel}"]
            self.assertIn(entry, issue["summary"])
            self.assertEqual(issue["evidence"], "UNKNOWN")
        self.assertTrue((out / "intake_status.json").is_file())
        self.assertTrue((out / "intake.html").is_file())
        self.assertEqual(json.loads((out / "intake_status.json").read_text()), status)
        page = (out / "intake.html").read_text()
        self.assertIn("SYS-STATE-001:demand", page)
        self.assertIn('"path":"board.c","line":9', page)

    def test_scan_only_keeps_registered_entries_and_state_blocker(self):
        scan = p.scan.inspect(self.fw, "Release/compile_commands.json")
        cfg = {"model": None, "review": [], "firmware": str(self.fw)}
        status = intake.emit(self.base / "scan-only", scan, cfg, self.fw, "scan")
        issues = {x["id"]: x for x in status["issues"]}
        self.assertIn("SYS-STATE-001:demand", issues)
        self.assertEqual(
            [issues[f"SYS-TIME-001:channel-{n}"]["summary"] for n in ("3", "5", "6")],
            ["注册入口 DriverTrip 的时基和首次相位未确认",
             "注册入口 Loop50k 的时基和首次相位未确认",
             "注册入口 Supervisor 的时基和首次相位未确认"])

    def test_debug_records_macro_path_difference_without_claiming_dead_code(self):
        release, release_analysis, _ = self.diagnose("Release")
        debug, _, _ = self.diagnose("Debug", release_analysis)
        issues = {x["id"]: x for x in debug["issues"]}
        self.assertIn("SYS-BUILD-001:MASK_IRQ", issues)
        self.assertIn("SYS-PROTECT-001:DriverTrip", issues)
        self.assertEqual(issues["SYS-PROTECT-001:DriverTrip"]["evidence"], "VERIFIED")
        self.assertNotIn("dead code", json.dumps(debug).lower())
        self.assertEqual(release["object"]["profiles"][0]["defines"],
                         ["READY_CODE=2810", "MASK_IRQ=0"])
        self.assertEqual(debug["object"]["profiles"][0]["defines"],
                         ["READY_CODE=2810", "MASK_IRQ=1"])

    def test_alias_and_indirect_calls_remain_unknown(self):
        root = self.base / "alias"
        root.mkdir()
        (root / "app.c").write_text(
            "static int state;\n"
            "void run(void (*writer)(int *)) { writer(&state); }\n"
        )
        scan = p.scan.inspect(root)
        cfg = {"model": None, "review": [], "firmware": str(root)}
        status = intake.emit(self.base / "alias-out", scan, cfg, root, "scan")
        self.assertTrue(any(x["evidence"] == "UNKNOWN" and "间接" in x["summary"]
                            for x in status["issues"]))
        self.assertFalse(any(x["id"].startswith("SYS-STATE-001:state")
                             for x in status["issues"]))

    def test_dma_guard_is_unknown(self):
        root = self.base / "dma"
        root.mkdir()
        (root / "sample.c").write_text(
            "static volatile int demand;\nstatic int mode;\n"
            "void run(void) { if (demand == 500) mode = ACTIVE; }\n")
        status = intake.diagnose(p.scan.inspect(root), {}, root, "scan")
        item = next(i for i in status["issues"] if i["id"] == "SYS-STATE-001:demand")
        self.assertEqual(item["evidence"], "UNKNOWN")

    def test_reviewed_host_config_does_not_require_compile_database(self):
        root = p.SYSTEM / "chain_demo"
        scan = p.scan.inspect(root)
        cfg = p.read(root / "app.json")
        bindings, headers, missing = p.scan.mapping(scan, "pfc_dab")
        self.assertEqual(missing, [])
        cfg.update(bindings=bindings, headers=headers, sources=["app.c"], review=[])
        status = intake.emit(self.base / "reviewed", scan, cfg, root, "scan")
        self.assertEqual(status["status"], "READY")
        self.assertFalse(any(x["id"] == "SYS-TARGET-001" for x in status["issues"]))

    def test_executed_assertion_failure_is_fail_not_blocked(self):
        root = p.SYSTEM / "chain_demo"
        scan = p.scan.inspect(root)
        cfg = p.read(root / "app.json")
        bindings, headers, _ = p.scan.mapping(scan, "pfc_dab")
        cfg.update(bindings=bindings, headers=headers, sources=["app.c"], review=[])
        status = intake.diagnose(
            scan, cfg, root, "run", analysis={"functions": [], "tasks": [], "profiles": []},
            artifacts={"build": {"status": "LINKED"},
                       "results": {"results": {"negative": {"status": "FAIL"}}}})
        self.assertEqual(status["status"], "FAIL")
        self.assertTrue(status["object"]["artifacts"]["scenarios_executed"])
        self.assertEqual(status["evidence"]["source_candidates"]["status"], "AVAILABLE")
        self.assertEqual(status["evidence"]["target_preprocess"]["status"], "AVAILABLE")
        self.assertEqual(status["evidence"]["host_link"]["status"], "LINKED")
        self.assertEqual(status["evidence"]["run_assertions"], {"status": "FAIL", "cases": 1})

    def test_custom_adapters_do_not_require_declarative_bindings(self):
        root = p.SYSTEM / "chain_demo"
        scan = p.scan.inspect(root)
        for key in ("adapter", "context_adapter"):
            cfg = {"model": "pfc_dab", key: "adapter.c", "sources": ["app.c"], "review": []}
            status = intake.diagnose(scan, cfg, root, "scan")
            self.assertFalse(any(x["id"].startswith("SYS-BIND-") for x in status["issues"]))


if __name__ == "__main__":
    unittest.main()
