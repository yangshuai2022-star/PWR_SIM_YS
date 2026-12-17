import json
import sys
import unittest
from pathlib import Path

LI = Path(__file__).resolve().parents[2] / 'user_config/projects/li_1k6_tppfc'
sys.path.insert(0, str(LI))
from exploration_cases import continuous, grid
from run_r9 import voltage_boundary
from system_test import encode


class ExplorationTests(unittest.TestCase):
    def setUp(self):
        self.profile = json.loads((LI / 'exploration.json').read_text())

    def test_final_edge_preserves_earlier_history(self):
        before = continuous(2, 12)
        after = continuous(2, 13)
        self.assertEqual(before['events'][:-1], after['events'][:-1])
        self.assertEqual(before['events'][-1]['ms'], 39000)
        self.assertEqual(after['events'][-1]['offset_ticks'], 13)
        self.assertEqual(before['path'].count(6), 10)
        self.assertFalse(any(a == b for a, b in zip(before['path'], before['path'][1:])))
        self.assertEqual(len(before['windows']), 6)
        encode(after)

    def test_grid_includes_both_run_and_latched_fault(self):
        targets = set()
        for name, case in grid(self.profile):
            with self.subTest(name=name):
                encode(case)
                target = case['checks'][-1][1]['state']
                targets.add(target)
                if target == 7:
                    self.assertFalse(case.get('windows'))
        self.assertEqual(targets, {6, 7})

    def test_outcome_bracket_uses_observations(self):
        def run(name, case):
            encode(case)
            trip = case['events'][-2]['vac'] < 57
            return dict(final_state=7 if trip else 6, final_fault=int(trip), findings=[])

        brackets = voltage_boundary(self.profile, run)
        self.assertEqual(len(brackets), len(self.profile['loads_w']))
        for pair in brackets:
            self.assertEqual(pair['status'], 'bracketed')
            self.assertEqual((pair['low']['vrms'], pair['high']['vrms']), (56, 57))

    def test_distinct_fault_between_grid_fault_and_run(self):
        def run(name, case):
            volts = case['events'][-2]['vac']
            fault = 1 if volts < 34 else 10 if volts < 76 else 0
            return dict(final_state=7 if fault else 6, final_fault=fault, findings=[])

        self.profile['loads_w'] = [1200]
        pairs = voltage_boundary(self.profile, run)
        self.assertEqual([(p['low']['vrms'], p['high']['vrms']) for p in pairs],
                         [(33, 34), (75, 76)])
