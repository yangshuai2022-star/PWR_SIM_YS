"""R18.7 build identity, scheduling and failure classification."""
from pathlib import Path
import shutil
import tempfile
import unittest

import project as p


class BuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.fw = self.base/'host project'
        shutil.copytree(p.SYSTEM/'chain_demo', self.fw)
        self.folder = self.base/'config'
        self.out = self.base/'out'

    def test_wrong_field_is_blocked(self):
        p.init(self.fw, self.folder)
        c = p.read(self.fw/'first_run.json')
        c['first_run']['checks'][0][1]['bad_field'] = 1
        p.save(self.folder/'cases.json', c)
        self.assertEqual(p.launch(self.folder, self.out, True), 2)
        self.assertEqual(p.read(self.out/'intake_status.json')['status'],'BLOCKED')
        r = p.read(self.out/'results.json')['results']['first_run']
        self.assertEqual(r['status'], 'BLOCKED')
        self.assertIn('bad_field', str(r['errors']))

    def test_unknown_model_keeps_diagnostics(self):
        p.init(p.SYSTEM/'unmapped', self.folder, database='Release/compile_commands.json')
        with self.assertRaises(ValueError):
            p.launch(self.folder, self.out)
        status = p.read(self.out/'intake_status.json')
        self.assertEqual(status['status'], 'BLOCKED')
        self.assertIn('demand', str(status['issues']))
        self.assertFalse((self.out/'build.json').exists())

    def test_per_unit_profiles_or_block(self):
        (self.fw/'other.c').write_text('#if ID != 2\n#error wrong profile\n#endif\nint other(void){return ID;}')
        db = self.fw/'compile_commands.json'
        units = [dict(file=f, arguments=['cc','-DID='+str(i),'-c',f])
                 for i,f in enumerate(['app.c','other.c'],1)]
        p.save(db, units)
        _, cfg = p.init(self.fw, self.folder)
        cfg['review'] = []
        p.save(self.folder/'project.json', cfg)
        self.assertEqual(p.launch(self.folder, self.out, audit=True),0)
        b = p.read(self.out/'build.json')
        self.assertEqual([u['defines'] for u in b['effective_units']], [['ID=1'],['ID=2']])
        units[1]['arguments'][1]='-DID=9'
        p.save(db, units)
        with self.assertRaisesRegex(ValueError,'编译数据库'):
            p.launch(self.folder,self.base/'stale')
        _, other = p.init(self.fw,self.base/'reuse',reuse=self.folder)
        self.assertTrue(other['review'])

    def test_duplicate_task_via_wrapper(self):
        f = self.fw/'app.c'
        f.write_text(f.read_text()+'\nvoid Wrapper(void) { PFC_ISR(0,0); }\n')
        h = self.fw/'app.h'
        h.write_text(h.read_text()+'\nvoid Wrapper(void);\n')
        _, cfg=p.init(self.fw,self.folder)
        cfg['bindings']['supervise']=['Wrapper',[]]
        p.save(self.folder/'project.json',cfg)
        with self.assertRaisesRegex(ValueError,'重复调度'):
            p.launch(self.folder,self.out,audit=True)

    def test_ignored_options_cannot_be_silently_dropped(self):
        p.save(self.fw/'compile_commands.json',[dict(file='app.c',arguments=['cc','-UMASK_IRQ','app.c'])])
        _, cfg=p.init(self.fw,self.folder)
        cfg['review']=[]
        p.save(self.folder/'project.json',cfg)
        with self.assertRaisesRegex(ValueError,'MASK_IRQ'):
            p.launch(self.folder,self.out)

    def test_ambiguous_entry_and_phase(self):
        with (self.fw/'app.c').open('a') as f:
            f.write('\nvoid System_Task(void) {}\n')
        _,cfg=p.init(self.fw,self.folder)
        with self.assertRaises(ValueError):
            p.launch(self.folder,self.out)
        self.assertIn('supervise',str(p.read(self.out/'intake_status.json')['issues']))
        cfg['bindings']['supervise']=['StateTask',['us','vac_rms','bus_v','output_v','pin']]
        cfg['phase_ns']={'pfc':1}
        p.save(self.folder/'project.json',cfg)
        with self.assertRaisesRegex(ValueError,'phase_ns'):
            p.launch(self.folder,self.base/'phase')

    def test_first_failure_uses_event_order(self):
        _,cfg=p.init(self.fw,self.folder)
        cfg['defines']=['OMIT_TRIP']
        p.save(self.folder/'project.json',cfg)
        shutil.copyfile(self.fw/'first_run.json',self.folder/'cases.json')
        self.assertEqual(p.launch(self.folder,self.out,True,audit=True),1)
        r=p.read(self.out/'results.json')['results']['first_run']
        self.assertEqual([x['event'] for x in r['first_deviation']['rows']],['dab','trip','clear'])
        self.assertEqual(r['schedule']['pfc']['first_ns'],0)
        self.assertEqual(r['schedule']['pfc']['calls'],45001)
        self.assertTrue((self.out/'first_run'/'first_deviation.csv').is_file())
        self.assertIn('350002335',(self.out/'report.html').read_text())

    def test_context_profile_roundtrip_and_reuse_drift(self):
        fw=self.base/'context'
        shutil.copytree(p.SYSTEM/'context_demo',fw)
        old={x.name:p.digest(x) for x in fw.iterdir() if x.is_file()}
        _,cfg=p.init(fw,self.folder,profile=fw/'profile.json')
        self.assertEqual(cfg['review'],[])
        self.assertEqual(p.launch(self.folder,self.out,True,True,True),0)
        self.assertEqual(old,{x.name:p.digest(x) for x in fw.iterdir() if x.is_file()})
        _,same=p.init(fw,self.base/'same',reuse=self.folder)
        self.assertEqual(same['review'],[])
        tasks=p.read(self.out/'analysis.json')['tasks']
        self.assertTrue(any(t.get('role')=='trip' and any(x.endswith('::TripTask')
                            for x in t['reachable']) for t in tasks))
        for key in ('gain','unit','polarity','defines'):
            edited=p.read(self.folder/'project.json')
            adapter=edited['context_adapter']
            if key=='gain':
                adapter['samples']['bus_v'][key]*=2
            elif key=='unit':
                del adapter['samples']['output_v'][key]
            elif key=='polarity':
                adapter['outputs']['dab_enable'][key]='active_low'
            else:
                edited['defines']=['CHANGED=1']
            p.save(self.folder/'project.json',edited)
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    p.launch(self.folder,self.base/key)
                _,reuse=p.init(fw,self.base/(key+'-reuse'),reuse=self.folder)
                self.assertTrue(reuse['review'])
        p.save(self.folder/'project.json',cfg)
        header=fw/'context_controller.h'
        header.write_text(header.read_text().replace('void FirmwareStart(PowerNode *node)',
                                                     'void FirmwareStart(PowerNode **node)'))
        _,reuse=p.init(fw,self.base/'proto',reuse=self.folder)
        self.assertTrue(reuse['review'])
        with self.assertRaises(ValueError):
            p.launch(self.folder,self.base/'proto-run')

    def test_context_missing_unit_and_unsupported_interface(self):
        fw=p.SYSTEM/'context_demo'
        cfg=p.read(fw/'profile.json')
        del cfg['context_adapter']['samples']['bus_v']['unit']
        p.save(self.base/'broken.json',cfg)
        p.init(fw,self.folder,profile=self.base/'broken.json',cases_file=fw/'cases.json')
        status=p.read(self.folder/'intake_status.json')
        self.assertEqual(status['status'],'BLOCKED')
        self.assertIn('bus_v',str(status['issues']))
        with self.assertRaises(ValueError):
            p.launch(self.folder,self.out)
        self.assertFalse((self.out/'build.json').exists())

    def test_stale_binding_macro_reuse_requires_review(self):
        _,cfg=p.init(self.fw,self.folder)
        cfg['defines']=['OMIT_TRIP']
        p.save(self.folder/'project.json',cfg)
        _,reuse=p.init(self.fw,self.base/'reuse',reuse=self.folder)
        self.assertIn('defines',str(reuse['review']))

    def test_simple_typed_pointer_mapping(self):
        h=self.fw/'app.h'
        h.write_text(h.read_text().replace('void Boot(void)','void Boot(PowerStatus *ctx)'))
        c=self.fw/'app.c'
        c.write_text(c.read_text().replace('void Boot(void)','void Boot(PowerStatus *ctx)'))
        scanned,cfg=p.init(self.fw,self.folder)
        self.assertEqual(scanned['missing'],[])
        self.assertIn('Boot(&power)',p.port(cfg))
        self.assertEqual(p.launch(self.folder,self.out,audit=True),0)
        h.write_text(h.read_text().replace('extern PowerStatus power;', 'extern PowerStatus power;\nextern PowerStatus other;'))
        scan,_=p.init(self.fw,self.base/'ambiguous')
        self.assertTrue(scan['missing'])

    def test_bounded_pfc_dab_observation_preserves_compare(self):
        p.init(self.fw,self.folder)
        self.assertEqual(p.launch(self.folder,self.out,True,True,True,
                                  observe=(350000000,351000000)),0)
        result=p.read(self.out/'results.json')
        self.assertEqual(result['observation'],
                         {'start_ns':350000000,'stop_ns':351000000,'tasks':['pfc','dab']})
        rows=list(p.life.read(self.out/'pin_recovery'))
        detailed=[r for r in rows if r['event']=='pfc' and 350000000<=r['ns']<=351000000]
        self.assertEqual(len(detailed),51)
        with self.assertRaises(ValueError):
            p.chain(Path('/missing'),{'frame':5000000,'system':1000000,'pfc':20000,'dab':40000},
                    {'ms':20,'inputs':[]},self.base/'invalid',5000,(0,10000001))

    def test_trace_reader_preserves_integer_nanoseconds(self):
        trace=self.base/'trace.csv'
        trace.write_text('ns,event\n9007199254740992,a\n9007199254740993,b\n')
        self.assertEqual([row['ns'] for row in p.life.read(self.base)],
                         [9007199254740992,9007199254740993])

    def test_direct_replay_detects_stale_signature(self):
        p.init(self.fw,self.folder)
        for path in [self.fw/'app.c',self.fw/'app.h']:
            path.write_text(path.read_text().replace('void Boot(void)','int Boot(void)'))
        with self.assertRaisesRegex(ValueError,'原型'):
            p.launch(self.folder,self.out)

    def test_wrong_profile_target_and_missing_database(self):
        fw=p.SYSTEM/'context_demo'
        profile=p.read(fw/'profile.json')
        profile['target_database']='Release/compile_commands.json'
        p.save(self.base/'release.json',profile)
        _,cfg=p.init(fw,self.folder,profile=self.base/'release.json',cases_file=fw/'cases.json')
        self.assertIn('target_database',str(cfg['review']))
        with self.assertRaises(ValueError):
            p.init(self.fw,self.out,database='Missing/compile_commands.json')
        self.assertEqual(p.read(self.out/'intake_status.json')['status'],'BLOCKED')
