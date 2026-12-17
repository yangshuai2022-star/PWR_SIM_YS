"""Host System SIL with a real SIM_YS ABI and a replaceable C state task."""
import argparse
import csv
import io
from contextlib import nullcontext
import json
import math
import os
from pathlib import Path
import re
import subprocess
import shutil

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
DEMO=HERE/'boost/profile.json'
KEYS='vin peak_a max_step_ns noise_a pulse_ns half_width_ns task_ns reset_ns stop_ns restart_ns end_ns'.split()


PLANTS={'boost':(16,18,22),'buck':(28,30,36),'pfc':(220,280,320),
        'pfc_crest':(280,311,320),'llc':(8,12,16)}
ENGINES=('ode','fast','refined')


def select_engine(c):
    if 'engine' in c:
        return c['engine']
    if c['end_ns']<=1000000:
        return 'ode'
    return 'fast' if c['noise_a']==0 or c['half_width_ns']<=35 else 'refined'


def generate(p):
    b=p['bindings']
    if set(b)!=set('init trip task task_args state permit latched'.split()):
        raise ValueError('check bindings names')
    for key,name in b.items():
        if key!='task_args' and not re.fullmatch(r'[A-Za-z_]\w*',name,re.ASCII):
            raise ValueError('invalid C name '+key)
    if not isinstance(b['task_args'],list) or any(k not in
            ('ns','current_a','switch_v','run','reset','trip_pin') for k in b['task_args']):
        raise ValueError('unknown task argument')
    args=', '.join('in->'+k for k in b['task_args'])
    includes=['#include "user_port.h"']
    for h in p['headers']:
        if not re.fullmatch(r'[\w./ -]+',h):
            raise ValueError('invalid header')
        includes.append('#include "'+h+'"')
    return '\n'.join(includes)+f"""
void user_init(void) {{ {b['init']}(); }}
void user_trip(double t) {{ (void)t; {b['trip']}(); }}
void user_task(const UserInputs *in) {{ (void)in; {b['task']}({args}); }}
UserStatus user_read(void) {{
    return (UserStatus){{(int){b['state']}(), !!{b['permit']}(), !!{b['latched']}()}};
}}
"""


def build(profile,folder):
    folder.mkdir(exist_ok=True,parents=True)
    profile=profile.resolve()
    p=json.loads(profile.read_text(encoding='utf-8'))
    src=profile.parent
    lib=Path(os.environ.get('SIM_LIB_DIR',ROOT/'build_cmake/lib')).resolve()
    exe=folder/('boost.exe' if os.name=='nt' else 'boost')
    if 'adapter' in p:
        if 'bindings' in p:
            raise ValueError('use adapter or bindings')
        adapter=src/p['adapter']
    else:
        adapter=folder/'generated_port.c'
        adapter.write_text(generate(p),encoding='utf-8')
    cmd=[os.environ.get('CC','cc'),'-std=c99','-O2','-Wall','-Wextra','-Werror',
         '-I',src,'-I',HERE/'boost','-I',ROOT/'include',
         HERE/'boost/boost_ode.c',adapter,*[src/f for f in p['sources']],'-L',lib,
         '-lsim_ys_core','-lm','-o',exe]
    if os.name!='nt':
        cmd.append('-Wl,-rpath,'+str(lib))
    subprocess.run(cmd,check=True)
    return exe,p


def execute(exe,c,raw=False,wave=False,wave_path=None):
    plant=c.get('plant','boost')
    engine=select_engine(c)
    if plant not in PLANTS or engine not in ENGINES:
        raise ValueError('plant: boost/buck/pfc/pfc_crest/llc, engine: ode/fast/refined')
    lo,_,hi=PLANTS[plant]
    if set(c)-{'plant','engine'}!=set(KEYS):
        raise ValueError('unknown or missing case fields')
    for i,k in enumerate(KEYS):
        v=c[k]
        if type(v) not in (int,float) or not math.isfinite(v) or v<0 or (i>=4 and type(v)!=int):
            raise ValueError(k)
    if not (0<c['task_ns']<=c['end_ns'] and c['stop_ns']<=c['restart_ns']
            and c['end_ns']//c['task_ns']<=100000):
        raise ValueError('check task rate or command order')
    if not (lo<=c['vin']<=hi and 1<=c['peak_a']<=3 and 0.01<=c['max_step_ns']<=100000
            and c['noise_a']<=10 and c['end_ns']<=100000000):
        raise ValueError(f'{plant} limits: vin {lo}..{hi}, peak_a 1..3, max_step_ns 0.01..100000, noise_a 0..10, end_ns <= 1e8')
    if not (1<=c['half_width_ns']<min(c['pulse_ns'],c['end_ns']-c['pulse_ns'])):
        raise ValueError('pulse must lie strictly inside the simulation window')
    if engine=='fast' and c['noise_a']>0 and c['half_width_ns']>35:
        raise ValueError('fast requires half_width_ns <= 35 or no injection')
    if plant=='pfc_crest' and c['end_ns']>2000000:
        raise ValueError('pfc_crest valid for first 2 ms after line peak')
    env=os.environ.copy()
    env.pop('SIL_WAVE',None)
    if wave or wave_path is not None:
        env['SIL_WAVE']='1'
    if os.name=='nt':
        env['PATH']=str(os.environ.get('SIM_LIB_DIR',ROOT/'build_cmake/lib'))+os.pathsep+env['PATH']
    # Stream long traces to disk. Only the event table needs random access.
    with (wave_path.open('w+',newline='') if wave_path else nullcontext(None)) as trace:
        result=subprocess.run([exe,plant,engine]+(['--unbounded'] if raw else []),
                 input=' '.join(str(c[k]) for k in KEYS)+'\n',text=True,env=env,
                 stdout=trace or subprocess.PIPE,stderr=subprocess.PIPE,timeout=90)
        if result.returncode:
            raise RuntimeError(f"solver exit {result.returncode} {result.stderr[:500]}")
        stats=json.loads(result.stderr)
        if trace:
            trace.seek(0)
        rows=[]
        samples=0
        for row in csv.DictReader(trace or io.StringIO(result.stdout)):
            if row['event']=='sample':
                samples+=1
                if trace:
                    continue
            rows.append(row)
        if (trace or wave) and samples!=stats['accepted']:
            raise ValueError('trace does not match accepted steps')
    if not rows or rows[-1]['event']!='end' or abs(float(rows[-1]['ns'])-c['end_ns'])>1e-5:
        raise ValueError('truncated run')
    return rows,stats


def check(rows,checks):
    errors=[]
    for t,expect in checks:
        matches=[r for r in rows if r['event'] in ('reset','task') and abs(float(r['ns'])-t)<1e-5]
        for k,v in expect.items():
            if len(matches)!=1 or int(matches[0][k])!=v:
                errors.append([t,k,v,matches[0][k] if matches else None])
    if any(int(r['gate']) and (int(r['pin']) or int(r['latch'])) for r in rows):
        errors.append('gate during trip')
    return errors


def save_csv(path,rows):
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('--profile',type=Path,default=DEMO)
    cli.add_argument('--out',type=Path)
    cli.add_argument('--init',type=Path,help='copy a working user firmware and profile into a new directory')
    cli.add_argument('--inspect',type=Path,help='read-only scan for possible firmware entry points')
    cli.add_argument('--sweep',action='store_true',help='check all 15000 narrow-pulse phases against the reference')
    cli.add_argument('--verify',action='store_true',help='also audit the supplied reference firmware')
    cli.add_argument('--plant',choices=PLANTS,help='use a plant preset including its nominal input voltage')
    cli.add_argument('--engine',choices=ENGINES)
    cli.add_argument('--compare',action='store_true',help='validate this profile against refined TR-BDF2')
    cli.add_argument('--events-only',action='store_true',help='skip dense waveform and HTML')
    args=cli.parse_args()
    def configure(p):
        if args.plant:
            p['case'].update(plant=args.plant,vin=PLANTS[args.plant][1])
        if args.engine:
            p['case']['engine']=args.engine
    if args.compare and args.engine=='refined':
        cli.error('choose fast or ode as the candidate')
    if args.inspect:
        from discover import scan
        if not args.inspect.is_dir():
            cli.error('firmware directory missing')
        print(json.dumps(scan(args.inspect),ensure_ascii=False,indent=2))
        return
    if args.init:
        args.init.mkdir(parents=True)
        for name in ('profile.json','supervisor.c','supervisor.h'):
            shutil.copyfile(DEMO.parent/name,args.init/name)
        file=args.init/'profile.json'
        p=json.loads(file.read_text(encoding='utf-8'))
        configure(p)
        file.write_text(json.dumps(p,ensure_ascii=False,indent=2),encoding='utf-8')
        print(file)
        return
    if not args.out:
        cli.error('--out NEW_DIRECTORY required for simulation')
    out=args.out.resolve()
    out.mkdir(parents=True)
    exe,p=build(args.profile,out)
    configure(p)
    c=p['case']
    c['engine']=select_engine(c)
    if args.compare and c['engine']=='refined':
        cli.error('cannot use the reference as its own candidate')
    if c['end_ns']>1000000 and c['engine']=='ode':
        print('Warning: accumulated phase error may change event order. Use --compare or --engine fast.')
    events,stats=execute(exe,p['case'],wave_path=None if args.events_only else out/'wave.csv')
    save_csv(out/'events.csv',events)
    errors=check(events,p.get('checks',[]))
    if args.compare:
        from flow_audit import compare_pair
        ref,rs=execute(exe,dict(p['case'],engine='refined'))
        save_csv(out/'reference.csv',ref)
        metric=compare_pair(ref,events)
        metric['reference_stats']=rs
        if stats['zeno'] or rs['zeno']:
            metric['pass']=False
            metric['reason']='dense event warning'
        (out/'comparison.json').write_text(json.dumps(metric,indent=2))
        if not metric['pass'] or rs['zeno']:
            errors.append('comparison failed, see comparison.json')
    results=dict(stats=stats,errors=errors,checks=len(p.get('checks',[])),profile=p)
    (out/'result.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    from ode_report import render
    if not args.events_only:
        render(out)
    if errors:
        raise SystemExit('State checkpoints failed: '+str(errors))
    if args.verify or args.sweep:
        from ode_audit import audit,scan_phases
        ref=exe if args.profile.resolve()==DEMO else build(DEMO,out/'reference')[0]
        audit(out,ref)
        if args.sweep:
            scan_phases(out,ref,p['case'].get('engine','ode'))
        if not args.events_only:
            render(out)
    print(out/('events.csv' if args.events_only else 'SIM_YS_R18_3.html'))


if __name__=='__main__':
    try:
        main()
    except (KeyError,ValueError,OSError,RuntimeError,subprocess.SubprocessError) as exc:
        raise SystemExit(f'System SIL: {exc}') from exc
