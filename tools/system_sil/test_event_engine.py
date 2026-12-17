"""Event-search invariants and independent integer-step Boost reference."""
import csv
import io
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from run_crossings import build, reference


class TestEdges(unittest.TestCase):
    def test_hidden(self):
        with TemporaryDirectory() as temp:
            exe=Path(temp)/('hidden.exe' if os.name=='nt' else 'hidden')
            build('test_hidden.c',exe)
            self.assertEqual(subprocess.check_output([exe]).strip(),b'edges=2 rise=245 fall=250')

    def test_ties_and_clone(self):
        with TemporaryDirectory() as temp:
            exe=Path(temp)/('checks.exe' if os.name=='nt' else 'checks')
            build('test_crossings.c',exe)
            self.assertIn(b'PASS',subprocess.check_output([exe]))

    def test_boost(self):
        with TemporaryDirectory() as temp:
            exe=Path(temp)/('boost.exe' if os.name=='nt' else 'boost')
            build('examples/boost_branch.c',exe)
            for phase in [0,1,2,3,45,2345,6327,6332,6333,6334,9996,9998,9999]:
                with self.subTest(phase=phase):
                    outputs=[]
                    for mode,detection in [('cold','dense'),('cold','bound'),('clone','bound')]:
                        r=subprocess.run([exe,mode,detection,str(phase)],capture_output=True,
                                         text=True,check=True)
                        outputs.append(r.stdout)
                    self.assertEqual(len(set(outputs)),1)
                    records=list(csv.DictReader(io.StringIO(r.stdout)))
                    edges=[int(row['ns']) for row in records if row['event'] in ('trip','pin_clear')]
                    self.assertEqual((*edges,json.loads(r.stderr)['adc_hits']),reference(phase))
                    self.assertFalse(any(x['gate']=='1' and x['latch']=='1' for x in records))
                    tasks=[x for x in records if x['event']=='task' and int(x['ns'])>=350000]
                    self.assertEqual([x['state'] for x in tasks],list('1100'))


if __name__=='__main__':
    unittest.main()
