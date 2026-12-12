import unittest

from inspector import inspect_trace


def row(tick, count, **values):
    base = dict(tick=tick, window_n=count, state=6, enable=1, trip=0, contact=1,
                fault=0, relay=1, pw=1, mean_v=400.0, min_v=399.0, max_v=401.0, peak_a=8.0)
    base.update(values)
    return base


class InspectorTests(unittest.TestCase):
    def test_finds_earliest_faults_and_split_window_mean(self):
        rows = [
            row(2999, 3000, mean_v=395.0, min_v=390.0),
            row(5999, 3000, mean_v=405.0, max_v=410.0),
            row(8999, 3000, state=0, contact=0, mean_v=400.0, peak_a=12.0,
                enable_after=1, duty=.75, state_before=6, vbus_v=400.0),
            row(11999, 3000, state=0, contact=0, mean_v=400.0),
        ]
        case = dict(duration_ms=200, path=[6, 0], checks=[[150, dict(state=0, enable=1)]],
                    windows=[dict(start_ms=0, end_ms=100, mean_v=[400.5, 401.0])])
        result = inspect_trace(rows, case)
        self.assertEqual([item['kind'] for item in result['findings']],
                         ['mean_out_of_range', 'enable_without_contact', 'enabled_in_inhibited_state'])
        self.assertEqual(result['findings'][0]['mean_v'], 400.0)
        inhibited = result['findings'][-1]
        self.assertEqual(inhibited['enable_after'], 1)
        self.assertEqual(inhibited['duty'], .75)
        self.assertEqual(result['metrics'], dict(max_v=410.0, min_v=390.0, peak_a=12.0,
                                                  worst_mean_error_v=0.5))

    def test_reports_checkpoint_and_rejects_gap(self):
        rows = [row(2999, 3000, state=5), row(5999, 3000, state=6)]
        case = dict(duration_ms=100, checks=[[90, dict(state=6)]])
        result = inspect_trace(rows, case)
        self.assertEqual(result['findings'][0]['kind'], 'checkpoint')
        self.assertEqual(result['findings'][0]['tick'], 5400)
        with self.assertRaisesRegex(ValueError, 'trace windows'):
            inspect_trace([row(2999, 3000), row(6000, 3000)], dict(duration_ms=100))

    def test_rejects_partial_mean_window(self):
        rows = [row(8999, 9000), row(11999, 3000)]
        case = dict(duration_ms=200,
                    windows=[dict(start_ms=0, end_ms=100, mean_v=[399.0, 401.0])])
        with self.assertRaisesRegex(ValueError, 'partial mean window'):
            inspect_trace(rows, case)


if __name__ == '__main__':
    unittest.main()
