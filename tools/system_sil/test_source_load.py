"""R12 source-impedance and load-mode contracts for LI System SIL."""
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[2]
LI = ROOT / 'user_config/projects/li_1k6_tppfc'
sys.path.insert(0, str(LI))

from run_r11 import scenario
from run_r12 import make
from run_r9 import build, simulate
from system_test import encode


def base_case():
    return dict(duration_ms=10, events=[dict(ms=0)])


class SourceLoadEncodingTests(unittest.TestCase):
    def test_legacy_header_is_unchanged_without_plant(self):
        payload = encode(base_case())
        self.assertEqual(payload.splitlines()[0], '600 900 1')

    def test_rejects_invalid_plant_parameters(self):
        invalid = [
            dict(source_r_ohm=-.1),
            dict(source_l_uh=-.1),
            dict(source_r_ohm=math.nan),
            dict(source_l_uh=math.inf),
            dict(load_mode='constant'),
            dict(foldback_v=0),
            dict(foldback_v=400.1),
            dict(unknown=1),
        ]
        for plant in invalid:
            with self.subTest(plant=plant):
                with self.assertRaises(ValueError):
                    encode(dict(base_case(), plant=plant))

    def test_dynamic_step_stays_at_same_phase_when_restoration_moves(self):
        group = ('CP', .5, 200, 1200, 861, 'restart')
        a, b = (make(group, ticks) for ticks in (8701, 12000))
        self.assertEqual(a['events'][:-2], b['events'][:-2])
        step = a['events'][-3]
        self.assertEqual(step['load'], 1200)
        self.assertEqual(step['ms'] * 60 + step['offset_ticks'], a['disturbance_tick'] + 4800)
        self.assertEqual(a['recovery_end_tick'] - a['restore_tick'], 1199)
        with self.assertRaises(ValueError):
            make(group, 4800)

    def test_load_current_and_incremental_conductance(self):
        source = r"""
#include "li_load.h"
#include <stdio.h>
int main(void) {
    for (unsigned mode = 0; mode <= 2; ++mode) {
        LiLoad load = {mode, 200, 800};
        for (int v = 0; v <= 400; v += 100)
            printf("%.15g %.15g\n", v * li_load_g(&load, v), li_load_slope(&load, v));
    }
}
"""
        with TemporaryDirectory() as tmp:
            binary = Path(tmp) / 'load'
            subprocess.run(['cc', '-std=c99', '-I', LI, '-x', 'c', '-', '-lm', '-o', binary],
                           input=source, text=True, check=True)
            rows = subprocess.check_output([binary], text=True).splitlines()
        expected = [(v / 200, .005) for v in range(0, 401, 100)]
        expected += [(0, .01), (1, .01), (2, .01), (2, 0), (2, 0)]
        expected += [(0, .02), (2, .02), (4, .02), (8/3, -800/90000), (2, -.005)]
        self.assertEqual(len(rows), len(expected))
        for row, (current, slope) in zip(rows, expected):
            i, g = map(float, row.split())
            self.assertAlmostEqual(i, current)
            self.assertAlmostEqual(g, slope)

    @unittest.skipUnless((Path(os.getenv('LI_FIRMWARE', LI.parents[3] / 'LI_1K6_TPPFC'))
                          / 'app/src/pwr_ctrl.c').is_file(), 'requires LI application sources')
    def test_transient_ovp_visible_despite_final_run(self):
        group = ('R', 0, 0, 400, 861, 'restart')
        case = make(group, 260 * 60)
        with TemporaryDirectory() as tmp:
            binary = build(Path(tmp), 'fast')
            report = simulate(binary, case)
            control = simulate(binary, make(group, 260 * 60, vac=220))
            plain = simulate(binary, dict(case, observe_ovp=False))
        self.assertEqual((report['final_state'], report['final_fault']), (6, 0))
        self.assertEqual(control['ovp_edges'], [])
        self.assertEqual(report['transitions'], plain['transitions'])
        self.assertEqual(report['post_event']['max_v'], plain['post_event']['max_v'])
        self.assertEqual([state for tick, state in report['ovp_edges']], [1, 2, 0])
        self.assertGreater(report['ovp_edges'][0][0], case['restore_tick'])

    @unittest.skipUnless((Path(os.getenv('LI_FIRMWARE', LI.parents[3] / 'LI_1K6_TPPFC'))
                          / 'app/src/pwr_ctrl.c').is_file(), 'requires LI application sources')
    def test_zero_impedance_r_preserves_legacy_and_cc_cp_remain_finite(self):
        point = dict(vac_v=34, load_w=800, phase_tick=861, duration_ms=200, history='cold')
        nominal = scenario(point, 900)
        zero_r = dict(nominal, plant=dict(source_r_ohm=0, source_l_uh=0,
                                          load_mode='R', foldback_v=200))
        cc = dict(nominal, plant=dict(source_r_ohm=.2, source_l_uh=100,
                                      load_mode='CC', foldback_v=200))
        cp = dict(nominal, plant=dict(source_r_ohm=.2, source_l_uh=100,
                                      load_mode='CP', foldback_v=200))
        with TemporaryDirectory() as temporary:
            binary = build(Path(temporary), 'fast')
            legacy = simulate(binary, nominal)
            zero = simulate(binary, zero_r)
            self.assertEqual(zero['trace_sha256'], legacy['trace_sha256'])
            for case in (cc, cp):
                report = simulate(binary, case)
                post = report['post_event']
                for metric in ('min_v', 'max_v', 'peak_a'):
                    self.assertTrue(math.isfinite(post[metric]), (case['plant']['load_mode'], metric))

    @unittest.skipUnless((Path(os.getenv('LI_FIRMWARE', LI.parents[3] / 'LI_1K6_TPPFC'))
                          / 'app/src/pwr_ctrl.c').is_file(), 'requires LI application sources')
    def test_source_resistance_reduces_r11_nominal_release_cycle_peak(self):
        point = dict(vac_v=34, load_w=800, phase_tick=861, duration_ms=200, history='cold')
        nominal = scenario(point, 900)
        zero_r = dict(nominal, plant=dict(source_r_ohm=0, source_l_uh=0,
                                          load_mode='R', foldback_v=200))
        resistive = dict(nominal, plant=dict(source_r_ohm=.5, source_l_uh=0,
                                             load_mode='R', foldback_v=200))
        with TemporaryDirectory() as temporary:
            binary = build(Path(temporary), 'fast')
            zero = simulate(binary, zero_r)['post_event']['release']['cycle_peak_a']
            limited = simulate(binary, resistive)['post_event']['release']['cycle_peak_a']
        self.assertLess(limited, zero)


if __name__ == '__main__':
    unittest.main()
