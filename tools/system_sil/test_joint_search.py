import csv
import io
import json
import os
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
import sys
import unittest

LI = Path(__file__).resolve().parents[2] / 'user_config/projects/li_1k6_tppfc'
sys.path.insert(0, str(LI))
from run_r10 import Point, brackets, extremes, initial_grid, make_case, peak_signature
from system_test import encode
from run_r9 import build
from joint_metrics import joint_metrics


class JointSearchTests(unittest.TestCase):
    def test_last_phase_tick_survives_history_and_encoding(self):
        p = Point(34, 800, 1199, 10, 'cold')
        a, b = (make_case(point._asdict()) for point in (p, p.paired()))
        self.assertEqual(b['restore_tick'] - a['restore_tick'], 180000)
        for case in (a, b):
            self.assertEqual(case['disturbance_tick'] % 1200, 1199)
            self.assertEqual(case['restore_tick'] - case['disturbance_tick'], 600)
            self.assertIn(' ' + str(case['disturbance_tick']) + '\n', encode(case))

    def test_coverage_and_duplicate_guard(self):
        profile = json.loads((LI / 'joint.json').read_text())
        grid = initial_grid(profile)
        self.assertEqual(len(grid), 1728)
        self.assertEqual(set(grid), {p.paired() for p in grid})
        profile['phase_tick'].append(0)
        with self.assertRaises(ValueError):
            initial_grid(profile)

    def test_compare_only_like_inputs_with_valid_run_precondition(self):
        def report(code, peak):
            return dict(findings=[], final_fault=code, final_state=7 if code else 6,
                        post_event=dict(min_v=200, max_v=400, peak_a=peak))

        low = Point(33, 800, 0, 200, 'cold')
        high = low._replace(vac_v=34)
        invalid = low._replace(vac_v=35)
        results = {low: report(1, 1), high: report(10, 2), low.paired(): report(0, 3),
                   invalid: dict(report(0, 99), findings=[dict(kind='checkpoint')])}
        self.assertEqual(brackets(results), [(low, high)])
        self.assertEqual(extremes(results)['peak_a'], low.paired())

    def test_reduction_preserves_fault_order_not_just_final_code(self):
        context = dict(state=7, fault=10, enable=0, contact=1, relay=0)

        def signature(fault_tick):
            post = dict(first_fault=dict(code=10, tick=fault_tick),
                        peak_a_ticks=[150, 150], peak_after_restore_ticks=50,
                        restore_context=context, peak_context=context)
            return peak_signature(dict(post_event=post, final_state=7, final_fault=10))

        self.assertEqual(signature(80), signature(90))
        self.assertNotEqual(signature(80), signature(110))
        self.assertNotEqual(signature(80), signature(170))

    @unittest.skipUnless((Path(os.getenv('LI_FIRMWARE', LI.parents[3] / 'LI_1K6_TPPFC'))
                          / 'app/src/pwr_ctrl.c').is_file(), 'requires LI application sources')
    def test_peak_is_local_to_post_event_and_matches_control_samples(self):
        with TemporaryDirectory() as tmp:
            trace = Path(tmp) / 'ticks.csv'
            binary = build(Path(tmp), 'fast')
            for volts in (180, 34):
                case = make_case(Point(volts, 800, 240, 200, 'cold')._asdict())
                env = dict(os.environ, LI_SYSTEM_TRACE=str(trace), LI_EXTREMA='1', LI_AUDIT_STOP='1')
                output = subprocess.check_output([binary], text=True, input=encode(case), env=env)
                rows = [{k: float(v) for k, v in row.items()}
                        for row in csv.DictReader(io.StringIO(output))]
                metrics = joint_metrics(rows, case)
                # End-of-tick current is the next tick's initial sample.
                with trace.open() as stream:
                    samples = csv.reader(stream)
                    header = next(samples)
                    current = header.index('i')
                    peak, tick = max((abs(float(row[current])), int(row[0]) - 1)
                                     for row in samples if int(row[0]) > case['disturbance_tick'] + 1)
                self.assertAlmostEqual(metrics['peak_a'], peak, places=5)
                self.assertLessEqual(metrics['peak_a_ticks'][0], tick)
                self.assertGreaterEqual(metrics['peak_a_ticks'][1], tick)
