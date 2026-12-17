import shutil
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import project as p


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base/'firmware A'
        self.root.mkdir()
        self.folder = self.base/'sil'
        for file in (p.SYSTEM/'chain_demo').glob('app.[ch]'):
            shutil.copy(file,self.root)

    def test_independent_projects(self):
        before = {f:p.digest(f) for f in self.root.iterdir()}
        s,c = p.init(self.root,self.folder)
        self.assertEqual(s['missing'],[])
        self.assertEqual(c['bindings']['system'],'power.state')
        self.assertEqual(c['bindings']['supervise'][1][0],'us')
        self.assertIn('in->ns/1000',p.port(c))
        self.assertEqual(p.launch(self.folder,self.base/'output',True,True),0)
        self.assertEqual(before,{f:p.digest(f) for f in self.root.iterdir()})
        self.assertRaises(FileExistsError,p.init,self.root,self.folder)

    def test_buck(self):
        fw=self.base/'buck'
        fw.mkdir()
        for file in p.life.DIR.glob('controller.[ch]'):
            shutil.copy(file,fw)
        s,c=p.init(fw,self.folder)
        self.assertEqual((s['guess'],s['missing']),('buck',[]))
        self.assertIn('System_State()',p.port(c))
        self.assertEqual(p.launch(self.folder,self.base/'results',True,True),0)

    def test_dead_isr(self):
        _,c=p.init(self.root,self.folder)
        c['defines']=['OMIT_TRIP']
        p.save(self.folder/'project.json',c)
        suite=self.folder/'cases.json'
        p.save(suite,dict(pin=p.read(suite)['pin_recovery']))
        out=self.base/'run'
        self.assertEqual(p.launch(self.folder,out,True),1)
        self.assertEqual(p.read(out/'build.json')['status'],'LINKED')
        r=p.read(out/'results.json')['results']['pin']
        self.assertNotIn(90,r['states'])
        self.assertTrue(any('未保持' in msg for msg in r['errors']))
        self.assertTrue(any('trip' in msg for msg in r['errors']))
        rows=list(p.life.read(out/'pin'))
        self.assertEqual([(r['gate'],r['latched']) for r in rows if r['event'] in ('trip','clear')],[(0,0),(1,0)])

    def test_target_filter_and_no_shell(self):
        (self.root/'unused.c').write_text('void FaultISR(void) {}')
        (self.root/'demo.ewp').write_text('<project><configuration><name>Debug</name></configuration></project>')
        p.save(self.root/'compile_commands.json',[dict(file='app.c',arguments=['fake','-I.','-DSIL=1','-include','xyz',';','echo'])])
        with patch.object(p.subprocess,'run',side_effect=AssertionError):
            s,c=p.init(self.root,self.folder)
        self.assertEqual(c['sources'],['app.c'])
        self.assertEqual(c['defines'],['SIL=1'])
        self.assertTrue(c['review'])
        self.assertIn(['Debug'],[m['targets'] for m in s['builds']])
        self.assertRaises(ValueError,p.launch,self.folder,self.base/'build')

    def test_unknown_and_ambiguous(self):
        (self.root/'app.c').write_text('''/* void App_Init(void) {} */
void StateTask(void){ resetIn(); decide(); apply(); }
static int decide(void){switch(mode){case RUN: break;case FAULT: break;}return 0;}
void System_Task(void){}
''')
        s,c=p.init(self.root,self.folder)
        self.assertIsNone(c['model'])
        self.assertRaises(ValueError,p.launch,self.folder,self.base/'build')
        self.assertIn('supervise',p.scan.mapping(s,'buck')[2])
        self.assertEqual(s['functions'][0]['calls'],['resetIn','decide','apply'])
        self.assertIn('decision',s['functions'][1]['roles'])
        self.assertEqual(s['functions'][1]['callers'],['StateTask'])
        self.assertFalse(s['choices']['init'])

    def test_reuse_and_drift(self):
        _,cfg=p.init(self.root,self.folder)
        cfg['periods_ns']['pfc']=25000
        p.save(self.folder/'project.json',cfg)
        fw=self.base/'v2'
        shutil.copytree(self.root,fw)
        _,c=p.init(fw,self.base/'same',reuse=self.folder)
        self.assertEqual(c['periods_ns']['pfc'],25000)
        self.assertEqual(c['review'],[])
        a=fw/'app.c'
        a.write_text(a.read_text().replace('FaultISR(void)','FaultISR(int id)'))
        s,c=p.init(fw,self.base/'changed',reuse=self.folder)
        self.assertIn('FaultISR',str(s['missing']))
        self.assertRaises(ValueError,p.launch,self.base/'changed',self.base/'output')

    def test_unsafe_or_unresolved(self):
        _,c=p.init(self.root,self.folder)
        for invalid in ('','func();Boot()','bad->x'):
            c['bindings']['system']=invalid
            self.assertRaises(ValueError,p.port,c)
        self.assertRaises(ValueError,p.init,self.root,self.root/'generated')
        self.assertRaises(ValueError,p.checked,self.root,'../sil/project.json')

    def test_no_vacuous_success(self):
        c={'ms':1,'path':[0],'responses':[['trip',0,{'gate':0}]],'holds':[[1,8,{'gate':0}]]}
        errors,_=p.verify({'forbid':[],'names':{'0':'off'}},c,[dict(ns=1000000,system=0,event='end')])
        self.assertEqual(len(errors),2)
