"""Tests for R21: Two-Tier Handoff (Tier 1 Average System SIL -> Tier 2 TR-BDF2 + DspSubsystem)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import handoff  # noqa: E402
import project as proj  # noqa: E402


class R21HandoffTests(unittest.TestCase):
    def _run_tier1(self, tmp: Path, *, defines: list[str], cases: dict) -> tuple[Path, Path]:
        fw = tmp / "fw"
        cfg = tmp / "cfg"
        out = tmp / "t1_out"
        shutil.copytree(HERE / "system" / "chain_demo", fw)
        proj.init(fw, cfg, model="pfc_dab")
        p = proj.read(cfg / "project.json")
        p["defines"] = list(defines)
        proj.save(cfg / "project.json", p)
        proj.save(cfg / "cases.json", cases)
        proj.launch(cfg, out, test=True, compare=False)
        return cfg, out

    def test_glitch_2ns_filtered_by_comparator_and_regulated_vout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = proj.read(HERE / "system" / "chain_demo" / "cases.json")
            _, t1_out = self._run_tier1(root, defines=[], cases={"pin_recovery": cases["pin_recovery"]})
            ho_out = root / "ho_glitch"
            rc, rep = handoff.run_handoff(
                t1_out,
                "pin_recovery",
                ho_out,
                trigger_ns=350_002_333,
                pre_ms=0.5,
                post_ms=1.5,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(rep["verdict"], "DIVERGENCE_PULSE_FILTERED")
            self.assertFalse(rep["cmp_pin_tripped"])
            self.assertFalse(rep["hardware_tz_ost_latched"])
            self.assertTrue(rep["invariants_ok"])
            self.assertEqual(rep["shoot_through_samples"], 0)
            self.assertEqual(rep["adc_overruns"], 0)
            # Verify steady regulation around 48 V thanks to feedforward pi_int initialization.
            self.assertGreaterEqual(rep["tier2_extrema"]["v_out_min_v"], 42.0)
            self.assertLessEqual(rep["tier2_extrema"]["v_out_max_v"], 52.0)
            self.assertGreater(rep["tier2_extrema"]["red_min_ns"], 150.0)
            self.assertGreater(rep["tier2_extrema"]["fed_min_ns"], 150.0)

            # Verify generated handoff.wfs with headless tools/analyze_wfs.py CLI.
            wfs = ho_out / "handoff.wfs"
            self.assertTrue(wfs.is_file())
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "analyze_wfs.py"), "--json", "--gate-pair", "pwm_h,pwm_l", str(wfs)],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            analysis = json.loads(proc.stdout)
            self.assertEqual(analysis["gate_pairs"][0]["shoot_through_samples"], 0)
            self.assertAlmostEqual(analysis["gate_pairs"][0]["switching_freq_hz"], 50_000.0, delta=500.0)
            for sig in ("v_out", "i_l", "v_sw", "pwm_h", "pwm_l", "fault_pin", "tz_ost"):
                self.assertIn(sig, rep["wfs_signals"])

    def test_pulse_200ns_latched_by_hardware_missed_by_omit_trip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = proj.read(HERE / "system" / "chain_demo" / "cases.json")
            case = dict(cases["pin_recovery"])
            case["inputs"] = [
                [0, "request", 1],
                [350_002_333, "pin", 1],
                [350_002_533, "pin", 0],
                [370_000_000, "reset", 1],
                [410_000_000, "request", 0],
                [425_000_000, "reset", 0],
                [430_000_000, "request", 1],
            ]
            _, t1_out = self._run_tier1(root, defines=["OMIT_TRIP"], cases={"pin_200ns": case})
            ho_out = root / "ho_200ns"
            rc, rep = handoff.run_handoff(
                t1_out,
                "pin_200ns",
                ho_out,
                trigger_ns=350_002_333,
                pre_ms=0.5,
                post_ms=1.5,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(rep["verdict"], "DIVERGENCE_HW_LATCHED_SW_MISSED")
            self.assertTrue(rep["cmp_pin_tripped"])
            self.assertTrue(rep["hardware_tz_ost_latched"])
            self.assertEqual(rep["shoot_through_samples"], 0)
            self.assertEqual(rep["adc_overruns"], 0)
            self.assertGreater(rep["tier2_extrema"]["tz_ost_t_s"], 0.0005)
            self.assertTrue((ho_out / "handoff_report.html").is_file())
            self.assertTrue((ho_out / "handoff_snapshot.json").is_file())


if __name__ == "__main__":
    unittest.main()
