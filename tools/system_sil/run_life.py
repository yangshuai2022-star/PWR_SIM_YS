"""Dynamic input bus and switching Buck with a host C supervisor."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
from run_ode import HERE,ROOT

DIR=HERE/'lifecycle'
DEMO=DIR/'profile.json'
P=20000
FIELDS='system stage fault feed permit latched on_ns reference_v'.split()
CHANNELS=['pin','load_ohm','request']


def adapter(p):
    b=p['bindings']
    keys=set('init supervise control trip supervise_args control_args trip_args'.split()+FIELDS)
    if set(b)!=keys:
        raise ValueError('check bindings '+str(set(b)^keys))
    for key in keys:
        if not key.endswith('_args') and not re.fullmatch('[a-zA-Z_]\\w*',b[key],re.ASCII):
            raise ValueError(key)
    src=['#include "life_port.h"']
    for h in p['headers']:
        if not re.fullmatch(r'[\w./ -]+',h):
            raise ValueError('invalid header')
        src.append('#include "'+h+'"')
    src.append('void life_init(void) { '+b['init']+'(); }')
    for key in ('supervise','control','trip'):
        trip=key=='trip'
        args=b[key+'_args']
        valid=('time_s','reason') if trip else ('ns','bus_v','current_a','output_v','request','pin')
        if not isinstance(args,list) or any(x not in valid for x in args):
            raise ValueError(key+' arguments')
        signature='double time_s,int reason' if trip else 'const LifeInput *in'
        code='(void)time_s; (void)reason;' if trip else '(void)in;'
        params=', '.join(args if trip else ['in->'+x for x in args])
        src.append('void life_'+key+'('+signature+') { '+code+' '+b[key]+'('+params+'); }')
    src.append('LifeOutput life_read(void) { return (LifeOutput){')
    src.extend('    .'+k+'='+b[k]+'(),' for k in FIELDS)
    src.append('}; }')
    return '\n'.join(src)+'\n'


def build(profile,out):
    profile=profile.resolve()
    p=json.loads(profile.read_text(encoding='utf-8'))
    out.mkdir(exist_ok=True,parents=True)
    base=profile.parent
    lib=Path(os.environ.get('SIM_LIB_DIR',ROOT/'build_cmake/lib')).resolve()
    exe=out/('life.exe' if os.name=='nt' else 'life')
    if 'adapter' in p:
        if 'bindings' in p:
            raise ValueError('choose bindings or adapter')
        port=base/p['adapter']
    else:
        port=out/'generated_port.c'
        port.write_text(adapter(p),encoding='utf-8')
    cmd=[os.environ.get('CC','cc'),'-std=c99','-O2','-Wall','-Wextra','-Werror',
         '-I',base,'-I',DIR,'-I',ROOT/'include',DIR/'runner.c',port,
         *[base/f for f in p['sources']],'-L',lib,'-lsim_ys_core','-lm','-o',exe]
    if os.name!='nt':
        cmd.append('-Wl,-rpath,'+str(lib))
    subprocess.run(cmd,check=True)
    return exe,p


def encode(p):
    fields=[p[k] for k in ('end_ns','supervisor_ns','control_ns')]
    if any(type(t)!=int or not 0<t<=60000000000 for t in fields) or any(t%P for t in fields[1:]):
        raise ValueError('times in ns, task periods must be multiples of 20000')
    if not 0<p['oc_a']<=100 or len(p['inputs'])>4096:
        raise ValueError('check oc_a and inputs')
    lines=[' '.join(map(str,fields+[p['oc_a'],len(p['inputs'])]))]
    actions={}
    for t,name,val in p['inputs']:
        code=CHANNELS.index(name)
        if (type(t)!=int or not 0<=t<=fields[0] or (t,code) in actions or
            type(val) not in (int,float) or not math.isfinite(val) or
            (not 1<=val<=100 if code==1 else val not in (0,1))):
            raise ValueError('invalid or conflicting input '+str((t,name,val)))
        actions[t,code]=val
    for (t,code),v in sorted(actions.items()):
        lines.append(f'{t} {code} {v}')
    return '\n'.join(lines)+'\n'


def execute(exe,p,mode,out=None):
    env=os.environ.copy()
    if os.name=='nt':
        env['PATH']=str(os.environ.get('SIM_LIB_DIR',ROOT/'build_cmake/lib'))+os.pathsep+env['PATH']
    if out:
        out.mkdir(exist_ok=True,parents=True)
    with ((out/'trace.csv').open('w') if out else open(os.devnull,'w')) as trace:
        result=subprocess.run([exe,mode,out/'pwm.csv' if out else '-'],input=encode(p),
              text=True,stdout=trace,stderr=subprocess.PIPE,env=env,timeout=120)
    if result.returncode:
        raise RuntimeError('runner '+str(result.returncode)+' '+result.stderr[:300])
    return json.loads(result.stderr)


def read(folder,name='trace.csv'):
    with (folder/name).open() as f:
        for row in csv.DictReader(f):
            parsed = {}
            for key, value in row.items():
                if key == 'event':
                    parsed[key] = value
                elif key == 'ns' and re.fullmatch(r'[0-9]+', value):
                    parsed[key] = int(value)
                else:
                    parsed[key] = float(value)
            yield parsed


def expand(folder):
    previous=-1
    for r in read(folder,'pwm.csv'):
        a,h,n=r['start_ns'],r['on_ns'],r['count']
        if not (a%P==0 and a>=previous and n>=1 and n.is_integer() and 0<h<P):
            raise ValueError('invalid PWM '+str(r))
        for j in range(int(n)):
            t=a+j*P
            yield t,t+h
            previous=t+h


def compare(a,b):
    from itertools import zip_longest
    maxima={}
    matched=0
    for j,(x,y) in enumerate(zip_longest(read(a),read(b))):
        if not x or not y or x.keys()!=y.keys() or x['event']!=y['event']:
            raise ValueError(('record',j,x,y))
        for k in x:
            if k=='event':
                continue
            err=abs(x[k]-y[k])
            tol=0.001 if k=='ns' else (1e-6 if k in ('bus_v','output_v','current_a') else 0)
            if not err<=tol:
                raise ValueError(('record',j,k,x,y))
            maxima[k]=max(maxima.get(k,0.),err)
        matched+=1
    count=0
    worst=0.
    for j,(x,y) in enumerate(zip_longest(expand(a),expand(b))):
        if not x or not y or x[0]!=y[0] or not abs(x[1]-y[1])<=0.001:
            raise ValueError(('PWM',j,x,y))
        worst=max(worst,abs(x[1]-y[1]))
        count+=1
    return dict(records=matched,pulses=count,edge_ns=worst,max_abs=maxima)


def evaluate(out,p,stats):
    points={}
    for t,q in p.get('checks',[]):
        if t in points or not q:
            raise ValueError('duplicate or empty check')
        points[t]=q
    errors=[]
    transitions=[]
    last={}
    tasks=loops=0
    previous=-1
    for row in read(out):
        t=row['ns']
        if t<previous or any(not math.isfinite(v) for k,v in row.items() if k!='event'):
            raise ValueError('invalid trace at '+str(t))
        previous=t
        if row['gate'] and (row['pin'] or row['latched'] or not row['permit']):
            errors.append({'illegal_gate':t})
        if row['event']=='system':
            if t!=tasks*p['supervisor_ns']:
                raise ValueError('missing supervisor tick')
            tasks+=1
        if row['event']=='control':
            if t!=loops*p['control_ns']:
                raise ValueError('missing control tick')
            loops+=1
            for key,expect in points.pop(t,{}).items():
                actual=row[key]
                if not (expect[0]<=actual<=expect[1] if isinstance(expect,list) else expect==actual):
                    errors.append(dict(ns=t,field=key,expected=expect,actual=actual))
        for key in ('system','stage','fault'):
            value=int(row[key])
            if key not in last or last[key]!=value:
                transitions.append(dict(layer=key,old=last.get(key),new=value,**row))
                last[key]=value
    if previous!=p['end_ns'] or row['event']!='end' or tasks!=stats['tasks'] or loops!=stats['loops']:
        raise ValueError('truncated run')
    if points:
        errors.append({'missing_control_checks':list(points)})
    if sum(1 for _ in expand(out))!=stats['pulses']:
        raise ValueError('PWM count mismatch')
    return errors,transitions


def run(profile,out,paired=False,bench=False,replay=False):
    out.mkdir(parents=True)
    exe,p=build(profile,out)
    stats=execute(exe,p,'lift',out)
    errors,changes=evaluate(out,p,stats)
    result=dict(profile=p,stats=stats,errors=errors,transitions=changes)
    if paired:
        ref=out/'cycle'
        baseline=execute(exe,p,'cycle',ref)
        result['baseline']=baseline
        try:
            result['comparison']=compare(out,ref)
        except ValueError as exc:
            errors.append({'comparison':str(exc)})
    if bench:
        times={'cycle':[],'lift':[]}
        for k in range(9):
            for mode in (('cycle','lift') if k%2==0 else ('lift','cycle')):
                s=execute(exe,p,mode)
                if any(s[key]!=stats[key] for key in ('tasks','loops','pulses','oc','zcd')):
                    raise ValueError('timing run diverged')
                times[mode].append(s['cpu_ms'])
        result['timing_ms']=times
        result['speedup']=median(times['cycle'])/max(1e-9,median(times['lift']))
    if replay:
        from life_replay import verify
        try:
            result['replay']=verify(out,p)
        except ValueError as exc:
            errors.append({'replay':str(exc)})
    (out/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    from life_report import render
    render(out)
    if errors:
        raise ValueError(errors)
    return result


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('--profile',type=Path,default=DEMO)
    cli.add_argument('--init',type=Path)
    cli.add_argument('--inspect',type=Path)
    cli.add_argument('--out',type=Path)
    cli.add_argument('--compare',action='store_true')
    cli.add_argument('--bench',action='store_true')
    cli.add_argument('--replay',action='store_true',help='independent SciPy state replay')
    args=cli.parse_args()
    if args.inspect:
        from discover import scan
        if not args.inspect.is_dir():
            cli.error('firmware directory missing')
        print(json.dumps(scan(args.inspect),ensure_ascii=False,indent=2))
        return
    if args.init:
        args.init.mkdir(parents=True)
        for key in ('profile.json','controller.c','controller.h','life_port.h'):
            shutil.copyfile(DIR/key,args.init/key)
        print(args.init/'profile.json')
        return
    if not args.out:
        cli.error('choose a new folder with --out')
    run(args.profile,args.out,args.compare,args.bench,args.replay)
    print(args.out/'SIM_YS_R18_4.html')


if __name__=='__main__':
    try:
        main()
    except (KeyError,ValueError,OSError,RuntimeError,subprocess.SubprocessError) as exc:
        raise SystemExit(f'System SIL: {exc}') from exc
