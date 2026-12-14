"""End-to-end MCP tests for R20 (sim_system_explore) and R21 (sim_system_handoff)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SIL = ROOT / "tools/system_sil"
HAS_SCHEMA = importlib.util.find_spec("jsonschema") is not None


@unittest.skipUnless(HAS_SCHEMA, "requires sim-ys[mcp]")
class SilR20R21McpTests(unittest.TestCase):
    def setUp(self):
        from tools.sil_service.service import call

        self.call = call
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.store = self.base / "runs"
        self.fw = self.base / "fw"
        self.config = self.base / "cfg"
        shutil.copytree(SIL / "system/chain_demo", self.fw)
        self.ws = {"root": str(self.fw), "config": str(self.config), "compile": True, "execute": True}
        env = patch.dict(
            os.environ,
            SIM_YS_RUN_ROOT=str(self.store),
            SIM_YS_WORKSPACES=json.dumps({"demo": self.ws}),
        )
        env.start()
        self.addCleanup(env.stop)

    def _prepare_omit_trip(self) -> tuple[str, str]:
        subprocess.run(
            [sys.executable, str(SIL / "project.py"), "init", str(self.fw), "--out", str(self.config)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        p_path = self.config / "project.json"
        p_doc = json.loads(p_path.read_text(encoding="utf8"))
        p_doc["defines"] = ["OMIT_TRIP"]
        p_path.write_text(json.dumps(p_doc, indent=2), encoding="utf8")

        cases = json.loads((self.fw / "cases.json").read_text(encoding="utf8"))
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
        (self.config / "cases.json").write_text(json.dumps({"pin_recovery": base}, indent=2), encoding="utf8")

        caps = self.call("sim_capabilities", {})
        self.assertEqual(caps["outcome"], "OK")
        insp = self.call("sim_project_inspect", {"workspace_id": "demo"})
        self.assertEqual(insp["outcome"], "OK")
        prep = self.call(
            "sim_system_prepare",
            {
                "project_id": insp["data"]["project_id"],
                "source_sha256": insp["data"]["source_sha256"],
                "mode": "audit",
                "request_key": "prep_r20_r21",
            },
        )
        self.assertEqual(prep["outcome"], "OK", prep)
        self.assertEqual(prep["data"]["status"], "READY", prep)
        return prep["data"]["plan_id"], prep["data"]["plan_sha256"]

    @unittest.skipUnless(os.getenv("SIM_YS_TEST_GCC"), "requires GNU GCC and pycparser")
    def test_explore_inspect_and_handoff_mcp_chain_and_idempotency(self):
        plan_id, plan_sha = self._prepare_omit_trip()
        explore_args = {
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "request_key": "exp_bracket_1",
            "base_case_id": "pin_recovery",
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
        exp = self.call("sim_system_explore", explore_args)
        self.assertEqual(exp["outcome"], "OK", exp)
        ed = exp["data"]
        run_id = ed["run_id"]
        self.assertGreater(ed["fail_count"], 0)
        self.assertTrue(ed["brackets"])
        self.assertTrue(ed["shrunk_cases"])
        self.assertTrue(ed["selected_case_ids"])
        self.assertTrue((self.store / ed["replay_suite_ref"]).is_file())
        self.assertTrue((self.store / ed["report_ref"]).is_file())
        self.assertTrue((self.store / ed["manifest_ref"]).is_file())

        # Explore idempotency & parameter conflict.
        self.assertEqual(self.call("sim_system_explore", explore_args)["data"]["run_id"], run_id)
        self.assertEqual(
            self.call("sim_system_explore", dict(explore_args, max_runs=16))["code"],
            "IDEMPOTENCY_CONFLICT",
        )

        # Inspect first violation on the failing case (c_000).
        fail_case = "c_000" if "c_000" in ed["selected_case_ids"] else ed["shrunk_cases"][0]["shrunk_case_id"]
        ev = self.call("sim_inspect_event", {"run_id": run_id, "case_id": fail_case, "first_violation": True})
        self.assertEqual(ev["outcome"], "OK", ev)
        self.assertIn(ev["data"]["event_verdict"], ("FAIL", "INCONCLUSIVE"))

        # Hand off failing Tier 1 window to Tier 2 Switching + DSP Peripheral SIL.
        ho_args = {
            "run_id": run_id,
            "case_id": fail_case,
            "request_key": "handoff_1",
            "pre_ms": 0.5,
            "post_ms": 1.5,
        }
        ho = self.call("sim_system_handoff", ho_args)
        self.assertEqual(ho["outcome"], "OK", ho)
        hd = ho["data"]
        self.assertEqual(hd["verdict"], "DIVERGENCE_HW_LATCHED_SW_MISSED")
        self.assertTrue(hd["hardware_tz_ost_latched"])
        self.assertTrue(hd["cmp_pin_tripped"])
        self.assertEqual(hd["shoot_through_samples"], 0)
        self.assertEqual(hd["adc_overruns"], 0)
        self.assertEqual(hd["scope"], "TIER2_SWITCHING_PERIPHERAL")
        self.assertTrue((self.store / hd["wfs_ref"]).is_file())
        self.assertTrue((self.store / hd["report_ref"]).is_file())
        self.assertTrue((self.store / hd["manifest_ref"]).is_file())

        # Handoff idempotency & parameter conflict.
        self.assertEqual(self.call("sim_system_handoff", ho_args)["data"]["handoff_id"], hd["handoff_id"])
        self.assertEqual(
            self.call("sim_system_handoff", dict(ho_args, post_ms=2.5))["code"],
            "IDEMPOTENCY_CONFLICT",
        )

        # Calling sim_inspect_event on a handoff_id is cleanly blocked without crashing.
        blocked_ev = self.call("sim_inspect_event", {"run_id": hd["handoff_id"], "case_id": fail_case, "first_violation": True})
        self.assertEqual(blocked_ev["outcome"], "BLOCKED", blocked_ev)
        self.assertEqual(blocked_ev["code"], "NO_TRACE", blocked_ev)

    def test_disable_sil_keeps_strictly_8_legacy_tools(self):
        env = dict(os.environ, SIM_YS_DISABLE_SIL="1", PYTHONPATH=str(ROOT))
        code = (
            "import json; from mcp.sim_ys_mcp import tools_impl as m; "
            "print(json.dumps(sorted(t['name'] for t in m.TOOL_SCHEMAS)))"
        )
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
        names = json.loads(proc.stdout.strip())
        self.assertEqual(len(names), 8, names)
        self.assertNotIn("sim_system_explore", names)
        self.assertNotIn("sim_system_handoff", names)

        env_full = dict(os.environ, PYTHONPATH=str(ROOT))
        env_full.pop("SIM_YS_DISABLE_SIL", None)
        proc_full = subprocess.run([sys.executable, "-c", code], env=env_full, capture_output=True, text=True, check=True)
        full_names = json.loads(proc_full.stdout.strip())
        self.assertEqual(len(full_names), 15, full_names)
        self.assertIn("sim_system_explore", full_names)
        self.assertIn("sim_system_handoff", full_names)


if __name__ == "__main__":
    unittest.main()
