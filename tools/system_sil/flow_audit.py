"""Paired discrete records, independent Boost oracle and host timing."""
from pathlib import Path
import json
import math
from statistics import median
import sys
from time import perf_counter
from run_ode import build,check,execute,save_csv,DEMO,PLANTS
from ode_audit import compare,cases

DISCRETE=('event','mode','pin','gate','latch','permit','state')
LIMITS={'ns':1,'i_a':.001,'vsw_v':.05,'imag_a':.001,'line_v':.05,'limit_a':.001,'sense_a':.001}


def compare_pair(reference,candidate):
    """Never realign divergent rows or discard task, gate or terminal records."""
    report={'pass':False,'rows':len(candidate),'expected':len(reference)}
    if not reference or not candidate:
        return report
    maxima={k:0. for k in LIMITS if k in reference[0] or k in candidate[0]}
    for j,(a,b) in enumerate(zip(reference,candidate)):
        bad=[key for key in DISCRETE if a[key]!=b[key]]
        for key in maxima:
            delta=abs(float(a.get(key,'nan'))-float(b.get(key,'nan')))
            if not math.isfinite(delta) or delta>LIMITS[key]:
                bad.append(key)
            maxima[key]=max(maxima[key],delta)
        if bad:
            report.update(index=j,fields=bad,reference=a,candidate=b)
            return report
    report['max_abs']=maxima
    report['pass']=len(candidate)==len(reference) and candidate[-1]['event']=='end'
    return report


def pair(exe,c,ref='ode',repeat=1):
    rows,stats={},{}
    times={ref:[],'fast':[]}
    for run in range(repeat):
        for engine in ((ref,'fast') if run%2==0 else ('fast',ref)):
            start=perf_counter()
            data,s=execute(exe,dict(c,engine=engine))
            times[engine].append(1000*(perf_counter()-start))
            if engine in rows and rows[engine]!=data:
                raise ValueError('nondeterministic '+engine)
            if s['zeno'] or check(data,[]):
                raise ValueError((engine,s))
            rows[engine],stats[engine]=data,s
    metric=compare_pair(rows[ref],rows['fast'])
    if not metric['pass']:
        raise ValueError((c,metric))
    metric.update(stats=stats,times_ms=times,ratio=median(times[ref])/median(times['fast']))
    return metric,rows


def audit_flow(out):
    out.mkdir(parents=True)
    exe,p=build(DEMO,out)
    base=p['case']
    matrix=[]
    for plant,vins in PLANTS.items():
        for vin in vins:
            for t in [2,2347,4999,5000,5001,5715,14362,20000,40001,60999,80999,109998,None]:
                c=dict(base,plant=plant,vin=vin,pulse_ns=t or 2347,half_width_ns=1,noise_a=4 if t else 0)
                metric,rows=pair(exe,c,ref='refined')
                for name in ('trip','pin_clear'):
                    if sum(x['event']==name for x in rows['fast'])!=int(t is not None):
                        raise ValueError((name,c))
                matrix.append(dict(plant=plant,vin=vin,pulse=t,rows=metric['rows'],**metric['max_abs']))
    # Optional columns are present only on the applicable plant.
    save_csv(out/'matrix.csv',[{**dict.fromkeys(LIMITS,''),**r} for r in matrix])
    oracle=[]
    for c in cases():
        rows,stats=execute(exe,dict(c,engine='fast'))
        e,v,i=compare(rows,c)
        if max(e.values())>1 or v>.05 or i>.001 or check(rows,[]):
            raise ValueError((c,e,v,i))
        oracle.append(dict(case=c,max_ns=max(e.values()),v=v,i=i,rows=len(rows)-1))
    (out/'oracle.json').write_text(json.dumps(oracle,indent=2))
    print('matrix',len(matrix),'oracle',len(oracle),flush=True)
    results={}
    for plant,(_,vin,_) in PLANTS.items():
        c=dict(base,plant=plant,vin=vin,half_width_ns=1,end_ns=1000000)
        short,_=pair(exe,c,repeat=5)
        c['end_ns']=2000000 if plant=='pfc_crest' else 10000000
        long,rows=pair(exe,c,ref='refined')
        if plant=='boost':
            e,v,i=compare(rows['fast'],c)
            if max(e.values())>1 or v>.05 or i>.001:
                raise ValueError((e,v,i))
            long['analytic']=dict(ns=max(e.values()),volts=v,amps=i)
        for engine,data in rows.items():
            save_csv(out/(plant+'_'+engine+'.csv'),data)
        default,_=execute(exe,dict(c,engine='ode'))
        coarse=compare_pair(rows['refined'],default)
        for index,(a,b) in enumerate(zip(rows['refined'],default)):
            if any(a[k]!=b[k] for k in DISCRETE):
                coarse['first_discrete_difference']=dict(index=index,refined=a,ode=b)
                break
        results[plant]=dict(case=c,short=short,long=long,default_long=coarse)
        print(plant,round(short['ratio'],2),long['max_abs'],flush=True)
        (out/'bench.json').write_text(json.dumps(results,indent=2))
    c=dict(base,plant='boost',engine='fast',half_width_ns=1,end_ns=100000000)
    start=perf_counter()
    rows,stats=execute(exe,c)
    elapsed=perf_counter()-start
    e,v,i=compare(rows,c)
    if max(e.values())>1 or v>.05 or i>.001 or check(rows,p['checks']):
        raise ValueError((e,v,i))
    save_csv(out/'boost_100ms.csv',rows)
    (out/'extended.json').write_text(json.dumps(dict(case=c,elapsed_s=elapsed,
       rows=len(rows)-1,stats=stats,error_ns=e,volts=v,amps=i),indent=2))
    return results


if __name__=='__main__':
    audit_flow(Path(sys.argv[1]))
