"""Public-ABI integration smoke tests. The long phase and matrix checks run separately."""
import json
import tempfile
import unittest
from pathlib import Path
from run_ode import DEMO,build,check,execute,generate
from ode_audit import compare


class OdeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.out=Path(cls.temp.name)
        cls.exe,cls.p=build(DEMO,cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_real_wave(self):
        rows,s=execute(self.exe,self.p['case'],wave=True)
        self.assertEqual(sum(r['event']=='sample' for r in rows),s['accepted'])
        self.assertEqual(s['zeno'],0)
        self.assertEqual(check(rows,self.p['checks']),[])
        self.assertEqual(s['adc_hits'],0)
        self.assertTrue(s['max_ns']>100*s['min_ns'])

    def test_multiple_modes(self):
        for t in (2347,5000,5715,5727,13733,13900,14362,20000):
            with self.subTest(t=t):
                c=dict(self.p['case'],pulse_ns=t,half_width_ns=1)
                rows,s=execute(self.exe,c)
                errs,volts,amps=compare(rows,c)
                self.assertLess(max(errs.values()),1)
                self.assertEqual(sum(x['event']=='trip' for x in rows),1)
                self.assertEqual(sum(x['event']=='pin_clear' for x in rows),1)
                self.assertEqual(s['adc_hits'],int(t in (5000,20000)))

    def test_last_crest_before_stop(self):
        c=dict(self.p['case'],pulse_ns=4852,half_width_ns=1,end_ns=15500)
        rows,_=execute(self.exe,c)
        compare(rows,c)
        self.assertEqual(rows[-2]['event'],'crest')
        self.assertTrue(15499.99<float(rows[-2]['ns'])<15500)

    def test_subthreshold(self):
        c=dict(self.p['case'],noise_a=0.1)
        rows,_=execute(self.exe,c)
        self.assertFalse(any(int(x['latch']) for x in rows))
        self.assertIn('valley',[x['event'] for x in rows])

    def test_other_state_machine(self):
        # No changes to solver or example application. Distinct state numbers,
        # delayed boot, no-argument task and no auto-restart after trip.
        src=self.out/'other.c'
        src.write_text("""
static int step, latched;
void start(void){step=0; latched=0;}
void update(void){++step;}
void fast_fault(void){latched=1;}
int read_fault(void){return latched;}
int enable(void){return step>=3 && !latched;}
int status(void){return latched?91:(enable()?55:11);}
""")
        (self.out/'other.h').write_text(
            'void start(void), update(void), fast_fault(void); int read_fault(void), enable(void), status(void);')
        cfg=dict(sources=['other.c'],headers=['other.h'],bindings=dict(
            init='start',trip='fast_fault',task='update',task_args=[],
            state='status',permit='enable',latched='read_fault'))
        profile=self.out/'other.json'
        profile.write_text(json.dumps(cfg))
        exe,_=build(profile,self.out/'second')
        rows,_=execute(exe,dict(self.p['case'],pulse_ns=12347))
        self.assertEqual(check(rows,[[0,dict(state=11)],[10000,dict(state=55)],
                                    [80000,dict(state=91,latch=1,permit=0)]]),[])
        self.assertEqual(sum(r['event']=='gate_on' for r in rows),1)

    def test_missing_latch_detected_even_when_gate_trips(self):
        # Simulate a debug build that silently ignores the asynchronous callback.
        root=self.out/'broken'
        root.mkdir()
        header=DEMO.with_name('supervisor.h')
        (root/header.name).write_bytes(header.read_bytes())
        src=DEMO.with_name('supervisor.c')
        (root/src.name).write_text(src.read_text().replace('{ latch=1; }','{ return; }'))
        (root/DEMO.name).write_bytes(DEMO.read_bytes())
        exe,p=build(root/DEMO.name,root)
        rows,_=execute(exe,p['case'],wave_path=root/'trace.csv')
        first=next(r for r in rows if r['event']=='trip')
        self.assertEqual((first['gate'],first['latch']),('0','0'))
        self.assertIn([5000,'latch',1,'0'],check(rows,p['checks']))
        self.assertTrue(any(r['event']=='gate_on' and 0<float(r['ns'])<20000 for r in rows))

    def test_bad_mapping(self):
        with self.assertRaises(ValueError):
            generate(dict(self.p,bindings=dict(self.p['bindings'],task_args=['not_a_port'])))
