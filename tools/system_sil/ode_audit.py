"""Independent closed-form segment and event oracle for the reference Boost only."""
from math import exp, sin, cos, sqrt, pi, log, atan2
import json
from run_ode import DEMO,execute,save_csv

L=40e-6
C=1e-9
R=0.4
A=R/(2*L)
W=sqrt(1/(L*C)-A*A)
HALF=pi/W*1e9


def bisect(f,lo,hi):
    sign=f(lo)>=0
    for _ in range(55):
        mid=(lo+hi)/2
        if (f(mid)>=0)==sign:
            lo=mid
        else:
            hi=mid
    return (lo+hi)/2


def reference(c):
    vin=c['vin']
    limit=c['peak_a']
    center=c['pulse_ns']
    half=c['half_width_ns']
    finish=c['end_ns']
    def sense(t):
        return c['noise_a']*max(0,1-abs(t-center)/half)
    mode='ON'
    i,v=0.,0.
    task=c['task_ns']
    latch=pin=reset=False
    run=True
    state=1
    t=0.
    events=[]
    def emit(name):
        events.append((name,t,i,v,int(mode=='ON'),int(latch),state))
    events.append(('task',0,0,vin,0,0,1))
    emit('gate_on')
    while t<finish:
        if len(events)>100000:
            raise ValueError('reference loop')
        def exact(ns):
            dt=ns*1e-9
            if mode in ('ON','DIODE'):
                target=(vin-v)/R
                return target+(i-target)*exp(-2*A*dt),v
            ca=cos(W*dt)
            sa=sin(W*dt)/W
            decay=exp(-A*dt)
            return (decay*((ca-A*sa)*i-(v-vin)*sa/L),
                    vin+decay*((ca+A*sa)*(v-vin)+i*sa/C))
        if mode in ('ON','DIODE'):
            asym=(vin-v)/R
            target=limit if mode=='ON' else 0
            delta=-log((target-asym)/(i-asym))/(2*A)*1e9
            event='peak' if mode=='ON' else 'zcd'
        elif mode=='CHARGE':
            delta=bisect(lambda h:exact(h)[1]-30,0,0.95*HALF)
            event='diode'
        else:
            delta=HALF if i==0 else (atan2(i*W,A*i+(v-vin)/L)%pi)/W*1e9
            event='valley' if mode=='FALL' else 'crest'
        boundary=min(t+delta,finish)
        # Locate sensor roots on the two monotone flanks independently of the C search.
        if c['noise_a']:
            for left,right,rising in [(center-half,center,True),(center,center+half,False)]:
                lo=max(left,t)
                hi=min(right,boundary)
                if hi<=lo or pin==rising:
                    continue
                def f(x):
                    return exact(x-t)[0]+sense(x)-3.4
                if (f(hi)>=0)==rising and (f(lo)>=0)!=rising:
                    boundary=bisect(f,lo,hi)
                    event='trip' if rising else 'pin_clear'
                    break
        # Tasks not changing the electrical circuit do not break the exact segment.
        changed=False
        while task<boundary-1e-8 or (task==finish and boundary==finish):
            old_i,old_v,old_t=i,v,t
            i,v=exact(task-t)
            t=task
            do_reset=not reset and task>=c['reset_ns']
            if do_reset:
                reset=True
                if not pin:
                    latch=False
            run=not latch and (task<c['stop_ns'] or task>=c['restart_ns'])
            state=2 if latch else int(run)
            if not run and mode=='ON':
                mode='CHARGE'
                changed=True
            emit('reset' if do_reset else 'task')
            task+=c['task_ns']
            if changed:
                break
            i,v,t=old_i,old_v,old_t
        if changed:
            continue
        i,v=exact(boundary-t)
        t=boundary
        if t==finish:
            break
        if event=='trip':
            latch=pin=True
            if mode=='ON':
                mode='CHARGE'
        elif event=='pin_clear':
            pin=False
        elif event=='peak':
            mode='CHARGE'
        elif event=='diode':
            mode='DIODE'
            v=30.
        elif event=='zcd':
            mode='FALL'
            i=0.
        else:
            mode='RISE' if event=='valley' else 'FALL'
            i=0.
        emit(event)
        if event=='valley' and run and not latch and not pin:
            v=0.
            mode='ON'
            emit('gate_on')
    return events


def compare(rows,c):
    ref=reference(c)
    got=[r for r in rows if r['event']!='end']
    errors={}
    volts=amps=0.
    for j,(r,(name,t,i,v,gate,latch,state)) in enumerate(zip(got,ref)):
        if (r['event'],int(r['gate']),int(r['latch']),int(r['state']))!=(name,gate,latch,state):
            raise ValueError((j,r,(name,t,i,v,gate,latch,state)))
        errors[name]=max(errors.get(name,0.),abs(float(r['ns'])-t))
        volts=max(volts,abs(v-float(r['vsw_v'])))
        amps=max(amps,abs(i-float(r['i_a'])))
    if len(got)!=len(ref):
        raise ValueError((len(got),len(ref)))
    return errors,volts,amps


def cases():
    base=json.loads(DEMO.read_text())['case']
    for h in (5,200,5000):
        for vin in (16,18,21):
            for peak in (1.6,2.5,3.0):
                yield dict(base,vin=vin,peak_a=peak,max_step_ns=h,noise_a=0)
        for center in (201,2347,4999,5000,5001,5714,5718,5727,6000,13730,13900,14365,17200):
            for width in (1,5,35):
                yield dict(base,max_step_ns=h,pulse_ns=center,half_width_ns=width)
        yield dict(base,max_step_ns=h,noise_a=0.3)
        yield dict(base,max_step_ns=h,pulse_ns=20000,half_width_ns=5)


def audit(out,exe):
    result=[]
    maxima={}
    for j,c in enumerate(cases()):
        rows,stats=execute(exe,c)
        try:
            errors,v,i=compare(rows,c)
        except ValueError as exc:
            raise ValueError((j,c,exc)) from exc
        if max(errors.values())>1 or v>0.05 or i>0.001 or stats['zeno']:
            raise ValueError((j,c,errors,v,i,stats))
        for k,x in errors.items():
            maxima[k]=max(maxima.get(k,0.),x)
        result.append(dict(case=c,stats=stats,error_ns=errors,volts=v,amps=i,events=len(rows)-1))
    base=json.loads(DEMO.read_text())['case']
    unbounded,_=execute(exe,base,raw=True)
    save_csv(out/'without_bounds.csv',unbounded)
    evidence=dict(total=len(result),maximum_ns=maxima,
                  unbounded_trips=sum(r['event']=='trip' for r in unbounded),
                  records=sum(r['events'] for r in result),cases=result)
    (out/'audit.json').write_text(json.dumps(evidence,indent=2))
    print(len(result),maxima)


def scan_phases(out,exe,engine='ode'):
    import csv
    base=json.loads(DEMO.read_text())['case']
    with (out/'scan.csv').open('w',newline='') as f:
        w=csv.writer(f)
        w.writerow(['center_ns','trip_ns','clear_ns','max_error_ns','events'])
        for t in range(2,15002):
            c=dict(base,half_width_ns=1,pulse_ns=t,end_ns=15500,engine=engine)
            rows,s=execute(exe,c)
            e,v,i=compare(rows,c)
            ts=[x['ns'] for x in rows if x['event'] in ('trip','pin_clear')]
            if (max(e.values())>1 or len(ts)!=2 or s['zeno'] or
                any(int(x['gate']) and int(x['latch']) for x in rows)):
                raise ValueError(('phase',t,ts,e))
            w.writerow([t,*ts,max(e.values()),len(rows)])
