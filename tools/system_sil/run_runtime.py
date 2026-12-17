"""Run LI and the independent two-stage example, then build an offline report."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from runtime_report import render
HERE = Path(__file__).resolve().parent
LI = HERE.parents[1] / 'user_config/projects/li_1k6_tppfc'
sys.path.insert(0, str(LI))
import benchmark_snapshot
import system_test


def build(source, target):
    subprocess.run(['cc', '-std=c99', '-O2', '-Wall', '-Wextra', '-Werror',
                    HERE/source, '-lm', '-o', target], check=True)


def read_run(binary, mode, step):
    p = subprocess.run([binary, str(mode), str(step)], capture_output=True,
                       check=True, text=True)
    return list(csv.DictReader(io.StringIO(p.stdout))), json.loads(p.stderr)


def compare(a, b):
    def sample(rows):
        return {int(r['tick']): r for r in rows if r['event'] == 'sample'}
    x, y = sample(a), sample(b)
    if x.keys() != y.keys() or len(x) != 4400:
        raise ValueError('missing timepoints')
    return {sig: max(abs(float(x[t][sig])-float(y[t][sig])) for t in x)
            for sig in ['vbus','vout']}


def save(out, key, value):
    (out/(key+'.json')).write_text(json.dumps(value,indent=2)+'\n')


def run(out):
    out.mkdir(parents=True, exist_ok=False)
    opts=dict(os.environ,LI_AUDIT_STOP='1',LI_OBSERVE='1',LI_EXTREMA='1')
    os.environ.update(opts)
    case=json.loads((LI/'lifecycle.json').read_text())['lifecycle']
    with TemporaryDirectory() as tmp:
        for model,n,cut,label in [('1',12,10000,'fast'),('trbdf2',3,2200,'tr')]:
            exe=Path(tmp)/label
            subprocess.run(['sh',LI/'build.sh',exe],check=True,
                           env=dict(opts,LI_FORK='1',LI_SYSTEM_SIL=model))
            save(out,label,benchmark_snapshot.repeat(exe,n,cut))
            if label=='fast':
                trace=subprocess.check_output([exe],input=system_test.encode(case).encode())
                (out/'lifecycle.csv').write_bytes(trace)
        build('examples/cascade.c',Path(tmp)/'cascade')
        analyze(out,Path(tmp)/'cascade')


def analyze(out,exe):
    with (out/'lifecycle.csv').open() as f:
        li=[{k:float(v) for k,v in r.items()} for r in csv.DictReader(f)]
    case=json.loads((LI/'lifecycle.json').read_text())['lifecycle']
    verdict=system_test.check(li,case)
    if verdict['errors']:
        raise ValueError(verdict)
    waves={}
    for name,mode,step in [('m0',0,30),('m1',1,30),('m2',2,30),('refine',2,15)]:
        p=subprocess.run([exe,str(mode),str(step)],text=True,capture_output=True,check=True)
        (out/(name+'.csv')).write_text(p.stdout)
        waves[name]=list(csv.DictReader(io.StringIO(p.stdout)))
        if name=='m2':
            stats=json.loads(p.stderr)
    guard=exe.parent/'guard'
    build('examples/guard.c',guard)
    edges=subprocess.check_output([guard],text=True)
    guard_data={x.split('=')[0]:int(x.split('=')[1]) for x in edges.split()}
    save(out,'verification',dict(cpu=stats,guard=guard_data,**verdict,
          full_delta=compare(waves['m2'],waves['m1']),
          fine_delta=compare(waves['m2'],waves['refine'])))
    render(out)


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('out',type=Path)
    args=cli.parse_args()
    run(args.out.resolve())
