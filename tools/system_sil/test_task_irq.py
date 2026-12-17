"""Bounded Host interrupt registration, masking and pending behavior."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import project_irq


def config():
    return {
        "schedule_mode": "mcu",
        "tasks": {"fast": ["FastISR", []], "slow": ["SlowISR", []]},
        "periods_ns": {"fast": 1000, "slow": 10000},
        "irq": {
            "register": "BoardRegister",
            "enable": "BoardEnable",
            "disable": "BoardDisable",
            "global_enable": "IrqOn",
            "global_disable": "IrqOff",
            "channels": {"fast": 7, "slow": 3},
        },
    }


class IrqTests(unittest.TestCase):
    def test_rejects_incomplete_or_ambiguous_contract(self):
        base = config()
        changes = [
            {"schedule_mode": "behavior"},
            {"tasks": {"fast": ["FastISR", ["context"]]}},
            {"irq": dict(base["irq"], channels={})},
            {"irq": dict(base["irq"], channels={"unknown": 7})},
            {"irq": dict(base["irq"], channels={"fast": 7, "slow": 7})},
            {"irq": dict(base["irq"], register="BoardEnable")},
        ]
        for change in changes:
            with self.subTest(change=change):
                candidate = dict(base, **change)
                with self.assertRaises(ValueError):
                    project_irq.validate(candidate)

        partial = dict(base, tasks=dict(base["tasks"], background=["Background", []]),
                       priority={"fast": 5, "slow": 1, "background": 8})
        self.assertEqual([x["name"] for x in project_irq.validate(partial)], ["slow", "fast"])
        self.assertIn("sil_irq_order[2] = {3,7}", project_irq.generate(partial))

    def test_registration_mask_pending_coalescing_and_nested_enable(self):
        cfg = config()
        generated = project_irq.generate(cfg)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "board.h").write_text(
                "void FastISR(void); void SlowISR(void);\n"
                "void BoardRegister(unsigned,void(*)(void));\n"
                "void BoardEnable(unsigned); void BoardDisable(unsigned);\n"
                "void IrqOn(void); void IrqOff(void);\n",
                encoding="utf8",
            )
            (root / "generated.c").write_text(
                '#include "board.h"\n' + generated + "\n"
                "int main(void) {\n"
                " BoardRegister(7,FastISR); BoardRegister(3,SlowISR);\n"
                " BoardEnable(7); BoardEnable(3); IrqOn(); sil_irq_check();\n"
                " BoardDisable(7); sil_irq_raise(7); sil_irq_raise(7); BoardEnable(7);\n"
                " IrqOff(); sil_irq_raise(3); sil_irq_raise(7); IrqOn();\n"
                " sil_irq_raise(7); return 0;\n}\n",
                encoding="utf8",
            )
            (root / "firmware.c").write_text(
                '#include "board.h"\n'
                "static unsigned fast_calls;\n"
                "void FastISR(void) { if (++fast_calls == 3) { IrqOff(); BoardDisable(3); IrqOn(); BoardEnable(3); } }\n"
                "void SlowISR(void) {}\n",
                encoding="utf8",
            )
            exe = root / "irq"
            subprocess.run(
                [os.environ.get("CC", "cc"), "-std=c99", "-Wall", "-Wextra", "-Werror",
                 root / "generated.c", root / "firmware.c", "-o", exe],
                check=True,
            )
            report = root / "irq.json"
            subprocess.run([exe], env=dict(os.environ, SIM_YS_IRQ_REPORT=str(report)), check=True)
            stats = json.loads(report.read_text())
            self.assertEqual(stats["error"], 0)
            self.assertEqual(stats["tasks"]["fast"], {
                "channel": 7, "raised": 4, "calls": 3, "pending": 0, "coalesced": 1
            })
            self.assertEqual(stats["tasks"]["slow"], {
                "channel": 3, "raised": 1, "calls": 1, "pending": 0, "coalesced": 0
            })

    def test_wrong_registered_handler_fails_before_running(self):
        generated = project_irq.generate(config())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "bad.c"
            source.write_text(
                "void FastISR(void){} void SlowISR(void){} void Wrong(void){}\n" + generated +
                "int main(void){BoardRegister(7,Wrong);BoardRegister(3,SlowISR);"
                "BoardEnable(7);BoardEnable(3);IrqOn();sil_irq_check();return 0;}\n",
                encoding="utf8",
            )
            exe = root / "bad"
            subprocess.run([os.environ.get("CC", "cc"), "-std=c99", "-Wall", "-Wextra", "-Werror",
                            source, "-o", exe], check=True)
            run = subprocess.run([exe], capture_output=True, text=True)
            self.assertEqual(run.returncode, 2)
            self.assertIn("registration mismatch", run.stderr)


if __name__ == "__main__":
    unittest.main()
