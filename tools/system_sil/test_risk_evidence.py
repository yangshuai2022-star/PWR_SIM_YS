import shutil
import tempfile
import unittest
from pathlib import Path
import project as p


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.demo = p.SYSTEM/'chain_demo'
        self.case = p.read(self.demo/'first_run.json')['first_run']
        self.rule = dict(self.case['event_checks'][0],expect={'latched':1})
        self.rows = [dict(event='trip',ns=12,latched=0),dict(event='system',ns=12,latched=1)]

    def test_same_time_is_not_same_event(self):
        result = p.event_evidence(self.rows,[self.rule])[0]
        self.assertEqual(result['status'],'FAIL')
        self.assertEqual(result['sample']['actual']['latched'],0)
        self.assertEqual(result['sample']['context'][1]['event'],'system')

    def test_all_hits_and_first_divergence(self):
        result = p.event_evidence([dict(self.rows[0],latched=1)]+self.rows*2,[self.rule])[0]
        self.assertEqual((result['count'],result['violations'],result['sample']['csv_line']),(3,2,3))

    def test_no_trigger_no_proof(self):
        r = p.event_evidence(self.rows[1:],[self.rule])[0]
        self.assertEqual((r['status'],r['sample']),('NOT_OBSERVED',None))

    def test_bad_evidence(self):
        for rules in ([self.rule,self.rule],[dict(self.rule,expect={'missing':0})],
                      [dict(self.rule,expect={'latched':[1,0]})],[dict(self.rule,risk='')]):
            self.assertRaises(ValueError,p.event_evidence,self.rows,rules)

    def test_coincident_trip_both_builds(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            fw=base/'fw'
            fw.mkdir()
            for f in self.demo.glob('app.[ch]'):
                shutil.copy(f,fw)
            folder=base/'cfg'
            _,cfg=p.init(fw,folder)
            start=351000000
            for row in self.case['inputs']:
                if row[1]=='pin':
                    row[0]=start+(0 if row[2] else 2)
            self.case['holds'][0][0]=start
            old=dict(self.case)
            old.pop('event_checks')
            p.save(folder/'cases.json',dict(strict=self.case,legacy=old))
            for name,expected in [('normal',0),('masked',1)]:
                cfg['defines']=['OMIT_TRIP'] if expected else []
                p.save(folder/'project.json',cfg)
                out=base/name
                self.assertEqual(p.launch(folder,out,True),expected)
                result=p.read(out/'results.json')['results']
                self.assertEqual(result['legacy']['status'],'PASS')
                self.assertEqual(result['strict']['status'],'FAIL' if expected else 'PASS')
                proof=p.read(out/'risk_evidence.json')
                self.assertEqual(proof['binary_sha256'],p.read(out/'build.json')['binary_sha256'])
                self.assertEqual(proof['traces']['strict'],p.digest(out/'strict/trace.csv'))
                self.assertEqual(proof['cases']['strict'][0]['sample']['actual']['latched'],1-expected)
                self.assertEqual(proof['cases']['strict'][1]['status'],'PASS')
                self.assertEqual(proof['suite_sha256'],p.digest(folder/'cases.json'))
                self.assertIn('风险与事件证据',(out/'report.html').read_text(encoding='utf8'))
                if expected:
                    first=result['strict']['first_deviation']
                    self.assertEqual(first['csv_line'],proof['cases']['strict'][0]['sample']['csv_line'])
                    self.assertEqual(first['ns'],start)
                    self.assertIn('TRIP_LOCK',first['reason'])
                    self.assertTrue((out/'strict/first_deviation.csv').is_file())

    def test_missing_event_fails_and_invalid_rule_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/'cfg'
            out=Path(tmp)/'out'
            p.init(self.demo,folder)
            missing=dict(self.case,event_checks=[dict(self.rule,event='never')])
            bad=dict(self.case,event_checks=[dict(self.rule,expect={'unknown':1})])
            p.save(folder/'cases.json',dict(missing=missing,bad=bad))
            self.assertEqual(p.launch(folder,out,True),2)
            cases=p.read(out/'results.json')['results']
            self.assertEqual(cases['missing']['status'],'FAIL')
            self.assertEqual(cases['missing']['event_evidence'][0]['status'],'NOT_OBSERVED')
            self.assertIsNone(cases['missing']['first_deviation'])
            self.assertEqual(cases['bad']['status'],'BLOCKED')
            self.assertNotIn('bad',p.read(out/'risk_evidence.json')['cases'])
