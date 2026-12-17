import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

LI = Path(__file__).resolve().parents[2] / 'user_config/projects/li_1k6_tppfc'
sys.path.insert(0, str(LI))
from run_r11 import scenario
from run_r9 import build, simulate
from system_test import encode


class ReleaseSearchTests(unittest.TestCase):
    point = dict(vac_v=34, load_w=800, phase_tick=861, duration_ms=200, history='cold')

    def test_legacy_header_and_tick_validation(self):
        case = scenario(self.point, 501)
        self.assertEqual(encode(case).splitlines()[0], '312000 0 1 900 501 132861')
        del case['relay_release_ticks']
        self.assertEqual(encode(case).splitlines()[0], '312000 900 1')
        for invalid in (True, 0, -1, 1.2, 3600001):
            with self.assertRaisesRegex(ValueError, 'relay_release_ticks'):
                encode(dict(case, relay_release_ticks=invalid))

    def test_shift_changes_only_restore(self):
        original = scenario(self.point, 900)
        shifted = scenario(self.point, 900, -22)
        self.assertEqual(original['events'][:-2], shifted['events'][:-2])
        self.assertEqual(shifted['restore_tick'], original['restore_tick'] - 22)
        self.assertEqual(shifted['events'][-2]['offset_ticks'], 59)

    @unittest.skipUnless((Path(os.getenv('LI_FIRMWARE', LI.parents[3] / 'LI_1K6_TPPFC'))
                          / 'app/src/pwr_ctrl.c').is_file(), 'requires LI application sources')
    def test_contact_is_updated_before_plant_step(self):
        with TemporaryDirectory() as tmp:
            binary = build(Path(tmp), 'fast')
            base = scenario(self.point, 900)
            nominal = simulate(binary, base)
            command = nominal['post_event']['release']['command_tick']
            boundary = base['restore_tick'] - command
            for delta in (-1, 0, 1):
                report = simulate(binary, scenario(self.point, boundary + delta))
                self.assertEqual(report['command_sha256'], nominal['command_sha256'])
                post = report['post_event']
                self.assertEqual(post['release']['open_tick'], base['restore_tick'] + delta)
                self.assertEqual(post['release']['overlap_ticks'], max(0, delta))
                self.assertEqual(post['restore_context']['contact'], int(delta > 0))
                self.assertLess(post['release']['cycle_peak_tick'], base['restore_tick'] + 1200)
            restart = dict(self.point, history='restart')
            prefixes = {simulate(binary, scenario(restart, delay))['command_sha256']
                        for delay in (480, 900)}
            self.assertEqual(len(prefixes), 1)
