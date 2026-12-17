"""Exercise the same C supervisor on all stages and both solver paths."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from flow_audit import compare_pair
from run_ode import HERE,ROOT,DEMO,PLANTS,build,check,execute,select_engine


class FlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.out=Path(cls.temp.name)
        cls.exe,cls.p=build(DEMO,cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_earliest_and_simultaneous(self):
        lib=Path(os.environ.get('SIM_LIB_DIR',ROOT/'build_cmake/lib')).resolve()
        test=self.out/'test_flow'
        subprocess.run([os.environ.get('CC','cc'),'-std=c99','-O2','-Wall','-Werror','-Wextra',
               '-I',ROOT/'include',HERE/'test_flow.c','-L',lib,'-lsim_ys_core','-lm','-o',test],check=True)
        env=os.environ.copy()
        for key in ('LD_LIBRARY_PATH','DYLD_LIBRARY_PATH','PATH'):
            env[key]=str(lib)+os.pathsep+env.get(key,'')
        subprocess.run([test],check=True,env=env)

    def test_trip_reset_run(self):
        for plant,(_,vin,_) in PLANTS.items():
            with self.subTest(plant=plant):
                c=dict(self.p['case'],plant=plant,vin=vin,half_width_ns=1)
                a,s=execute(self.exe,dict(c,engine='refined'))
                b,z=execute(self.exe,dict(c,engine='fast'))
                result=compare_pair(a,b)
                self.assertTrue(result['pass'],result)
                self.assertFalse(check(b,self.p['checks']))
                self.assertLess(z['accepted'],s['accepted'])
                self.assertEqual(sum(r['event']=='trip' for r in b),1)
                self.assertEqual(z['adc_hits'],0)
                self.assertTrue(any(r['event']=='zcd' for r in b))
                self.assertTrue(any(float(r['ns'])>=80000 and r['gate']=='1' for r in b))

    def test_collision_with_reset(self):
        for plant,(_,vin,_) in PLANTS.items():
            c=dict(self.p['case'],plant=plant,vin=vin,engine='fast',pulse_ns=20000)
            rows,_=execute(self.exe,c)
            self.assertEqual(next(r['pin'] for r in rows if r['event']=='reset'),'1')
            self.assertEqual(rows[-1]['latch'],'1')
            self.assertTrue(all(r['gate']=='0' for r in rows if float(r['ns'])>=20000))

    def test_mismatch_is_not_reordered(self):
        rows,_=execute(self.exe,dict(self.p['case'],engine='fast'))
        for change in [{'permit':'0'},{'i_a':'nan'},{'ns':'2'}]:
            changed=[dict(rows[0],**change),*rows[1:]]
            self.assertEqual(compare_pair(rows,changed)['index'],0)
        self.assertFalse(compare_pair(rows,rows[:-1])['pass'])

    def test_long_profile_selection(self):
        c=dict(self.p['case'],end_ns=10000000)
        self.assertEqual(select_engine(self.p['case']),'ode')
        self.assertEqual(select_engine(c),'fast')
        self.assertEqual(select_engine(dict(c,half_width_ns=36)),'refined')
        self.assertEqual(select_engine(dict(c,engine='ode')),'ode')

    def test_profile_limits(self):
        for change in [dict(plant='bad'),dict(engine='bad'),dict(plant='llc',vin=24),
                       dict(plant='pfc_crest',vin=311,end_ns=2000001),
                       dict(engine='fast',half_width_ns=36)]:
            with self.assertRaises(ValueError):
                execute(self.exe,dict(self.p['case'],**change))

    def test_line_and_tank(self):
        c=dict(self.p['case'],plant='pfc_crest',vin=311,engine='fast',end_ns=2000000)
        rows,_=execute(self.exe,c)
        self.assertEqual(sum(r['event']=='line' for r in rows),400)
        self.assertAlmostEqual(float(rows[-1]['line_v']),251.6043,places=3)
        self.assertAlmostEqual(float(rows[-1]['limit_a']),2.02254,places=4)
        c.update(plant='llc',vin=12,end_ns=110000)
        rows,_=execute(self.exe,c)
        self.assertEqual({r['mode'] for r in rows},{'POS','NEG','OFF'})
        self.assertTrue(any(abs(float(r['imag_a']))>0.01 for r in rows))

    def test_cli_template_and_replay(self):
        import sys
        new=self.out/'user'
        cmd=[sys.executable,HERE/'run_ode.py']
        subprocess.run([*cmd,'--plant','buck','--engine','fast','--init',new],check=True,capture_output=True)
        out=self.out/'replay'
        subprocess.run([*cmd,'--profile',new/'profile.json','--compare','--events-only',
                        '--out',out],check=True,capture_output=True)
        self.assertTrue(json.loads((out/'comparison.json').read_text())['pass'])
        self.assertFalse((out/'wave.csv').exists())
