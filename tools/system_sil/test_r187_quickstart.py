import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import project as p
import project_quickstart as quick


class R187QuickstartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_repository_demo_and_negative_control(self):
        before = {x.name: p.digest(x) for x in quick.FIRMWARE.glob("app.[ch]")}
        out = self.base / "path with spaces" / "r187"
        self.assertEqual(quick.run(out), 0)
        self.assertEqual(before, {x.name: p.digest(x) for x in quick.FIRMWARE.glob("app.[ch]")})

        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["normal"]["status"], "PASS")
        self.assertEqual(summary["negative"]["status"], "EXPECTED_FAIL")
        self.assertEqual(summary["normal"]["run_entries_ms"], [136.0, 487.0, 798.0])
        self.assertEqual(summary["normal"]["stats"], {
            "inputs": 9, "frame": 181, "system": 901, "pfc": 45001, "dab": 22501,
        })
        self.assertEqual(summary["negative"]["trip"], {
            "ns": 350002333, "event": "trip", "system": 40, "latched": 0, "gate": 0,
        })
        self.assertEqual(summary["negative"]["clear"], {
            "ns": 350002335, "event": "clear", "system": 40, "latched": 0, "gate": 1,
        })
        self.assertTrue((out / "report.html").is_file())
        self.assertIn("故障撤销后违规恢复门控", (out / "report.html").read_text())
        self.assertTrue((out / "normal" / "report.html").is_file())
        self.assertTrue((out / "negative" / "report.html").is_file())

        at_stop = [r for r in p.life.read(out / "normal" / "first_run") if r["ns"] == 650000000]
        self.assertEqual((at_stop[0]["event"], at_stop[0]["system"], at_stop[0]["gate"]),
                         ("request", 40, 1))
        self.assertEqual((at_stop[-1]["system"], at_stop[-1]["gate"]), (0, 0))

        for side, name in (("normal", "report.html"), ("normal", "junit.xml"),
                           ("negative", "report.html"), ("negative", "junit.xml")):
            artifact = out / side / name
            hidden = artifact.with_suffix(artifact.suffix + ".hidden")
            artifact.rename(hidden)
            detected, evidence = quick.negative_detected(out / "negative", out / "normal")
            self.assertFalse(detected)
            self.assertIn(name, evidence["reason"])
            hidden.rename(artifact)

        xml = out / "negative" / "junit.xml"
        original = xml.read_bytes()
        xml.write_bytes((out / "normal" / "junit.xml").read_bytes())
        self.assertFalse(quick.negative_detected(out / "negative", out / "normal")[0])
        xml.write_bytes(original)

        trace = out / "negative" / "first_run" / "trace.csv"
        original = trace.read_bytes()
        trace.write_bytes(original + b"\n")
        self.assertFalse(quick.negative_detected(out / "negative", out / "normal")[0])
        trace.write_bytes(original)

        for target, key, bad in ((out / "negative" / "analysis.json", "binary_sha256", "bad"),
                                 (out / "negative" / "build.json", "sources", {"other.c": "bad"}),
                                 (out / "negative" / "results.json", "suite_sha256", "bad")):
            original = target.read_bytes()
            data = json.loads(original)
            data[key] = bad
            p.save(target, data)
            self.assertFalse(quick.negative_detected(out / "negative", out / "normal")[0])
            target.write_bytes(original)

    def test_repeated_run_is_deterministic_and_never_overwrites(self):
        one, two = self.base / "one", self.base / "two"
        self.assertEqual(quick.run(one), 0)
        self.assertEqual(quick.run(two), 0)
        a = json.loads((one / "summary.json").read_text())
        b = json.loads((two / "summary.json").read_text())
        self.assertEqual(a["normal"]["transitions"], b["normal"]["transitions"])
        self.assertEqual(a["negative"]["first_deviation"], b["negative"]["first_deviation"])
        first = (one / "summary.json").read_bytes()
        self.assertEqual(quick.run(one), 2)
        self.assertEqual(first, (one / "summary.json").read_bytes())

    def test_nonzero_without_required_runtime_evidence_is_not_detection(self):
        missing = self.base / "missing"
        missing.mkdir()
        self.assertFalse(quick.negative_detected(missing, None)[0])

    def test_missing_compiler_is_blocked_with_report(self):
        out = self.base / "no-compiler"
        with patch.dict(os.environ, {"CC": str(self.base / "missing-cc")}):
            self.assertEqual(quick.run(out), 2)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(summary["status"], "BLOCKED")
        self.assertTrue((out / "report.html").is_file())
        self.assertIn("missing-cc", (out / "report.html").read_text())

    def test_broken_assertion_does_not_count_as_negative_detection(self):
        bad = self.base / "bad-case.json"
        suite = p.read(quick.CASE_FILE)
        suite["first_run"]["checks"][0][1] = {"wrong_field": 1}
        p.save(bad, suite)
        out = self.base / "bad-assertion"
        with patch.object(quick, "CASE_FILE", bad):
            self.assertNotEqual(quick.run(out), 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertNotEqual(summary["status"], "PASS")
        self.assertIn("wrong_field", (out / "report.html").read_text())


if __name__ == "__main__":
    unittest.main()
