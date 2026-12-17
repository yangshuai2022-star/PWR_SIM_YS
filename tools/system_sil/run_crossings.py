"""Build, replay and audit the portable two-comparator example without LI firmware."""
import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

HERE=Path(__file__).resolve().parent


def build(source, target):
    cc=os.environ.get('CC') or next((x for x in ('cc','gcc','clang','cl') if shutil.which(x)),None)
    if not cc:
        raise RuntimeError('set CC to a C compiler executable')
    if Path(cc).stem.lower()=='cl':
        flags=['/nologo','/std:c11','/O2',str(HERE/source),'/Fe:'+str(target)]
    else:
        flags=['-std=c99','-O2','-Wall','-Wextra','-Werror',str(HERE/source),'-lm','-o',str(target)]
    subprocess.run([cc,*flags],check=True,cwd=target.parent)


def reference(phase):
    # Current in 1/40 mA. Unperturbed peak cycle map, using only the specifications.
    current=60000
    for _ in range(30):
        on=min(10000,(104000-current+11)//12)
        current=max(0,current+12*(2*on-10000))
    start=300000
    center=310000+phase
    # Jump only across whole unperturbed cycles. Then inspect individual ns.
    while start+10000<center-8:
        on=min(10000,(104000-current+11)//12)
        current=max(0,current+12*(2*on-10000))
        start+=10000
    on=min(10000,(104000-current+11)//12)
    dt=center-8-start
    current=max(0,current+12*(2*min(dt,on)-dt))
    active=dt<on
    rise=fall=None
    adc=0
    for tick in range(center-8,center+9):
        measured=current+20000*(8-abs(tick-center))
        if measured>=136000 and rise is None:
            rise=tick
        if measured<136000 and rise is not None and fall is None:
            fall=tick
        if tick%10000==0:
            adc+=int(measured>=136000)
            active=rise is None
        if current>=104000 or rise is not None:
            active=False
        current=max(0,current+(12 if active else -12))
    return rise,fall,adc


def verify(folder):
    with (folder/'phases.csv').open() as f:
        rows=list(csv.DictReader(f))
    timing=json.loads((folder/'timing.json').read_text())
    if len(rows)!=10000 or timing['phases']!=10000:
        raise ValueError('incomplete sweep')
    hits=[]
    data=[]
    for k,row in enumerate(rows):
        result=tuple(int(row[key]) for key in ('trip_ns','clear_ns','adc_hits'))
        if int(row['phase_ns'])!=k or result!=reference(k):
            raise ValueError(f'phase {k} disagrees with the independent reference')
        if result[2]:
            hits.append(k)
        data.append(result)
    if sum(int(row['rows']) for row in rows)!=timing['rows']:
        raise ValueError('record count mismatch')
    trace=list(csv.DictReader((folder/'boost.csv').read_text().splitlines()))
    if any(x['gate']=='1' and x['latch']=='1' for x in trace):
        raise ValueError('gate enabled during latched fault')
    milestones=[(int(x['ns']),x['event']) for x in trace
                if x['event'] in ('trip','pin_clear') or
                (x['event']=='task' and int(x['ns'])>=350000)]
    if [x[0] for x in milestones]!=[312341,312350,350000,450000,550000,650000]:
        raise ValueError('timeline mismatch')
    report=dict(timing,adc_phases=hits,independent_matches=len(data),
                min_width_ns=min(b-a for a,b,c in data),
                max_width_ns=max(b-a for a,b,c in data))
    (folder/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
    html=(HERE/'crossings.html.in').read_text(encoding='utf-8')
    for k,v in report.items():
        html=html.replace('@'+k+'@',str(v))
    html=html.replace('@DATA@',json.dumps(data,separators=(',',':')))
    (folder/'SIM_YS_R18_1.html').write_text(html,encoding='utf-8')
    return report


def run(folder):
    folder.mkdir(parents=True,exist_ok=False)
    with TemporaryDirectory() as tmp:
        exe=Path(tmp)/('example.exe' if os.name=='nt' else 'example')
        for source,output in [('test_hidden.c','after.txt'),('test_crossings.c','ties.txt')]:
            build(source,exe)
            (folder/output).write_bytes(subprocess.check_output([exe]))
        build('examples/boost_branch.c',exe)
        with (folder/'boost.csv').open('wb') as f:
            subprocess.run([exe,'clone','bound','2345'],stdout=f,check=True)
        with (folder/'phases.csv').open('wb') as f,(folder/'timing.json').open('wb') as stats:
            subprocess.run([exe,'sweep'],stdout=f,stderr=stats,check=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('folder',type=Path)
    parser.add_argument('--verify-only',action='store_true')
    args=parser.parse_args()
    if not args.verify_only:
        run(args.folder)
    print(json.dumps(verify(args.folder),indent=2))
