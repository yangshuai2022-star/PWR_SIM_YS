import unittest

from joint_metrics import joint_metrics


def row(tick, count, **values):
    base = dict(tick=tick, window_n=count, min_v=390.0, max_v=410.0, peak_a=8.0,
                state=5, pw=1, fault=0, vbus_v=400.0, enable=1, trip=0, contact=1,
                relay=1, mean_v=400.0)
    base.update(values)
    return base


class JointMetricsTests(unittest.TestCase):
    def test_reports_extrema_recovery_and_state_observations(self):
        rows = [
            row(2, 3, pw=1, vbus_v=398.0),
            row(5, 3, min_v=360.0, max_v=420.0, peak_a=18.0, state=7, fault=4),
            row(8, 3, min_v=380.0, max_v=405.0, peak_a=10.0, state=6),
        ]
        result = joint_metrics(rows, dict(disturbance_tick=2, restore_tick=5))
        self.assertEqual(result['min_v'], 360.0)
        self.assertEqual(result['min_v_ticks'], [3, 5])
        self.assertEqual(result['max_v'], 420.0)
        self.assertEqual(result['max_v_ticks'], [3, 5])
        self.assertEqual(result['peak_a'], 18.0)
        self.assertEqual(result['peak_a_ticks'], [3, 5])
        self.assertEqual(result['recovery'], dict(
            start_tick=6, min_v=380.0, min_v_ticks=[6, 8], max_v=405.0,
            max_v_ticks=[6, 8], peak_a=10.0, peak_a_ticks=[6, 8]))
        self.assertEqual(result['initial_bus'], dict(tick=2, v=398.0))
        self.assertEqual(result['first_fault'], dict(tick=5, code=4))
        self.assertEqual(result['run_return'], dict(tick=8, delay_ticks=3))

    def test_uses_exact_metric_locations_and_rejects_bad_events(self):
        rows = [
            row(2, 3, min_v_tick=1, max_v_tick=2, peak_a_tick=2),
            row(5, 3, min_v=360.0, max_v=420.0, peak_a=18.0,
                min_v_tick=4, max_v_tick=3, peak_a_tick=5),
            row(8, 3, state=6, min_v_tick=7, max_v_tick=8, peak_a_tick=6),
        ]
        result = joint_metrics(rows, dict(disturbance_tick=2, restore_tick=5))
        self.assertEqual(result['min_v_ticks'], [4, 4])
        self.assertEqual(result['max_v_ticks'], [3, 3])
        with self.assertRaisesRegex(ValueError, 'event sample'):
            joint_metrics(rows, dict(disturbance_tick=3, restore_tick=5))
        with self.assertRaisesRegex(ValueError, 'min_v_tick'):
            joint_metrics([row(2, 3, min_v_tick=9), row(5, 3, min_v_tick=4),
                           row(8, 3, min_v_tick=7)],
                          dict(disturbance_tick=2, restore_tick=5))

    def test_uses_last_on_edge_and_zero_delay_when_restore_is_running(self):
        rows = [
            row(2, 3, pw=0, vbus_v=0.0),
            row(5, 3, pw=1, vbus_v=123.0),
            row(8, 3, pw=1, vbus_v=300.0),
            row(11, 3, pw=1, state=6),
            row(14, 3, pw=1, state=6),
        ]
        result = joint_metrics(rows, dict(disturbance_tick=8, restore_tick=11))
        self.assertEqual(result['initial_bus'], dict(tick=5, v=123.0))
        self.assertEqual(result['run_return'], dict(tick=11, delay_ticks=0))

    def test_reports_isolated_release_and_restore_peak(self):
        rows = [
            row(2, 3, min_v_tick=1, max_v_tick=2, peak_a_tick=2),
            row(5, 3, min_v_tick=4, max_v_tick=3, peak_a_tick=5),
            row(7, 2, min_v_tick=6, max_v_tick=7, peak_a_tick=7),
            row(8, 1, relay=0, contact=1, peak_a=12.0,
                min_v_tick=8, max_v_tick=8, peak_a_tick=8),
            row(11, 3, relay=0, contact=0, peak_a=20.0,
                min_v_tick=9, max_v_tick=11, peak_a_tick=10),
        ]
        result = joint_metrics(rows, dict(disturbance_tick=2, restore_tick=8,
                                          relay_release_ticks=3))
        self.assertEqual(result['release'], dict(
            command_tick=8, open_tick=11, overlap_ticks=3, restore_peak_a=20.0,
            restore_peak_tick=10, restore_peak_ticks=[10, 10]))

    def test_supports_open_at_restore_and_no_release(self):
        exact = dict(min_v_tick=1, max_v_tick=1, peak_a_tick=1)
        open_rows = [
            row(2, 3, **exact), row(5, 3, min_v_tick=4, max_v_tick=3, peak_a_tick=5),
            row(7, 2, min_v_tick=6, max_v_tick=7, peak_a_tick=7),
            row(8, 1, relay=0, contact=0, min_v_tick=8, max_v_tick=8, peak_a_tick=8),
            row(11, 3, relay=0, contact=0, min_v_tick=9, max_v_tick=11, peak_a_tick=10),
        ]
        result = joint_metrics(open_rows, dict(disturbance_tick=2, restore_tick=8,
                                                relay_release_ticks=1))
        self.assertEqual(result['release']['open_tick'], 8)
        self.assertEqual(result['release']['overlap_ticks'], 0)
        no_release = [dict(item) for item in open_rows]
        for item in no_release:
            item['relay'] = 1
            item['contact'] = 1
        result = joint_metrics(no_release, dict(disturbance_tick=2, restore_tick=8,
                                                 relay_release_ticks=1))
        self.assertEqual(result['release']['command_tick'], None)
        self.assertEqual(result['release']['open_tick'], None)
        self.assertEqual(result['release']['overlap_ticks'], None)

    def test_rejects_unisolated_restore_for_release(self):
        rows = [
            row(2, 3, min_v_tick=1, max_v_tick=2, peak_a_tick=2),
            row(6, 4, min_v_tick=6, max_v_tick=3, peak_a_tick=6),
            row(8, 2, min_v_tick=8, max_v_tick=8, peak_a_tick=8),
            row(11, 3, min_v_tick=9, max_v_tick=11, peak_a_tick=10),
        ]
        with self.assertRaisesRegex(ValueError, 'restore isolation'):
            joint_metrics(rows, dict(disturbance_tick=2, restore_tick=8,
                                     relay_release_ticks=1))


if __name__ == '__main__':
    unittest.main()
