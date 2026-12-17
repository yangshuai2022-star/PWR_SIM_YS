"""Tests for R20: E07 internal control-state probes, generic explore engine, and shrinking."""

from __future__ import annotations

import csv
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import explore  # noqa: E402
import project as proj  # noqa: E402


def _read_trace(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf8") as fh:
        return list(csv.DictReader(fh))


class R20ExploreTests(unittest.TestCase):
    def _prepare_demo(self, tmp: Path, *, defines: list[str] | None = None, cases: dict | None = None) -> tuple[Path, Path]:
        fw = tmp / "fw"
        cfg = tmp / "cfg"
        shutil.copytree(HERE / "system" / "chain_demo", fw)
        proj.init(fw, cfg, model="pfc_dab")
        if defines is not None:
            p = proj.read(cfg / "project.json")
            p["defines"] = list(defines)
            proj.save(cfg / "project.json", p)
        if cases is not None:
            proj.save(cfg / "cases.json", cases)
        return fw, cfg

    def test_e07_ctrl_i_probe_and_omit_integral_reset(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = {
                "restart": {
                    "title": "快速重启积分状态检查",
                    "ms": 340,
                    "inputs": [
                        [0, "request", 1],
                        [240_000_000, "request", 0],
                        [260_000_000, "request", 1],
                    ],
                    "path": [0, 10, 20, 30, 40, 0, 10, 20, 30, 40],
                    "checks": [],
                }
            }
            _, cfg_ok = self._prepare_demo(root / "ok", defines=[], cases=cases)
            proj_ok = proj.read(cfg_ok / "project.json")
            self.assertEqual(proj_ok["bindings"]["ctrl_i"], "power.ctrl_i")

            out_ok = root / "out_ok"
            rc_ok = proj.launch(cfg_ok, out_ok, test=True, compare=False)
            self.assertEqual(rc_ok, 0)
            rows_ok = _read_trace(out_ok / "restart" / "trace.csv")
            self.assertIn("ctrl_i", rows_ok[0])
            self.assertIn("ctrl_aux", rows_ok[0])
            off_ok = [float(r["ctrl_i"]) for r in rows_ok if 241_000_000 <= int(r["ns"]) <= 259_000_000]
            self.assertTrue(off_ok)
            self.assertTrue(all(abs(v) < 1e-12 for v in off_ok))

            _, cfg_bug = self._prepare_demo(root / "bug", defines=["OMIT_INTEGRAL_RESET"], cases=cases)
            out_bug = root / "out_bug"
            rc_bug = proj.launch(cfg_bug, out_bug, test=True, compare=False)
            self.assertEqual(rc_bug, 0)
            rows_bug = _read_trace(out_bug / "restart" / "trace.csv")
            off_bug = [float(r["ctrl_i"]) for r in rows_bug if 241_000_000 <= int(r["ns"]) <= 259_000_000]
            self.assertTrue(any(v > 1.0 for v in off_bug), f"Expected stale integral > 1.0, got {off_bug[:5]}")
            restart_ok = [float(r["ctrl_i"]) for r in rows_ok if 261_000_000 <= int(r["ns"]) <= 265_000_000]
            restart_bug = [float(r["ctrl_i"]) for r in rows_bug if 261_000_000 <= int(r["ns"]) <= 265_000_000]
            self.assertTrue(restart_ok and restart_bug)
            self.assertGreater(restart_bug[0], restart_ok[0] + 1.0)

    def test_explore_bracket_and_shrink_on_omit_trip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, cfg = self._prepare_demo(root, defines=["OMIT_TRIP"])
            cases = proj.read(cfg / "cases.json")
            base = dict(cases["pin_recovery"])
            base["inputs"] = [
                [0, "request", 1],
                [350_002_333, "pin", 1],
                [350_502_333, "pin", 0],
                [370_000_000, "reset", 1],
                [410_000_000, "request", 0],
                [425_000_000, "reset", 0],
                [430_000_000, "request", 1],
            ]
            spec = {
                "base_case": base,
                "strategy": "bracket",
                "axes": [
                    {
                        "name": "pin_width",
                        "target": "pulse_width_ns",
                        "event_key": "pin",
                        "occurrence": 1,
                        "min": 500_000,
                        "max": 1_500_000,
                        "coarse_step": 250_000,
                        "tolerance": 5_000,
                    }
                ],
                "max_runs": 40,
                "shrink": True,
                "compare_selected": True,
            }
            out = root / "explore_bracket"
            rc, summary = explore.run_explore(cfg, spec, out, workers=2)
            self.assertEqual(rc, 0)
            self.assertGreater(summary["fail_count"], 0)
            self.assertTrue(summary["brackets"], "Expected at least one bracket around 1 ms StateTask poll")
            b = summary["brackets"][0]
            self.assertLessEqual(abs(b["high_value"] - b["low_value"]), 5_000)
            self.assertLess(b["low_value"], 1_000_000)
            self.assertGreaterEqual(b["high_value"], 997_000)
            self.assertEqual(b["kind"], "FAILURE_SIGNATURE_CHANGE")
            self.assertTrue(b["converged"])
            self.assertEqual((b["low_status"], b["high_status"]), ("FAIL", "FAIL"))
            self.assertEqual(b["low_observed"]["system_phase_ns"], 2_333)
            self.assertEqual(b["low_value"], b["low_observed"]["value"])
            self.assertTrue(summary["shrunk_cases"], "Expected counterexample shrink result")
            shr = summary["shrunk_cases"][0]
            self.assertLessEqual(shr["shrunk_inputs"], shr["original_inputs"])
            self.assertLessEqual(shr["shrunk_ms"], shr["original_ms"])
            self.assertIn([0, "request", 1], shr["case"]["inputs"])
            self.assertEqual(shr["failure_context"]["before"]["system"], 40.0)
            self.assertEqual(shr["failure_context"]["before"]["gate"], 1.0)
            for case_id in (shr["source_trial_id"], shr["shrunk_case_id"]):
                rows = _read_trace(out / case_id / "trace.csv")
                clear = next(r for r in rows if r["event"] == "clear")
                self.assertEqual((clear["system"], clear["latched"], clear["gate"]), ("40", "0", "1"))
            self.assertFalse(summary["compare_disagreement"])
            self.assertTrue(summary["search_complete"])
            self.assertEqual(summary["blocked_count"], 0)
            for rel in ("explore_summary.json", "replay_cases.json", "results.json", "explore_report.html"):
                self.assertTrue((out / rel).is_file(), f"Missing {rel}")

    def test_bracket_records_scheduler_phase_dependent_boundaries(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, cfg = self._prepare_demo(root / "phase", defines=["OMIT_TRIP"])
            template = proj.read(cfg / "cases.json")["pin_recovery"]
            boundaries = []
            for start_ns in (350_002_333, 350_902_333):
                base = copy.deepcopy(template)
                base["inputs"][1][0] = start_ns
                base["inputs"][2][0] = start_ns + 50_000
                base["holds"][0][0] = start_ns
                spec = {
                    "base_case": base,
                    "strategy": "bracket",
                    "axes": [{
                        "name": "pin_width",
                        "target": "pulse_width_ns",
                        "event_key": "pin",
                        "occurrence": 1,
                        "min": 50_000,
                        "max": 1_050_000,
                        "coarse_step": 250_000,
                        "tolerance": 5_000,
                    }],
                    "max_runs": 20,
                    "shrink": False,
                    "compare_selected": False,
                }
                rc, summary = explore.run_explore(cfg, spec, root / f"phase_{start_ns}", workers=2)
                self.assertEqual(rc, 0)
                self.assertEqual(len(summary["brackets"]), 1)
                boundary = summary["brackets"][0]
                self.assertEqual(boundary["kind"], "FAILURE_SIGNATURE_CHANGE")
                self.assertTrue(boundary["converged"])
                self.assertEqual((boundary["low_status"], boundary["high_status"]), ("FAIL", "FAIL"))
                self.assertEqual(boundary["low_observed"]["system_phase_ns"], start_ns % 1_000_000)
                boundaries.append(boundary)
            self.assertGreater(boundaries[0]["low_value"], 990_000)
            self.assertLess(boundaries[1]["high_value"], 105_000)

    def test_bracket_rejects_multiple_axes_and_blocked_is_not_failure(self):
        blocked = {"status": "BLOCKED", "errors": ["setup failed"]}
        self.assertEqual(explore._failure_signature(blocked), ("BLOCKED", "setup failed"))
        self.assertIsNone(explore._shrink_counterexample({}, Path("unused"), Path("unused"), {
            "status": "BLOCKED",
        }, None, [1]))
        with tempfile.TemporaryDirectory() as td:
            _, cfg = self._prepare_demo(Path(td), defines=[])
            with self.assertRaisesRegex(ValueError, "exactly one axis"):
                explore.run_explore(cfg, {
                    "base_case": "pin_recovery",
                    "strategy": "bracket",
                    "axes": [
                        {"target": "input_time_ns"},
                        {"target": "input_time_ns"},
                    ],
                }, Path(td) / "out")
            rc, summary = explore.run_explore(cfg, {
                "base_case": "pin_recovery",
                "strategy": "bracket",
                "axes": [{
                    "name": "pin_width",
                    "target": "pulse_width_ns",
                    "event_key": "pin",
                    "occurrence": 1,
                    "min": 2,
                    "max": 10,
                    "coarse_step": 8,
                    "tolerance": 1,
                }],
                "max_runs": 1,
                "shrink": False,
                "compare_selected": False,
            }, Path(td) / "incomplete", workers=1)
            self.assertEqual(rc, 1)
            self.assertFalse(summary["search_complete"])

    def test_explore_coarse_to_fine_and_replay(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_restart = {
                "title": "重启间隔扫描",
                "ms": 380,
                "inputs": [
                    [0, "request", 1],
                    [230_000_000, "request", 0],
                    [260_000_000, "request", 1],
                ],
                "path": [0, 10, 20, 30, 40, 0, 10, 20, 30, 40],
                "checks": [],
            }
            _, cfg = self._prepare_demo(root, defines=["OMIT_INTEGRAL_RESET"], cases={"restart": base_restart})
            spec = {
                "base_case": "restart",
                "strategy": "coarse_to_fine",
                "axes": [
                    {
                        "name": "restart_gap",
                        "target": "restart_gap_ns",
                        "event_key": "request",
                        "occurrence": 2,
                        "min": 5_000_000,
                        "max": 45_000_000,
                        "coarse_step": 10_000_000,
                        "fine_step": 2_500_000,
                    }
                ],
                "metric": {"column": "output_v", "agg": "max"},
                "max_runs": 24,
                "shrink": False,
                "compare_selected": True,
            }
            out = root / "explore_c2f"
            rc, summary = explore.run_explore(cfg, spec, out, workers=2)
            self.assertEqual(rc, 0)
            self.assertTrue(summary["extremes"])
            top = summary["extremes"][0]
            self.assertGreater(top["value"], 48.2)
            self.assertFalse(summary["compare_disagreement"])

            # Re-run replay_cases.json directly with compare=True to prove reproducibility.
            proj.save(cfg / "cases.json", proj.read(out / "replay_cases.json"))
            out_rep = root / "replay_verify"
            rc_rep = proj.launch(cfg, out_rep, test=True, compare=True)
            self.assertEqual(rc_rep, 0)
            rep_doc = proj.read(out_rep / "results.json")
            self.assertTrue(all(r["status"] == "PASS" for r in rep_doc["results"].values()))

    def test_explore_coverage_expands_edges(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, cfg = self._prepare_demo(root, defines=[])
            base = {
                "title": "最小启动基线",
                "ms": 220,
                "inputs": [[0, "request", 1]],
                "path": [0, 10, 20, 30, 40],
                "checks": [],
            }
            out = root / "explore_cov"
            rc, summary = explore.run_explore(
                cfg,
                {"base_case": base, "strategy": "coverage", "axes": [], "max_runs": 16, "compare_selected": False},
                out,
                workers=2,
            )
            self.assertEqual(rc, 0)
            self.assertGreater(summary["covered_edges"], 4)
            self.assertGreater(summary["total_runs"], 1)
            self.assertEqual(summary["pass_count"], 1)
            self.assertGreater(summary["observed_only_count"], 0)
            self.assertEqual(proj.read(out / "replay_cases.json"), {"base": base})
            for record in proj.read(out / "coverage_observations.json"):
                self.assertNotIn("path", record["case"])
                self.assertNotEqual(record["status"], "PASS")

    def test_coverage_uses_actual_states_and_still_catches_forbidden_outputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fw = HERE / "system" / "context_demo"
            cfg = root / "cfg"
            proj.init(fw, cfg, profile=fw / "profile.json")
            base = {"title": "启动", "ms": 320, "inputs": [[0, "request", 1]], "path": [2, 9, 17, 31, 44]}
            spec = {"base_case": base, "strategy": "coverage", "max_runs": 16, "compare_selected": False}
            rc, summary = explore.run_explore(cfg, spec, root / "out", workers=2)
            self.assertEqual(rc, 0)
            records = proj.read(root / "out" / "coverage_observations.json")
            self.assertTrue(any(91 in row["states"] for row in records))
            self.assertEqual(summary["pass_count"], 1)
            self.assertGreater(summary["observed_only_count"], 0)
            self.assertEqual(summary["fail_count"], 0)
            # An independent negative control must still fail with no expected path.
            config = proj.read(cfg / "project.json")
            config["forbid"].append({"pin": 1, "latched": 1})
            proj.save(cfg / "project.json", config)
            _, negative = explore.run_explore(cfg, spec, root / "negative", workers=2)
            self.assertTrue(negative["discovery_failures"])
            self.assertGreater(negative["fail_count"], 0)
            self.assertEqual(negative["pass_count"], 1)


if __name__ == "__main__":
    unittest.main()
