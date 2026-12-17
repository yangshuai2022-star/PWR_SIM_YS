"""Host C scheduler, timing, hybrid and process-snapshot regressions."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from run_runtime import LI, HERE, build, compare, read_run
import snapshot
import system_test


class RuntimeTests(unittest.TestCase):
    def test_order_overflow_nested_and_long_run(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp)/'clock'
            build('test_clock.c',exe)
            self.assertIn(b'calls=51120000',subprocess.check_output([exe]))

    def test_comparator_between_samples(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp)/'guard'
            build('examples/guard.c',exe)
            self.assertEqual(subprocess.check_output([exe]).decode().strip(),
                             'rise_ns=3000 fall_ns=4501 samples=2 adc_high=0 latch=1')

    def test_switch_and_async(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp)/'cascade'
            build('examples/cascade.c',exe)
            hybrid, stats = read_run(exe,2,30)
            self.assertEqual(stats, dict(a=1320,b=550,writes=1870,late=0,
                                         preemptions=110,overrun=0))
            marks = {r['event']:r for r in hybrid if r['event'] in
                     ('trip','clear_pin','reset')}
            self.assertEqual([int(marks[n]['tick']) for n in ('trip','clear_pin','reset')],
                             [720137,720227,726000])
            self.assertEqual(marks['clear_pin']['latch'],'1')
            self.assertTrue(all(float(r[q]) == 0 for r in hybrid if r['latch']=='1'
                                for q in ('q1','q2')))
            self.assertEqual(next(r['tick'] for r in hybrid if r['state']=='1'),'723000')
            self.assertFalse(any(r['pin']=='1' and r['event'].startswith('zero') for r in hybrid))
            changes = [r for r in hybrid if r['event'] in ('before_model','model')]
            self.assertEqual([r['switched'] for r in changes],list('0110'))
            for a,b in zip(changes[::2],changes[1::2]):
                for key in ('tick','i1','i2','vbus','vout','shadow1','shadow2'):
                    self.assertEqual(a[key],b[key])
            full, _ = read_run(exe,1,30)
            fine, _ = read_run(exe,2,15)
            self.assertLess(compare(hybrid,full)['vout'],0.31)
            self.assertLess(compare(hybrid,fine)['vout'],0.002)

    def test_history_mismatch(self):
        cases = [dict(duration_ms=50, events=[dict(ms=0,vac=v),dict(ms=10,pw=1)])
                 for v in (220,221)]
        with self.assertRaises(ValueError):
            snapshot.split(cases,600)
        with self.assertRaises(ValueError):
            snapshot.split(cases[:1],599)

    @unittest.skipUnless(os.name == 'posix', 'POSIX fork only')
    def test_snapshot_isolation(self):
        fw=Path(os.environ.get('LI_FIRMWARE',HERE.parents[2]/'LI_1K6_TPPFC'))
        if not (fw/'app/src/pwr_ctrl.c').is_file():
            self.skipTest('needs LI firmware')
        with TemporaryDirectory() as tmp:
            exe=Path(tmp)/'li'
            subprocess.run(['sh', LI/'build.sh', exe],check=True,
                           env=dict(os.environ,LI_SYSTEM_SIL='1',LI_FORK='1'))
            cases=[dict(duration_ms=2300, relay_release_ticks=600, plant={'load_mode':'CC'},
                        events=[dict(ms=0),dict(ms=10,pw=1),dict(ms=1700,load=800),
                                dict(ms=2000,**ev),dict(ms=2100,reset=1)])
                   for ev in [dict(trip=1),dict(t1=96),dict(pw=0),dict(trip=1)]]
            expected=[subprocess.check_output([exe],input=system_test.encode(c).encode())
                      for c in cases]
            self.assertEqual(snapshot.batch(exe,cases,120000),expected)
            self.assertEqual(len(set(expected)),3)
            table=Path(tmp)/'table'
            subprocess.run(['sh',LI/'build.sh',table],check=True,
                           env=dict(os.environ,LI_SYSTEM_SIL='1',LI_FORK='1',LI_TABLE='1'))
            self.assertEqual(snapshot.batch(table,cases,120000),expected)


if __name__ == '__main__':
    unittest.main()
