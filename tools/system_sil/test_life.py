import json
from pathlib import Path
import tempfile
import unittest
from run_life import (DEMO,DIR,adapter,build,compare,encode,evaluate,execute,
                      expand,read)


class LifeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.temp.name)
        cls.exe,cls.p=build(DEMO,cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def pair(self,config):
        path=self.root/self._testMethodName
        a=execute(self.exe,config,'lift',path)
        b=execute(self.exe,config,'cycle',path/'ref')
        result=compare(path,path/'ref')
        self.assertEqual(a['pulses'],result['pulses'])
        self.assertEqual(a['tasks'],b['tasks'])
        self.assertEqual(a['loops'],b['loops'])
        return path,a

    def test_full_sequence(self):
        out,s=self.pair(self.p)
        errors,changes=evaluate(out,self.p,s)
        self.assertEqual(errors,[])
        seq=[r['new'] for r in changes if r['layer']=='system']
        self.assertEqual(seq,[0,1,2,3,4,5,6,1,2,3,4,7,0,1,2,3,4,7,0])
        self.assertGreater(s['lifted'],s['pulses']*.90)
        self.assertEqual((s['loops'],s['tasks']),(24001,2401))
        r=next(x for x in changes if x['layer']=='system' and x['new']==2)
        import math
        expected=48/1.1*(1-math.exp(-r['ns']*1e-9/.020))
        self.assertAlmostEqual(r['bus_v'],expected,places=7)
        self.assertEqual(r['ns'],66000000)
        self.assertIn((500000000,500002333),list(expand(out)))

    def test_continuous_oc_and_zcd(self):
        p=dict(self.p,end_ns=430000000,inputs=self.p['inputs'][:4],oc_a=3.1,checks=[])
        out,s=self.pair(p)
        self.assertGreater(s['fallback'],0)
        self.assertEqual((s['oc'],s['zcd']),(2,2))
        roots=[r for r in read(out) if r['event']=='oc']
        self.assertEqual([r['system'] for r in roots],[4,3])
        for r in roots:
            self.assertAlmostEqual(r['current_a'],3.1,places=7)
            self.assertEqual((r['gate'],r['latched']),(0,1))
        from life_replay import verify
        self.assertLess(verify(out,p)['max_output_v'],1e-6)

    def test_pin_priority(self):
        c=dict(self.p,end_ns=152000000,inputs=[[0,'request',1],
               [150000000,'pin',1],[150000002,'pin',0]],checks=[])
        out,_=self.pair(c)
        e=[r for r in read(out) if r['ns']==150000000]
        self.assertEqual([r['event'] for r in e],['trip','system','control'])
        self.assertTrue(all(not r['gate'] and r['latched'] for r in e))
        self.assertFalse(any(b>150000000 for _,b in expand(out)))

    def test_retrip_resets_wait(self):
        c=dict(self.p,end_ns=620000000,inputs=self.p['inputs'][:6]+
               [[549000000,'pin',1],[549000002,'pin',0]],checks=[])
        out,_=self.pair(c)
        recovery=next(r for r in read(out) if r['system']==6)
        self.assertEqual(recovery['ns'],599000000)

    def test_one_control_call_per_pwm(self):
        c=dict(self.p,end_ns=100000000,inputs=self.p['inputs'][:2],control_ns=20000,checks=[])
        out,s=self.pair(c)
        self.assertEqual((s['lifted'],s['loops']),(0,5001))

    def test_dead_latch(self):
        folder=self.root/'dead'
        folder.mkdir()
        for f in ('controller.c','controller.h'):
            src=(DIR/f).read_text().replace('    latch=1;','    return;')
            (folder/f).write_text(src)
        p=dict(self.p,end_ns=505000000,inputs=self.p['inputs'][:6],checks=[[501000000,dict(latched=1)]])
        profile=folder/'dead.json'
        profile.write_text(json.dumps(p))
        exe,_=build(profile,folder)
        stats=execute(exe,p,'lift',folder)
        errors,_=evaluate(folder,p,stats)
        self.assertEqual(errors[0]['field'],'latched')
        self.assertEqual(next(r for r in read(folder) if r['event']=='trip')['gate'],0)
        self.assertTrue(any(t>500002335 for t,_ in expand(folder)))

    def test_bad_profiles(self):
        for update in [dict(inputs=[[5,'pin',1],[5,'pin',0]]),dict(control_ns=19999),
                       dict(inputs=[[0,'load_ohm',0]]),dict(oc_a=-.1)]:
            with self.assertRaises(ValueError):
                encode(dict(self.p,**update))
        with self.assertRaises(ValueError):
            adapter(dict(self.p,bindings=dict(self.p['bindings'],trip_args=['bad'])))

    def test_corrupted_edge(self):
        c=dict(self.p,end_ns=75000000,inputs=self.p['inputs'][:2],checks=[])
        out,_=self.pair(c)
        path=out/'pwm.csv'
        text=path.read_text().replace('20.000000000','21.000000000',1)
        path.write_text(text)
        with self.assertRaises(ValueError):
            compare(out,out/'ref')
