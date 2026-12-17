import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import project as p
import project_context as context


class ContextAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.firmware = p.SYSTEM / "context_demo"
        self.cfg = json.loads((self.firmware / "profile.json").read_text())

    def test_discovery_and_generation_are_bounded_and_deterministic(self):
        scan = p.scan.inspect(self.firmware)
        found = context.discover(self.firmware, scan, self.cfg)
        self.assertEqual(found["issues"], [])
        self.assertEqual(found["context"], {"type": "PowerNode", "object": "g_power_node"})
        before = {x.name: p.digest(x) for x in self.firmware.iterdir() if x.is_file()}
        a, b = self.base / "a", self.base / "b"
        b.mkdir()
        context.generate(self.firmware, self.cfg, a)
        context.generate(self.firmware, self.cfg, b)
        for name in ("generated_port.c", "virtual_hal.c", "virtual_hal.h"):
            self.assertEqual((a / name).read_bytes(), (b / name).read_bytes())
        self.assertEqual(before, {x.name: p.digest(x) for x in self.firmware.iterdir() if x.is_file()})
        port = (a / "generated_port.c").read_text()
        self.assertIn("FirmwareStart(&g_power_node)", port)
        self.assertIn("sil_hal_dispatch(5u,&g_power_node)", port)
        self.assertIn("g_power_node.target_code*0.015625", port)
        self.assertNotIn('#include "context_controller.c"', port)

    def test_sample_conversion_needs_explicit_scale_and_clips_boundaries(self):
        for key in ("gain", "unit", "round", "min", "max"):
            cfg = copy.deepcopy(self.cfg)
            del cfg["context_adapter"]["samples"]["bus_v"][key]
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "bus_v"):
                    context.generate(self.firmware, cfg, self.base / key)
        self.assertEqual(context.quantize(-1.0, self.cfg["context_adapter"]["samples"]["bus_v"]), 0)
        self.assertEqual(context.quantize(500.0, self.cfg["context_adapter"]["samples"]["bus_v"]), 4095)
        self.assertEqual(context.quantize(900.0, self.cfg["context_adapter"]["samples"]["bus_v"]), 4095)

    def test_output_units_polarity_and_context_type_are_checked(self):
        bad = []
        cfg = copy.deepcopy(self.cfg)
        cfg["context_adapter"]["outputs"]["shift"]["unit"] = "percent"
        bad.append((cfg, "shift"))
        cfg = copy.deepcopy(self.cfg)
        cfg["context_adapter"]["outputs"]["pfc_enable"]["polarity"] = "inverted"
        bad.append((cfg, "pfc_enable"))
        cfg = copy.deepcopy(self.cfg)
        cfg["context_adapter"]["context"]["type"] = "OtherType"
        bad.append((cfg, "OtherType"))
        for cfg, message in bad:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    context.generate(self.firmware, cfg, self.base / message)

    def test_paths_comments_integer_ranges_and_q15_scale_are_checked(self):
        for field, value in (("header", "context_controller.c"),
                             ("header", "../context_controller.h"),
                             ("hal_header", "board_hal.h\n#include \"bad.c\"")):
            cfg = copy.deepcopy(self.cfg)
            cfg["context_adapter"][field] = value
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    context.generate(self.firmware, cfg, self.base / (field + str(len(value))))
        cfg = copy.deepcopy(self.cfg)
        cfg["context_adapter"]["samples"]["bus_v"]["max"] = 70000
        with self.assertRaisesRegex(ValueError, "uint16_t"):
            context.generate(self.firmware, cfg, self.base / "sample-range")
        cfg = copy.deepcopy(self.cfg)
        cfg["context_adapter"]["outputs"]["shift"]["gain"] = 0.01
        with self.assertRaisesRegex(ValueError, "q15"):
            context.generate(self.firmware, cfg, self.base / "shift-scale")
        root = self.base / "commented"
        shutil.copytree(self.firmware, root)
        header = root / "context_controller.h"
        header.write_text(header.read_text().replace("extern PowerNode g_power_node;",
                                                     "/* extern PowerNode g_power_node; */"))
        with self.assertRaisesRegex(ValueError, "extern"):
            context.generate(root, self.cfg, self.base / "commented-out")

    def test_ambiguous_or_hidden_context_is_blocked(self):
        root = self.base / "firmware"
        shutil.copytree(self.firmware, root)
        source = root / "context_controller.c"
        source.write_text(source.read_text().replace("PowerNode g_power_node;", "static PowerNode g_power_node;"))
        with self.assertRaisesRegex(ValueError, "g_power_node"):
            context.generate(root, self.cfg, self.base / "hidden")
        source.write_text(source.read_text().replace("static PowerNode g_power_node;", "PowerNode g_power_node;\nPowerNode g_power_node;"))
        with self.assertRaisesRegex(ValueError, "唯一"):
            context.generate(root, self.cfg, self.base / "duplicate")

    def test_generated_sources_build_and_run_independent_expectations(self):
        out = self.base / "generated"
        context.generate(self.firmware, self.cfg, out)
        exe = self.base / "context-sil"
        cmd = [
            "cc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
            "-I", str(p.SYSTEM), "-I", str(self.firmware), "-I", str(out),
            str(p.SYSTEM / "chain_runner.c"), str(out / "generated_port.c"),
            str(out / "virtual_hal.c"), str(self.firmware / "context_controller.c"),
            "-lm", "-o", str(exe),
        ]
        subprocess.run(cmd, check=True)
        case = json.loads((self.firmware / "cases.json").read_text())["context_lifecycle"]
        trace = self.base / "trace"
        trace.mkdir()
        p.chain(exe, self.cfg["periods_ns"], case, trace, 5000)
        rows = list(p.life.read(trace))
        errors, states = p.verify(self.cfg, case, rows)
        self.assertEqual(errors, [])
        self.assertEqual(states, case["path"])
        self.assertEqual([(r["gate"], r["latched"]) for r in rows if r["event"] in ("trip", "clear")],
                         [(0, 1), (0, 1)])
        at_stop = [r for r in rows if r["ns"] == 650000000]
        self.assertEqual((at_stop[0]["event"], at_stop[0]["system"], at_stop[0]["gate"]),
                         ("request", 44, 1))
        self.assertEqual((at_stop[-1]["system"], at_stop[-1]["gate"]), (2, 0))

    def test_trip_macro_and_callback_registration_have_negative_controls(self):
        for define, expected in (("OMIT_CONTEXT_TRIP", "clear"),
                                 ("DUPLICATE_CONTEXT_CALLBACK", "duplicate callback")):
            out = self.base / (define + "-generated")
            context.generate(self.firmware, self.cfg, out)
            exe = self.base / define
            cmd = [
                "cc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-D" + define,
                "-I", str(p.SYSTEM), "-I", str(self.firmware), "-I", str(out),
                str(p.SYSTEM / "chain_runner.c"), str(out / "generated_port.c"),
                str(out / "virtual_hal.c"), str(self.firmware / "context_controller.c"),
                "-lm", "-o", str(exe),
            ]
            subprocess.run(cmd, check=True)
            case = json.loads((self.firmware / "cases.json").read_text())["context_lifecycle"]
            trace = self.base / (define + "-trace")
            trace.mkdir()
            if define == "DUPLICATE_CONTEXT_CALLBACK":
                with self.assertRaises(subprocess.CalledProcessError) as raised:
                    p.chain(exe, self.cfg["periods_ns"], case, trace, 5000)
                self.assertNotEqual(raised.exception.returncode, 0)
            else:
                p.chain(exe, self.cfg["periods_ns"], case, trace, 5000)
                rows = list(p.life.read(trace))
                errors, _ = p.verify(self.cfg, case, rows)
                self.assertTrue(any(expected in error or "未保持" in error for error in errors))
                events = {r["event"]: r for r in rows if r["event"] in ("trip", "clear")}
                self.assertEqual((events["trip"]["gate"], events["trip"]["latched"]), (0, 0))
                self.assertEqual((events["clear"]["gate"], events["clear"]["latched"]), (1, 0))

    def test_reversed_declared_gate_polarity_is_caught_by_behavior_assertions(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["context_adapter"]["outputs"]["pfc_enable"]["polarity"] = "active_low"
        out = self.base / "active-low-generated"
        context.generate(self.firmware, cfg, out)
        exe = self.base / "active-low"
        subprocess.run([
            "cc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
            "-I", str(p.SYSTEM), "-I", str(self.firmware), "-I", str(out),
            str(p.SYSTEM / "chain_runner.c"), str(out / "generated_port.c"),
            str(out / "virtual_hal.c"), str(self.firmware / "context_controller.c"),
            "-lm", "-o", str(exe),
        ], check=True)
        case = json.loads((self.firmware / "cases.json").read_text())["context_lifecycle"]
        trace = self.base / "active-low-trace"
        trace.mkdir()
        p.chain(exe, cfg["periods_ns"], case, trace, 5000)
        errors, states = p.verify(cfg, case, list(p.life.read(trace)))
        self.assertTrue(errors)
        self.assertNotIn(44, states)

    def test_unmapped_hal_call_is_blocked(self):
        root = self.base / "unmapped"
        shutil.copytree(self.firmware, root)
        source = root / "context_controller.c"
        source.write_text(source.read_text().replace("void FirmwareStart(PowerNode *node)\n{",
                                                     "void BoardUnknown(void);\nvoid FirmwareStart(PowerNode *node)\n{\n    BoardUnknown();"))
        with self.assertRaisesRegex(ValueError, "BoardUnknown"):
            context.generate(root, self.cfg, self.base / "unmapped-out")


if __name__ == "__main__":
    unittest.main()
