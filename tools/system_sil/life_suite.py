"""Boundary and CPU regressions for the supplied applications."""
from run_life import DEMO,build,execute,read,expand,compare,median,Path,json,P
import csv
import sys


def sweep(out):
    out.mkdir(parents=True)
    exe,p=build(DEMO,out)
    rows=[]
    for offset in sorted(set([0,1,2,5084,5085,5086,19999,20000,20001,99999,100000,100001,
                              *range(0,100000,997)])):
        # Reference duty can vary. Determine the initial width independently.
        t=150000000+offset
        c=dict(p,end_ns=152000000,inputs=p['inputs'][:2]+[[t,'pin',1],[t+2,'pin',0]],checks=[])
        for mode in ('cycle','lift'):
            execute(exe,c,mode,out/mode)
        result=compare(out/'cycle',out/'lift')
        events=[r for r in read(out/'lift') if r['ns']>=t]
        ins=[r for r in events if r['event'] in ('trip','clear')]
        if [x['ns'] for x in ins]!=[t,t+2] or any(x['gate'] or not x['latched'] for x in events):
            raise ValueError(('fault',offset,ins))
        pwm=list(expand(out/'lift'))
        a,b=pwm[-1]
        if b>t or any(x['event']=='control' and x['pin'] and x['permit'] for x in events):
            raise ValueError(('PWM',offset,a,b))
        rows.append([offset,t,t+2,b,t==b,result['edge_ns'],result['pulses']])
    with (out/'phase.csv').open('w',newline='') as f:
        w=csv.writer(f)
        w.writerow(['offset_ns','trip_ns','clear_ns','last_fall_ns','fall_at_trip','edge_difference_ns','pulses'])
        w.writerows(rows)
    print('2 ns tests',len(rows))
    c=dict(p,end_ns=10000000000,inputs=p['inputs'][:-1])
    times={'cycle':[],'lift':[]}
    for k in range(5):
        for mode in (('cycle','lift') if k%2==0 else ('lift','cycle')):
            stats=execute(exe,c,mode)
            times[mode].append(stats['cpu_ms'])
    paired={}
    for mode in times:
        paired[mode]=execute(exe,c,mode,out/mode)
    result=compare(out/'cycle',out/'lift')
    result.update(timing_ms=times,speedup=median(times['cycle'])/median(times['lift']),
                  stats=paired,profile=c)
    (out/'ten_seconds.json').write_text(json.dumps(result,indent=2,ensure_ascii=False))
    print('10 s',result['records'],result['pulses'],result['speedup'])


if __name__=='__main__':
    sweep(Path(sys.argv[1]))
