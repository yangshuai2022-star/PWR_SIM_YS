import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from coverage_core import coverage_tools, transitions,expand,review_intake


class Contracts(unittest.TestCase):
    def test_versioned_gcc_on_macos(self):
        with TemporaryDirectory() as tmp:
            for name in ('gcc', 'gcov', 'gcc-16', 'gcov-16'):
                path = Path(tmp, name)
                path.touch(mode=0o755)
            with patch.dict('os.environ', PATH=tmp), patch(
                'subprocess.check_output',
                side_effect=['Apple clang version 21', 'gcc-16 (Homebrew GCC) 16.2',
                             '16', 'gcov (Homebrew GCC) 16.2']
            ):
                self.assertEqual(coverage_tools.__wrapped__(),
                                 (str(Path(tmp, 'gcc-16')), str(Path(tmp, 'gcov-16'))))

    def test_compiled_switch(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/'sim-demo.i').write_text('int decide(int s){\nswitch(s){case X_IDLE:return ok ? X_GO : s;case X_GO:return X_IDLE;default:return X_ERR;}\n}')
            profile=dict(unit='demo',machine='decide',prefix='X_',states=['IDLE','GO'],priority=[])
            self.assertEqual(set(transitions(p,profile)),{(0,1),(1,0)})
            profile['states'].append('UNCOMPILED')
            with self.assertRaises(ValueError):transitions(p,profile)

    def test_oracle_separate(self):
        profile=dict(states=['WAIT','RUN','FAULT'],injections=[dict(label='fault',inputs={'trip':1},
                      target=2,require={'enable':0},after_ms=10)])
        base=dict(path=[0,1,0],events=[{'ms':0}])
        trace=[dict(tick=t,state=s) for t,s in [(0,0),(100,1),(301,0)]]
        case=expand(profile,base,trace,10000)['fault_RUN']
        self.assertEqual(case['path'],[0,1,2])
        self.assertEqual(case['events'][-1]['ms'],20)
        with self.assertRaises(ValueError):expand(profile,base,trace[:-1],10000)

    def test_intake(self):
        intake=dict(schema='sim_ys.system_intake.v1',project='demo',build='host',cases=[],
                    roles=[dict(role='control',question='period?',selected=[dict(path='a.c',line=7,name='run')])])
        result=review_intake(intake,{'a.c':{'functions':{'run':[7,11,5]}}},{'task':['run']})
        self.assertEqual(result['selected'][0]['executions'],5)
        self.assertEqual(result['pending'],['period?'])
        self.assertIsNone(review_intake(intake,{}, {})['selected'][0]['executions'])


if __name__=='__main__':unittest.main()
