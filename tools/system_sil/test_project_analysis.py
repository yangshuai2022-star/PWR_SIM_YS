import importlib.util
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import project as p


@unittest.skipUnless(importlib.util.find_spec('pycparser'),'optional pycparser')
class AuditTests(unittest.TestCase):
    def setUp(self):
        from project_analysis import analyze,from_database
        self.analyze = analyze
        self.database = from_database
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.fw = self.base/'test fw'
        shutil.copytree(p.SYSTEM/'unmapped',self.fw)

    def unit(self,text):
        file = self.base/'input.i'
        file.write_text('# 1 "main.c"\n'+text)
        return self.analyze([file],self.fw,self.fw,{},['main.c'],'database')

    def test_unmapped_profiles(self):
        before = self.base/'prod'
        after = self.base/'debug'
        self.assertEqual(p.investigate(self.fw,before,'Release/compile_commands.json'),0)
        self.assertEqual(p.investigate(self.fw,after,'Debug/compile_commands.json',before),0)
        r = p.read(after/'analysis.json')
        self.assertEqual([t['entry'] for t in r['tasks']],['DriverTrip','Loop50k','Supervisor'])
        self.assertIsNone(r['tasks'][1]['hz'])
        self.assertEqual(r['tasks'][0]['empty'],['DriverTrip'])
        self.assertEqual(r['diff']['changed'],[dict(id='board.c::DriverTrip',before=['PwmInhibit'],after=[],empty=True)])
        f = next(x for x in r['functions'] if x['name']=='Supervisor')
        x = next(x for x in f['transitions'] if x['source']=='FILL')
        self.assertEqual((x['source_id'],x['target_id'],x['at']),(7,11,'board.c:39'))
        self.assertIn('2810',x['condition'])
        self.assertIn('!(fault_latched)',x['condition'])
        self.assertTrue(any(x['source']=='ReadBusADC' and x['target']=='bus' for x in f['links']))
        self.assertTrue(any(x['source']=='bus' and x['target']=='mode' and x['op']=='guard' for x in f['links']))
        self.assertTrue(any('DriverTrip' in q for q in r['questions']))
        self.assertFalse((after/'build.json').exists())

    def test_per_unit_flags_and_local_callback(self):
        files = []
        for i in [0,1]:
            name = 'unit'+str(i)+'.c'
            (self.fw/name).write_text('''static void worker(void) {
#if LIVE
   ApplyPWM();
#endif
}
void startX(void) { Interrupt_register(1,worker); }'''.replace('startX','start'+str(i)))
            files.append(dict(file=name,command=f'not_a_compiler -DLIVE={i} -c {name} && touch CREATED'))
        p.save(self.fw/'compile_commands.json',files)
        a=self.database(self.fw,p.scan.inspect(self.fw,'compile_commands.json'))
        self.assertEqual([x['empty'] for x in a['tasks']],[['worker'],[]])
        self.assertEqual(a['tasks'][1]['unresolved'],['ApplyPWM'])
        self.assertFalse((self.fw/'CREATED').exists())
        files[0]['command']='cc -ULIVE unit0.c'
        p.save(self.fw/'compile_commands.json',files)
        self.assertRaises(ValueError,self.database,self.fw,p.scan.inspect(self.fw,'compile_commands.json'))

    def test_active_paths_and_indirect(self):
        a=self.unit('''typedef enum { IDLE, RUN, FAULT } Mode;
static Mode next_step(Mode m, int ok){
    switch(m) {
      case IDLE: return ok ? RUN : FAULT;
      default: return m;
    }
}
void supervise(void (*cb)(void)) { cb(); }
void reg(void) { const int ticks=2*60000; sil_task(0,ticks,200,121,3,supervise,0); }
''')
        f = a['functions'][0]
        self.assertEqual([(t['target'],t['condition']) for t in f['transitions']],[('RUN','(ok)'),('FAULT','(!(ok))')])
        t = a['tasks'][0]
        self.assertEqual((t['hz'],t['phase'],t['tick_hz'],t['priority']),(200,121,120000,3))
        self.assertEqual(t['unresolved'],['cb'])
        self.assertTrue(a['functions'][1]['indirect'])

    def test_initialization_flag_is_not_system_state(self):
        a=self.unit('void pi_run(void) { ctrl.init_state=1; }')
        self.assertEqual(a['functions'][0]['transitions'],[])

    def test_unknown_syntax_not_a_pass(self):
        a=self.unit('bad syntax !!!')
        self.assertTrue(a['incomplete'])
        self.assertTrue(a['issues'])

    def test_real_host_and_failure(self):
        fw=self.base/'chain'
        fw.mkdir()
        for f in (p.SYSTEM/'chain_demo').glob('app.[ch]'):
            shutil.copy(f,fw)
        folder=self.base/'intake'
        _,cfg=p.init(fw,folder)
        out=self.base/'normal'
        casefile=folder/'cases.json'
        suite=p.read(casefile)
        p.save(casefile,dict(start=suite['cold_start'],pulse=suite['pin_recovery']))
        self.assertEqual(p.launch(folder,out,True,False,True),0)
        analysis=p.read(out/'analysis.json')
        self.assertEqual(analysis['binary_sha256'],p.read(out/'build.json')['binary_sha256'])
        self.assertEqual(set(p.read(out/'drafts.json')),{'20','30','40'})
        t=next(t for t in analysis['tasks'] if t.get('role')=='trip')
        self.assertIn('app.c::latch',t['reachable'])
        cfg['defines']=['OMIT_TRIP']
        p.save(folder/'project.json',cfg)
        fail=self.base/'fail'
        self.assertEqual(p.launch(folder,fail,True,False,True,out),1)
        b=p.read(fail/'analysis.json')
        self.assertEqual([d['id'] for d in b['diff']['changed']],['app.c::FaultISR'])
        self.assertEqual(p.read(fail/'results.json')['results']['pulse']['status'],'FAIL')

    @unittest.skipUnless(os.environ.get('LI_FIRMWARE'),'external LI firmware')
    def test_li_schedule(self):
        folder=self.base/'li'
        p.init(Path(os.environ['LI_FIRMWARE']),folder)
        out=self.base/'out'
        self.assertEqual(p.launch(folder,out,audit=True),0)
        a=p.read(out/'analysis.json')
        self.assertEqual(len(a['units']),8)
        self.assertEqual([t['hz'] for t in a['tasks']],[60000,5000,1000,200])
        self.assertIn(['li_state','state_task_200hz','System_Stats_Step','system_stats_decide_next'],a['tasks'][3]['paths'])
        self.assertTrue(any(x['source']=='SYSTEM_STATE_PRECHARGE' and x['target']=='SYSTEM_STATE_READY'
                            for f in a['functions'] for x in f['transitions']))
