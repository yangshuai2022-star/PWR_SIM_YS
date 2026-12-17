"""SIM YS • discover a firmware folder, link a host port, replay system scenarios."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import project_scan as scan
import project_build as host
import project_tasks as task_runtime
import run_life as life
from run_ode import HERE, ROOT

SYSTEM = HERE/'system'
LI = ROOT/'user_config/projects/li_1k6_tppfc'
LI_MODEL = 'li_tppfc'
MODELS = list(scan.PORTS)+[LI_MODEL]
INTERNAL_PROBES = frozenset(('ctrl_i', 'ctrl_aux'))


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf8')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def signature(index,name):
    return [(f['file'],f['returns'],f['args']) for f in index['functions']
            if f['name']==name and not f['local']]


def reuse_profile(previous, s, cfg):
    """Reuse reviewed choices only for a structurally compatible firmware tree."""
    old = read(previous/'project.json')
    prior = read(previous/'scan.json')
    if old.get('model') not in scan.PORTS or old.get('review') or 'adapter' in old:
        raise ValueError('复用需要已核对的通用声明式工程')
    if s['guess'] and s['guess']!=old['model']:
        raise ValueError('模型不一致，需重新接入')
    review = list(cfg['review'])
    if 'defines' in prior and prior['defines']!=old.get('defines',[]):
        review.append('defines 变化，请复核受影响的编译路径')
    if 'context_adapter' in old:
        before = prior.get('contract',{})
        for key,sha in host.contract(old).items():
            if before.get(key)!=sha:
                review.append('配置变化，请复核 '+key)
        if host.fingerprint(prior['functions'])!=host.fingerprint(s['functions']):
            review.append('上下文入口、原型或调用关系变化')
    for role,value in {**old.get('bindings',{}), **old.get('tasks',{})}.items():
        name = value[0] if isinstance(value,list) else value.removesuffix('()')
        before,now = signature(prior,name),signature(s,name)
        if before!=now or (isinstance(value,list) and len(now)!=1):
            review.append('函数原型或来源变化 '+role+' '+name)
        if isinstance(value,str) and value in prior['choices'].get(role, ()) and value not in s['choices'].get(role, ()):
            review.append('读取接口变化 '+role+' '+value)
    if prior['units']!=s['units'] or prior['database']!=s['database']:
        review.append('编译数据库变化，核对构建宏、文件和 include 路径')
    if set(prior['sources'])!=set(s['sources']):
        review.append('工程源文件清单变化')
    if prior['cycles']!=s['cycles'] or prior['enums']!=s['enums']:
        review.append('时间常量或枚举候选变化，核对采样周期和状态码')
    old['review'] = list(dict.fromkeys(review))
    s['missing'] = old['review']
    return old,read(previous/'cases.json')


def inspect_target(root, database, out):
    try:
        return scan.inspect(root,database)
    except (ValueError,KeyError,TypeError,OSError) as exc:
        from project_intake import emit
        out.mkdir(parents=True)
        partial = dict(sources=[],headers=[],functions=[],units=[],issues=[],builds=[],cycles=[],
                       enums=[],database=database,missing=[])
        emit(out,partial,dict(model=None),root,'target',error='--database '+str(database)+' '+str(exc))
        raise


def init(root, folder, model=None, database=None, reuse=None, profile=None, cases_file=None):
    from project_intake import emit
    root, folder = root.resolve(), folder.resolve()
    if folder.is_relative_to(root):
        raise ValueError('接入目录应位于固件目录之外')
    s = inspect_target(root,database,folder)
    if profile and (reuse or model):
        raise ValueError('--profile 不能和 --reuse 或 --model 合用')
    if cases_file and not profile:
        raise ValueError('--cases 需要 --profile')
    if reuse:
        if model:
            raise ValueError('--model 和 --reuse 只选一个')
        model = read(reuse/'project.json')['model']
        if model not in scan.PORTS:
            raise ValueError('复用仅限通用声明式工程')
    model = model or s['guess']
    missing = []
    cases = {}
    if profile:
        import project_context
        cfg = read(profile)
        model = cfg['model']
        if model!='pfc_dab' or 'context_adapter' not in cfg:
            raise ValueError('--profile 需要 pfc_dab context_adapter')
        cases = read(cases_file or profile.with_name('cases.json'))
        found = project_context.discover(root,s,cfg)
        missing = found['issues']
        if cfg.get('target_database')!=s['database']:
            missing.append('target_database 与所选 --database 不一致，请核对目标并更新 profile')
        cfg['review'] = list(dict.fromkeys(cfg.get('review',[])+missing))
        s['context'] = found
    elif model == LI_MODEL:
        if s['guess'] != model:
            raise ValueError('未匹配 LI 预设，不能直接使用其 BSP')
        if s['database']:
            s['issues'].append('LI 只使用仓库固定 Host 清单和宏，数据库仅限定扫描范围。')
        cfg = dict(model=model, names=dict(enumerate('停机 初始化 电网检查 预充 就绪 软启动 运行 故障'.split())))
        suite = read(LI/'system_cases.json')
        for k, title in zip(('restart','trip_reset','soft_stop'),('开关机与重启','保护与复归','软启动中停机')):
            cases[k] = dict(suite[k], title=title)
    else:
        cfg = dict(model=model)
        binds, headers = {}, []
        if model:
            sample = SYSTEM/'buck.json' if model=='buck' else SYSTEM/'chain_demo/app.json'
            cfg = read(sample)
            cases = read(sample.with_name('buck_cases.json' if model=='buck' else 'cases.json'))
            binds, headers, missing = scan.mapping(s, model)
            if model == 'pfc_dab' and not missing:
                for opt in ('ctrl_i', 'ctrl_aux'):
                    for ctx in [c for c in s.get('contexts', [])]:
                        expr = f"{ctx['object']}.{opt}"
                        if f' {opt}' in (root / ctx['header']).read_text(errors='replace') or f',{opt}' in (root / ctx['header']).read_text(errors='replace'):
                            binds.setdefault(opt, expr)
                            break
        else:
            missing.append('model')
        excluded = {f['file'] for f in s['functions'] if f['name']=='main'}
        units = s['units']
        sources = [p for p in s['sources'] if p.endswith('.c') and p not in excluded]
        if not sources:
            missing.append('sources')
        review = []
        if excluded:
            review.append('含 main 的文件未参与 Host 编译，请核对 '+', '.join(sorted(excluded)))
        if s['database'] or any('多个编译数据库' in w for w in s['issues']):
            review.extend(s['issues'])
        if units:
            cfg['defines'] = host.common(units,'defines')
        elif model == 'pfc_dab':
            cfg['defines'] = []  # Never impose a demo watchdog on a new project.
        contexts = [scan.context_for(s,arg) for f in s['functions'] if not f['local']
                    and any(isinstance(v,list) and v[0]==f['name'] and 'context' in v[1]
                            for v in binds.values()) for arg in f['args'] if '*' in arg]
        if contexts and all(c and c==contexts[0] for c in contexts):
            cfg['context'] = contexts[0]
        elif contexts:
            missing.append('context 必须是唯一可见对象')
        cfg.update(sources=sources, headers=headers, include_dirs=host.common(units,'include_dirs'),
                   bindings=binds, review=review)
    if not profile and model in scan.PORTS and any(x not in ('sources','model') for x in missing):
        s['issues'].append('请补齐映射与声明。未知指针接口需要手写 adapter。')
    s['missing'] = missing
    if reuse:
        cfg,cases = reuse_profile(reuse,s,cfg)
    s['defines'] = cfg.get('defines',[])
    if 'context_adapter' in cfg:
        if reuse:
            for h,sha in read(reuse/'scan.json').get('header_sha256',{}).items():
                if not (root/h).is_file() or digest(checked(root,h))!=sha:
                    cfg['review'].append('头文件或原型变化 '+h)
            import project_context
            s['context'] = project_context.discover(root,s,cfg)
            cfg['review'] = list(dict.fromkeys(cfg['review']+s['context']['issues']))
            s['missing'] = cfg['review']
        s['contract'] = host.contract(cfg)
        s['header_sha256'] = {h:digest(checked(root,h)) for h in cfg['headers']}
    try:
        cfg['firmware'] = Path(os.path.relpath(root, folder)).as_posix()
    except ValueError:
        cfg['firmware'] = str(root)
    folder.mkdir(parents=True)
    for name, data in [('scan',s),('project',cfg),('cases',cases)]:
        save(folder/(name+'.json'),data)
    emit(folder,s,cfg,root,'scan')
    print('SCAN',model or 'unknown',len(s['functions']),'functions | 缺项',s['missing'],'|',folder/'intake.html')
    return s, cfg


def port(cfg):
    chain = cfg['model']=='pfc_dab'
    prefix, typ = ('chain','Chain') if chain else ('life','Life')
    entries, outputs = scan.PORTS[cfg['model']]
    optional_outputs = ('ctrl_i', 'ctrl_aux') if chain else ()
    bind = cfg['bindings']
    active = {spec['role'] for spec in task_runtime.schedule(cfg)} | {'init','trip'}
    required = (set(entries) & active) | set(outputs)
    allowed = set(entries+outputs) | set(optional_outputs)
    if (required - set(bind)) or (set(bind) - allowed):
        raise ValueError('bindings 缺项或多余项 '+str((required - set(bind)) | (set(bind) - allowed)))
    src = ['#include "'+prefix+'_port.h"']
    for h in cfg['headers']:
        if not re.fullmatch(r'[\w ./+-]+\.h', h):
            raise ValueError('header '+h)
        src.append('#include "'+h+'"')
    mcu = cfg.get('schedule_mode') == 'mcu'
    if mcu:
        import project_irq
        src.append(project_irq.generate(cfg))
    for key in entries:
        fn, args = bind[key] if key in active else ('', [])
        if key in active and (not re.fullmatch(scan.ID, fn) or not isinstance(args,list)):
            raise ValueError('请绑定 '+key)
        sig, values = 'void', {}
        if key=='trip' and not chain:
            sig, values = 'double time_s,int reason', dict(time_s='time_s',reason='reason')
        elif key in ('trip','receive'):
            sig, values = 'uint64_t ns', dict(ns='ns',us='ns/1000',time_s='ns*1e-9')
            if key=='receive':
                sig += ',int request,int reset'
                values.update(request='request',reset='reset')
        elif key!='init':
            sig = 'const '+typ+'Input *in'
            fields = ['ns','bus_v','output_v','pin']+(['vac_rms'] if chain else ['current_a','request'])
            values = {k:'in->'+k for k in fields}
            values.update(us='in->ns/1000',time_s='in->ns*1e-9')
        if 'context' in args:
            obj = cfg.get('context',{}).get('object','')
            if not re.fullmatch(scan.ID,obj) or args.count('context')!=1:
                raise ValueError('context 需要单个可见对象')
            values['context'] = '&'+obj
        if any(x not in values for x in args):
            raise ValueError(key+' 参数应从这些信号选择 '+str(list(values)))
        params = ','.join(values[x] for x in args)
        body = f'{fn}({params});' if key in active else ''
        if key == 'init' and mcu:
            body += ' sil_irq_check();'
        src.append(f'void {prefix}_{key}({sig}) {{ {body} }}')
    src.extend(task_runtime.generate_jobs(cfg))
    src.append(f'{typ}Output {prefix}_read(void) {{\n    return ({typ}Output){{')
    for k in outputs + [x for x in optional_outputs if x in bind]:
        expr = bind[k]
        if not re.fullmatch(r'[A-Za-z_]\w*(?:\.\w+)*(?:\(\))?',expr):
            raise ValueError('请绑定 '+k+' 到变量、结构体成员或无参 getter')
        src.append('        .'+k+' = '+expr+',')
    return '\n'.join(src+['    };','}',''])


def checked(root, name, directory=False):
    f = (root/name).resolve()
    if not f.is_relative_to(root) or not (f.is_dir() if directory else f.is_file()):
        raise ValueError('核对工程路径 '+str(name))
    return f


def env_li(root):
    return dict({k:v for k,v in os.environ.items() if not k.startswith('LI_')},
                LI_SYSTEM_SIL='1',LI_FIRMWARE=str(root))


def build(folder, cfg, exe, out, audit=False, current=None):
    root = (folder/cfg['firmware']).resolve()
    cc = os.environ.get('CC','cc')
    model = cfg['model']
    if model not in MODELS or cfg.get('review'):
        raise ValueError('未选择受支持的功率级模型，见 intake_status.json' if model not in MODELS
                         else '待审核项目 '+str(cfg['review']))
    commands = []
    effective = []
    extra = []
    current = current or scan.inspect(root)
    if model==LI_MODEL:
        if set(cfg)!={'model','names','firmware'} or scan.inspect(root)['guess']!=model:
            raise ValueError('LI 预设仅支持固定 build.sh 与原工程结构')
        subprocess.run(['sh',LI/'build.sh',exe],env=dict(env_li(root),LI_CAPTURE_UNITS=str(int(audit))),check=True,timeout=90)
        src = re.findall(r'"\$fw/([^"]+\.c)"',(LI/'build.sh').read_text())
        adapter = LI/'system_sil.c'
    else:
        src = cfg['sources']
        if not src or any(not x.endswith('.c') for x in src):
            raise ValueError('请指定 Host C 源文件')
        prior = read(folder/'scan.json') if (folder/'scan.json').exists() else {}
        effective = host.profiles(cfg,current,prior)
        host.check_schedule(cfg,current,audit_pending=audit)
        if sum(k in cfg for k in ('adapter','bindings','context_adapter'))!=1:
            raise ValueError('adapter、bindings、context_adapter 只能选一个')
        if 'context_adapter' in cfg:
            import project_context
            for key,sha in prior.get('contract',{}).items():
                if host.contract(cfg).get(key)!=sha:
                    raise ValueError('旧配置变化 '+key+'，核对原型、测量比例及宏后重新 init --profile')
            for h,sha in prior.get('header_sha256',{}).items():
                if digest(checked(root,h))!=sha:
                    raise ValueError('头文件或原型变化 '+h+'，请重新审核')
            findings = project_context.discover(root,current,cfg)['issues']
            if findings:
                raise ValueError('；'.join(findings))
            project_context.generate(root,cfg,out,current)
            adapter = out/'generated_port.c'
            extra = [out/'virtual_hal.c']
        elif 'adapter' in cfg:
            if 'bindings' in cfg:
                raise ValueError('adapter 和 bindings 只能选一个')
            adapter = checked(folder,cfg['adapter'])
        else:
            if prior and 'functions' in prior:
                for role,value in {**cfg['bindings'],**cfg.get('tasks',{})}.items():
                    name = value[0] if isinstance(value,list) else value.removesuffix('()')
                    if signature(prior,name)!=signature(current,name):
                        raise ValueError('函数原型或来源变化 '+role+' '+name+'，请重新 init 核对')
            for h in cfg['headers']:
                checked(root,h)
            adapter = out/'generated_port.c'
            if 'context' in cfg:
                host.check_context(cfg,current,root)
            adapter.write_text(port(cfg),encoding='utf8')
        buck = model=='buck'
        runner = life.DIR/'runner.c' if buck else SYSTEM/'chain_runner.c'
        if task_runtime.enabled(cfg):
            header = task_runtime.generate_header(cfg)
            (out/'generated_tasks.h').write_text(header,encoding='utf8')
            (exe.parent/'generated_tasks.h').write_text(header,encoding='utf8')
        commands = host.compile_host(cc,cfg,root,exe,runner,adapter,effective,extra,ROOT,audit,checked)
    receipt = dict(status='LINKED', model=model,compiler=subprocess.check_output([cc,'--version'],text=True).splitlines()[0],
                   sources={x:digest(checked(root,x)) for x in src}, defines=cfg.get('defines',[]),
                   adapter_sha256=digest(adapter), binary_sha256=digest(exe), project_sha256=digest(folder/'project.json'))
    receipt.update(firmware=str(root),target=current['database'] or ('LI build.sh' if model==LI_MODEL else 'Host C99'),
                   host_compile=commands,li_script_sha256=digest(LI/'build.sh') if model==LI_MODEL else None,
                   target_units=current['units'],effective_units=effective,
                   host_profile={k:cfg.get(k,[]) for k in ('defines','include_dirs')},
                   generated={x.name:digest(x) for x in out.iterdir() if x.suffix in ('.c','.h')},
                   headers={x:digest(checked(root,x)) for x in cfg.get('headers',[])})
    receipt['source_sha256'] = host.fingerprint([receipt['sources'],receipt['headers']])
    if model != LI_MODEL:
        receipt['schedule'] = task_runtime.schedule(cfg)
    save(out/'build.json',receipt)
    return receipt


def chain(exe, periods, case, dest, dt, observe=None):
    keys = ['pin','vac','load_ohm','link','request','reset']
    end = case['ms']*1000000
    events = {}
    for t,k,v in case['inputs']:
        code = keys.index(k)
        if (type(t)!=int or not 0<=t<=end or (t,code) in events or type(v) not in (int,float)
            or not math.isfinite(v) or (v<0 if k=='vac' else v<0.1 if k=='load_ohm' else v not in (0,1))):
            raise ValueError('invalid input '+str([t,k,v]))
        events[t,code]=v
    if set(periods)!={'frame','system','pfc','dab'} or any(type(x)!=int or not 0<x<=60000000000 for x in periods.values()):
        raise ValueError('periods_ns')
    lines = [' '.join(map(str,[end,dt,*[periods[k] for k in ('frame','system','pfc','dab')],len(events)]))]
    lines.extend(f'{t} {code} {v}' for (t,code),v in sorted(events.items()))
    env = dict(os.environ)
    env.pop('SIM_YS_OBSERVE_START_NS',None)
    env.pop('SIM_YS_OBSERVE_STOP_NS',None)
    if observe is not None:
        start, stop = observe
        if (type(start) is not int or type(stop) is not int or not 0 <= start <= stop or
                stop-start > 10000000):
            raise ValueError('observe window must be nonnegative and at most 10000000 ns')
        if start <= end:
            env.update(SIM_YS_OBSERVE_START_NS=str(start),SIM_YS_OBSERVE_STOP_NS=str(min(stop,end)))
    with (dest/'trace.csv').open('w') as f:
        run = subprocess.run([exe],input='\n'.join(lines)+'\n',stdout=f,stderr=subprocess.PIPE,text=True,
                             env=env,timeout=90,check=True)
    counts = json.loads(run.stderr)
    first = counts.pop('first_ns')
    if first!=[0,0,0,0]:
        raise ValueError('任务首次执行相位不符 '+str(first))
    if counts!=dict(inputs=len(events),**{k:end//p+1 for k,p in periods.items()}):
        raise ValueError('task count mismatch')
    return counts


def matches(r,q):
    if not q or set(q)-r.keys():
        raise ValueError('invalid check '+str(q))
    return all(v[0]<=r[k]<=v[1] if isinstance(v,list) else r[k]==v for k,v in q.items())


def observed_internal_fields(cfg):
    """Return internal probes backed by the selected firmware adapter."""
    if cfg.get('model') != 'pfc_dab':
        return frozenset()
    if 'context_adapter' in cfg:
        reads = cfg['context_adapter'].get('reads', {})
        return INTERNAL_PROBES & set(reads)
    if 'bindings' in cfg:
        return INTERNAL_PROBES & set(cfg['bindings'])
    return frozenset()


def require_observed_fields(cfg, fields):
    """Reject acceptance criteria that would otherwise read a generated zero."""
    required = set(fields) & INTERNAL_PROBES
    missing = sorted(required - observed_internal_fields(cfg))
    if missing:
        raise ValueError('未绑定内部探针 '+', '.join(missing)+'，不能作为验收或探索指标')


def _case_observed_fields(cfg, case):
    fields = set()
    for check in cfg.get('forbid', []):
        if isinstance(check, dict):
            fields.update(check)
    for name in ('checks', 'holds', 'responses'):
        for item in case.get(name, []):
            if isinstance(item, (list, tuple)) and item and isinstance(item[-1], dict):
                fields.update(item[-1])
    for rule in case.get('event_checks', []):
        if isinstance(rule, dict) and isinstance(rule.get('expect'), dict):
            fields.update(rule['expect'])
    return fields


def event_evidence(rows, rules):
    """Judge every occurrence on its own row. Later callbacks cannot satisfy it."""
    if not isinstance(rules,list):
        raise ValueError('event_checks must be a list')
    seen, reports = set(), []
    for rule in rules:
        if not isinstance(rule,dict) or set(rule)!={'id','risk','event','expect','alternative','falsifier'}:
            raise ValueError('event_checks require id, risk, event, expect, alternative, falsifier')
        if not all(isinstance(rule[k],str) and rule[k].strip() for k in rule if k!='expect'):
            raise ValueError('empty event evidence field')
        key, q = rule['id'],rule['expect']
        if key in seen or not isinstance(q,dict) or not q or 'event' in q:
            raise ValueError('duplicate id or invalid expectation '+key)
        seen.add(key)
        for field,v in q.items():
            bounds = v if isinstance(v,list) else [v,v]
            if (len(bounds)!=2 or any(type(x) not in (int,float) or not math.isfinite(x) for x in bounds)
                or bounds[0]>bounds[1] or not rows or field not in rows[0]):
                raise ValueError('invalid event field or range '+field)
        count = failures = 0
        first = None
        for i,r in enumerate(rows):
            if r['event']!=rule['event']:
                continue
            count += 1
            ok = matches(r,q)
            if not ok:
                failures += 1
            if count==1 or (not ok and failures==1):
                first = dict(ns=r['ns'],csv_line=i+2,actual={k:r[k] for k in q},
                             context=[dict(csv_line=j+2,**rows[j]) for j in
                                      range(max(i-1,0),min(i+2,len(rows)))])
        status = 'NOT_OBSERVED' if not count else 'FAIL' if failures else 'PASS'
        reports.append(dict(**rule,status=status,count=count,violations=failures,sample=first))
    return reports


def verify(cfg,c,rows,first=None,*,discovery=False):
    errors = []
    def fail(msg, index=None):
        if first is not None and index is not None and index < first.get('index',len(rows)):
            first.update(index=index, ns=rows[index]['ns'], csv_line=index+2, reason=msg,
                         rows=rows[max(0,index-1):index+2])
        if len(errors)<12 and msg not in errors:
            errors.append(msg)
    path = []
    by_time = {}
    end = c['ms']*1000000
    if (not discovery and not c.get('path')) or rows[-1]['ns']!=end or rows[-1]['event']!='end':
        raise ValueError('path missing or trace incomplete')
    for q in [*cfg['forbid'], *(item[-1] for k in ('checks','holds','responses') for item in c.get(k,[]))]:
        if not isinstance(q,dict) or not q:
            raise ValueError('invalid check '+str(q))
        for value in q.values():
            bounds = value if isinstance(value,list) else [value,value]
            if len(bounds)!=2 or any(type(x) not in (int,float) or not math.isfinite(x) for x in bounds) or bounds[0]>bounds[1]:
                raise ValueError('invalid check '+str(q))
    for i,r in enumerate(rows):
        t = r['ns']
        if (by_time and t<last_time) or any(not math.isfinite(v) for k,v in r.items() if k!='event'):
            raise ValueError('invalid trace')
        by_time[t] = i
        last_time = t
        s = int(r['system'])
        if not path or path[-1]!=s:
            if str(s) not in cfg['names'] or (path and [path[-1],s] not in cfg['edges']):
                fail(f'{t:g} ns 非法转移 {path[-1:]} → {s}',i)
            path.append(s)
            if not discovery and first is not None and path != c['path'][:len(path)] and 'index' not in first:
                fail(f"{t:.3f} ns 状态路径偏离 {path}",i)
        for q in cfg['forbid']:
            if matches(r,q):
                fail(f'{t:.3f} ns 禁止组合 {q}',i)
    if not discovery and path!=c['path']:
        fail('状态路径不符 实测 '+str(path)+' 预期 '+str(c['path']))
    for t,q in c.get('checks',[]):
        i = by_time.get(t)
        if i is None or not matches(rows[i],q):
            actual = None if i is None else {k:rows[i][k] for k in q}
            fail(f'{t} ns 检查 {q} 实测 {actual}',i)
    for start,stop,q in c.get('holds',[]):
        if start not in by_time or stop not in by_time or not start<stop<=end:
            fail(f'保持区间边界缺失 {start}..{stop}')
        for i,r in enumerate(rows):
            if start<=r['ns']<stop and not matches(r,q):
                fail(f"{r['ns']:.3f} ns 未保持 {q}",i)
                break
    for trigger,dt,q in c.get('responses',[]):
        hits = [i for i,r in enumerate(rows) if r['event']==trigger]
        if type(dt)!=int or dt<0:
            raise ValueError('deadline must be nonnegative ns')
        if not hits:
            fail('未触发 '+trigger)
        for i in hits:
            t = rows[i]['ns']
            j = i
            while j<len(rows) and rows[j]['ns']<=t+dt and not matches(rows[j],q):
                j+=1
            if j==len(rows) or rows[j]['ns']>t+dt:
                fail(f'{t:.3f} ns {trigger} 超过 {dt} ns 未满足 {q}',i)
    return errors,path


def compare_chain(rows, other):
    if len(rows)!=len(other):
        raise ValueError('trace length mismatch')
    maxima = {}
    for a,b in zip(rows,other):
        for k in a:
            if k in ('bus_v','output_v','pfc_w','shift','reference_v','ctrl_i','ctrl_aux'):
                diff = abs(a[k]-b[k])
                if not diff<=1e-5:
                    raise ValueError((a['ns'],k,diff))
                maxima[k] = max(maxima.get(k,0),diff)
            elif a[k]!=b[k]:
                raise ValueError((a['ns'],k,a[k],b[k]))
    return dict(records=len(rows),max_abs=maxima)


def run_case(cfg,c,exe,dest,compare,observe=None,*,discovery=False):
    model = cfg['model']
    dest.mkdir()
    errors, comparison, evidence = [], None, []
    first, schedule = {}, {}
    require_observed_fields(cfg, _case_observed_fields(cfg, c))
    if model==LI_MODEL:
        if 'event_checks' in c:
            raise ValueError('LI sparse windows cannot certify individual events')
        if compare:
            raise ValueError('LI uses native system_test assertions, remove --compare')
        sys.path.insert(0,str(LI))
        import system_test as li
        sys.path.pop(0)
        c = li.expand(c)
        env = env_li(Path(cfg['firmware']))
        if c.get('audit_stop'):
            env['LI_AUDIT_STOP']='1'
        with (dest/'trace.csv').open('w') as f:
            subprocess.run([exe],input=li.encode(c),text=True,stdout=f,env=env,check=True,timeout=120)
        rows = list(life.read(dest))
        result = li.check(rows,c)
        errors, path = result['errors'], result['states']
        stats = dict(control_calls=result['control_calls'])
        for r in rows:
            r.update(ns=r['tick']*1e9/60000,system=r['state'],gate=r['enable'],bus_v=r['vbus_v'],event='tick')
    else:
        if type(c['ms'])!=int or not 0<c['ms']<=60000:
            raise ValueError('ms')
        periods = cfg['periods_ns']
        if model=='buck':
            args = dict(end_ns=c['ms']*1000000,supervisor_ns=periods['system'],control_ns=periods['control'],
                        inputs=c['inputs'],oc_a=c.get('oc_a',5))
            stats = life.execute(exe,args,'lift',dest)
            errors.extend(life.evaluate(dest,args,stats)[0])
        else:
            if observe is not None and model!='pfc_dab':
                raise ValueError('observe window only supports pfc_dab')
            stats = chain(exe,periods,c,dest,5000,observe)
        rows = list(life.read(dest))
        for field in ('checks','holds','responses'):
            for item in c.get(field,[]):
                if not isinstance(item[-1],dict) or set(item[-1])-rows[0].keys():
                    raise ValueError('invalid check '+str(item[-1]))
        violations,path = verify(cfg,c,rows,first,discovery=discovery)
        evidence = event_evidence(rows,c.get('event_checks',[]))
        for proof in evidence:
            if proof['status']=='PASS':
                continue
            sample = proof['sample']
            point = 'trace.csv line '+str(sample['csv_line']) if sample else 'no trigger'
            reason = ' '.join([proof['risk'],proof['id'],proof['status'],point])
            errors.append(reason)
            if sample and sample['csv_line']<=first.get('csv_line',len(rows)+1):
                i = sample['csv_line']-2
                first.update(index=i, ns=sample['ns'], csv_line=i+2, reason=reason,
                             rows=rows[max(0,i-1):i+2])
        if first:
            i = first['index']
            with (dest/'trace.csv').open() as src, (dest/'first_deviation.csv').open('w',newline='') as dst:
                reader = csv.reader(src)
                writer = csv.writer(dst)
                writer.writerow(next(reader))
                for j,line in enumerate(reader):
                    if j>i+1:
                        break
                    if j>=i-1:
                        writer.writerow(line)
        for k,period in periods.items():
            field = {'system':'tasks','control':'loops'}[k] if model=='buck' else k
            calls = stats[field]
            if calls != c['ms']*1000000//period+1:
                raise ValueError('task count mismatch '+k)
            schedule[k] = dict(period_ns=period,first_ns=0,calls=calls)
        if model=='pfc_dab':
            schedule['frame']['delivered'] = sum(r['event']=='frame' for r in rows)
        else:
            for key,label in [('control','control'),('system','system')]:
                if next(r['ns'] for r in rows if r['event']==label)!=0:
                    raise ValueError('unexpected first phase '+key)
        errors.extend(violations)
        if compare:
            with tempfile.TemporaryDirectory() as tmp:
                ref = Path(tmp)
                if model=='buck':
                    life.execute(exe,args,'cycle',ref)
                    comparison = life.compare(dest,ref)
                else:
                    chain(exe,periods,c,ref,2500,observe)
                    comparison = compare_chain(rows,list(life.read(ref)))
    changes = []
    wave = []
    last = None
    for i,r in enumerate(rows):
        key = tuple(r.get(k) for k in ('system','stage','fault','gate','latched','pin'))
        point = [round(r['ns']/1e6,9),int(r['system']),int(r['fault']),int(r['gate']),
                 round(r['bus_v'],5),round(r['output_v'],5) if 'output_v' in r else None]
        if key!=last:
            changes.append(point+[r['event'],r.get('stage'),r.get('latched')])
        if key!=last or i%max(1,len(rows)//600)==0 or i==len(rows)-1:
            wave.append(point)
        last = key
    if model=='pfc_dab':
        order = '反馈积分 → 外部输入 → 收帧 → 系统 → PFC → DAB。各任务读取同刻模型反馈，命令经引脚屏蔽后作用于下一积分区间。'
        protection = ('trip 行在故障入口返回后采集。pin=1 可独立关断两级，不能单独证明软件锁存。'
                      '核对 clear 行的 latched 和两级 gate，以及复归前全部保持记录。撤销后提前恢复门控可推翻持续封锁结论。')
    elif model=='buck':
        order = '模型反馈 → 外部输入 → 系统 → 控制 → PWM 周期。实际开关边沿见 pwm.csv。'
        protection = '引脚或过流可独立关断。核对锁存、许可、撤销后保持及复归。单个 gate=0 不能证明持续无脉冲。'
    else:
        order = 'LI 专用调度，稀疏记录不推断未采集的任务相位。'
        protection = 'LI enable 仅表示软件使能。硬件封锁和真实 PWM 行为 UNKNOWN。'
    status = 'FAIL' if errors else ('OBSERVED' if discovery else 'PASS')
    return dict(event_evidence=evidence,title=c.get('title',''),order=order,protection=protection,status=status,errors=errors,states=path,
                stats=stats,comparison=comparison,transitions=changes,wave=wave,trace_sha256=digest(dest/'trace.csv'),
                first_deviation=first or None,schedule=schedule,events=event_timeline(rows),
                observed_internal_fields=sorted(observed_internal_fields(cfg)))


def event_timeline(rows):
    keys = ('system','stage','fault','latched','pin','request','reset','permit','pfc_cmd','dab_cmd',
            'pfc_gate','dab_gate','gate')
    last = None
    events = []
    for i,r in enumerate(rows):
        state = {k:r[k] for k in keys if k in r}
        if state!=last or r['event'] in ('trip','clear','reset','request','oc'):
            events.append(dict(csv_line=i+2,ns=r['ns'],event=r['event'],bus_v=r['bus_v'],
                               output_v=r.get('output_v'),**state))
        last = state
    return events


def write_analysis(out,analysis,baseline=None,model=None):
    import project_report as report
    if baseline:
        from project_analysis import diff
        previous = read(baseline/'analysis.json')
        if previous['mode']!=analysis['mode'] or previous.get('model')!=model:
            raise ValueError('对照必须使用同一分析模式和模型')
        analysis['diff'] = diff(previous,analysis)
    analysis['model'] = model
    save(out/'analysis.json',analysis)
    report.results(out/'analysis.html',[dict(model=model,analysis=analysis)])
    print('AST',len(analysis['units']),'units',len(analysis['tasks']),'tasks',analysis['issues'])


def investigate(root,out,database,baseline=None):
    import project_analysis as pa
    root = root.resolve()
    if out.resolve().is_relative_to(root):
        raise ValueError('分析目录须位于固件之外')
    s = inspect_target(root,database,out)
    out.mkdir(parents=True)
    try:
        a = pa.from_database(root,s)
        write_analysis(out,a,baseline)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        from project_intake import emit
        emit(out,s,dict(model=s['guess']),root,'target',error=str(exc))
        raise
    import project_report as report
    s['missing'] = [] if s['guess'] else ['model']
    save(out/'scan.json',s)
    report.results(out/'analysis.html',[dict(label=database or s['database'],scan=s,analysis=a)])
    from project_intake import emit
    emit(out,s,dict(model=s['guess']),root,'target',analysis=a)
    return int(a['incomplete'])


def launch(folder,out,test=False,compare=False,audit=False,baseline=None,observe=None):
    from project_intake import emit
    cfg = read(folder/'project.json')
    root = (folder/cfg['firmware']).resolve()
    if out.resolve().is_relative_to((folder/cfg['firmware']).resolve()):
        raise ValueError('输出目录不能放在固件目录中')
    out.mkdir(parents=True)
    prior = read(folder/'scan.json') if (folder/'scan.json').is_file() else {}
    current = prior
    stage = 'link'
    try:
        current = scan.inspect(root, prior.get('database'))
        current['missing'] = prior.get('missing',[])
        rc = _launch(folder,out,cfg,current,test,compare,audit,baseline,observe)
        stage = 'run' if test else 'link'
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        if (out/'build.json').exists() and test:
            stage = 'run' if not audit or (out/'analysis.json').exists() else 'link'
        emit(out,current,cfg,root,stage,error=str(exc))
        raise
    analysis = read(out/'analysis.json') if (out/'analysis.json').exists() else None
    emit(out,current,cfg,root,stage,analysis=analysis)
    return rc


def _launch(folder,out,cfg,current,test,compare,audit,baseline,observe=None):
    import project_report as report
    from xml.etree import ElementTree as xml
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp)/('sil.exe' if os.name=='nt' else 'sil')
        if audit:
            import project_analysis as pa
        receipt = build(folder,cfg,exe,out,audit,current)
        analysis = None
        if audit:
            root = (folder/cfg['firmware']).resolve()
            li = cfg['model']==LI_MODEL
            analysis = pa.analyze(exe.parent.glob('*.i'),root,LI if li else Path.cwd(),cfg,
                                  receipt['sources'],'host')
            analysis['binary_sha256'] = receipt['binary_sha256']
            analysis['profiles'] = receipt['effective_units']
            write_analysis(out,analysis,baseline,cfg['model'])
            if analysis['incomplete']:
                raise ValueError('分析未完成，请看 analysis.json 或不带 --audit 复跑')
            if not li:
                host.check_schedule(cfg,current,analysis)
        print('LINKED',cfg['model'],len(receipt['sources']),'C files')
        if not test:
            return 0
        cases = read(folder/'cases.json')
        if not isinstance(cases,dict) or not cases:
            raise ValueError('empty suite')
        suite = xml.Element('testsuite',name=cfg['model'],tests=str(len(cases)))
        results = {}
        visited = set()
        failed = blocked = 0
        for name,c in cases.items():
            if not name.isidentifier():
                raise ValueError(name)
            node = xml.SubElement(suite,'testcase',name=name)
            try:
                if cfg['model']!=LI_MODEL:
                    extra = set(c)-{'inputs','ms','path','title','checks','responses','holds','event_checks'}
                    if cfg['model']=='buck':
                        extra.discard('oc_a')
                    if extra:
                        raise ValueError('unknown case keys '+str(extra))
                r = run_case(cfg,c,exe,out/name,compare,observe)
            except (ValueError,OSError,RuntimeError,KeyError,TypeError,IndexError,OverflowError,StopIteration,subprocess.SubprocessError) as exc:
                r = dict(title=name,status='BLOCKED',states=[],errors=[str(exc)],wave=[],transitions=[])
            visited.update(zip(r['states'],r['states'][1:]))
            results[name] = r
            if r['status']=='BLOCKED':
                blocked += 1
                xml.SubElement(node,'error').text=str(r['errors'])
            elif r['errors']:
                failed += 1
                xml.SubElement(node,'failure').text=str(r['errors'])
            print(r['status'],name,r['states'],r['errors'][:2])
    suite.set('errors',str(blocked))
    suite.set('failures',str(failed))
    xml.ElementTree(suite).write(out/'junit.xml',encoding='utf-8')
    data = dict(model=cfg['model'],names=cfg['names'],results=results,observed=sorted(visited),
                missed=sorted(set(map(tuple,cfg.get('edges',[])))-visited),suite_sha256=digest(folder/'cases.json'))
    if observe is not None:
        data['observation'] = dict(start_ns=observe[0],stop_ns=observe[1],tasks=['pfc','dab'])
    evidence = {k:r['event_evidence'] for k,r in results.items() if r.get('event_evidence')}
    if evidence:
        save(out/'risk_evidence.json',dict(binary_sha256=receipt['binary_sha256'],
             suite_sha256=data['suite_sha256'],traces={k:results[k]['trace_sha256'] for k in evidence},
             cases=evidence))
    data['build'] = receipt
    if cfg['model'] != LI_MODEL:
        save(out/'cases.json', cases)
    if analysis is not None:
        analysis['proposals'] = pa.proposals(cfg,cases,results)
        save(out/'drafts.json',analysis['proposals'])
        data['analysis'] = analysis
    save(out/'results.json',data)
    report.results(out/'report.html',[data])
    return 2 if blocked else int(failed>0)


def picker():
    """Optional folder picker for local desktops. Never compile or run firmware here."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox
        import webbrowser
        try:
            window = tk.Tk()
        except tk.TclError as exc:
            raise RuntimeError('无桌面环境，请使用 project.py init') from exc
        window.withdraw()
    except (ImportError,RuntimeError) as exc:
        raise RuntimeError('桌面组件缺失，请使用 project.py init') from exc
    try:
        src = filedialog.askdirectory(title='选择固件工程根目录')
        if not src:
            return 0
        root = Path(src).resolve()
        home = filedialog.askdirectory(title='选择存放接入结果的父目录，须在固件之外',
                                       initialdir=str(root.parent))
        if not home:
            return 0
        folder = Path(home)/(root.name+'_SIL')
        for i in range(2,10000):
            if not folder.exists():
                break
            folder = Path(home)/(root.name+'_SIL_'+str(i))
        dbs = [x.relative_to(root).as_posix() for x in root.rglob('compile_commands.json')
               if x.is_file() and not x.is_symlink() and not scan.IGNORE.intersection(x.relative_to(root).parts)]
        chosen = None
        if len(dbs)>1:
            path = filedialog.askopenfilename(title='选择目标编译数据库，取消则仅扫描',
                                               initialdir=src,filetypes=[('Build','compile_commands.json')])
            if path:
                chosen = Path(path).resolve().relative_to(root).as_posix()
        s,cfg = init(root,folder,database=chosen)
        if s['database'] and messagebox.askyesno('SIM YS · 构建分析',
                '已找到 '+s['database']+'。是否用本机 C 编译器预处理可信源码？只导入支持的选项，不执行工程命令或固件。'):
            try:
                import project_analysis as pa
                import project_report as report
                a = pa.from_database(root,s)
                write_analysis(folder,a,model=cfg['model'])
                from project_intake import emit
                emit(folder,s,cfg,src,'target',analysis=a)
            except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as exc:
                messagebox.showwarning('SIM YS · 已保留基础扫描',str(exc))
        if not webbrowser.open((folder/'intake.html').resolve().as_uri()):
            messagebox.showinfo('SIM YS',str(folder/'intake.html'))
        return 0
    except (ValueError,KeyError,TypeError,OSError) as exc:
        messagebox.showerror('SIM YS',str(exc))
        return 1
    finally:
        window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action',required=True)
    quick = subs.add_parser('quickstart',help='run the repository example and its negative control')
    quick.add_argument('--out',type=Path,required=True)
    subs.add_parser('pick',help='select a firmware directory on a desktop')
    for name in ('init','doctor','test','analyze'):
        sub = subs.add_parser(name)
        sub.add_argument('folder',type=Path)
        sub.add_argument('--out',type=Path,required=True)
        if name=='init':
            sub.add_argument('--model',choices=MODELS)
            sub.add_argument('--profile',type=Path,help='reviewed context and HAL profile')
            sub.add_argument('--cases',type=Path,help='independent expectations for --profile')
            sub.add_argument('--reuse',type=Path,help='reuse bindings and tests from another intake folder')
            sub.add_argument('--database',help='compile_commands.json relative to firmware')
        if name=='analyze':
            sub.add_argument('--database',help='relative compile_commands.json')
        if name!='init':
            sub.add_argument('--baseline',type=Path,help='previous output with analysis.json')
        if name in ('doctor','test'):
            sub.add_argument('--audit',action='store_true',help='analyze the actual GCC build units')
        if name=='test':
            sub.add_argument('--compare',action='store_true')
            sub.add_argument('--observe-start-ns',type=int,
                             help='record every PFC/DAB execution in this bounded pfc_dab window')
            sub.add_argument('--observe-stop-ns',type=int,
                             help='inclusive end of --observe-start-ns, at most 10000000 ns later')
    exp = subs.add_parser('explore',help='explore boundaries, extremes and minimal counterexamples')
    exp.add_argument('folder',type=Path)
    exp.add_argument('--spec',type=Path,required=True)
    exp.add_argument('--out',type=Path,required=True)
    exp.add_argument('--audit',action='store_true')
    exp.add_argument('--no-compare-selected',action='store_true')
    exp.add_argument('--workers',type=int,default=4)
    ho = subs.add_parser('handoff',help='hand off a Tier 1 run window to Tier 2 switching + peripheral SIL')
    ho.add_argument('folder',type=Path,help='Tier 1 output directory containing results.json')
    ho.add_argument('--case',required=True,help='case_id inside results.json')
    ho.add_argument('--out',type=Path,required=True)
    ho.add_argument('--trigger-ns',type=int,default=None)
    ho.add_argument('--pre-ms',type=float,default=0.5)
    ho.add_argument('--post-ms',type=float,default=2.0)
    ho.add_argument('--deadband-ns',type=float,default=200.0)
    ho.add_argument('--cmp-prop-delay-ns',type=float,default=35.0)
    ho.add_argument('--cmp-leb-ns',type=float,default=50.0)
    ho.add_argument('--cmp-threshold-a',type=float,default=80.0)
    ho.add_argument('--isr-exec-delay-ns',type=float,default=5000.0)
    ho.add_argument('--r-line-ohm',type=float,default=0.05)
    a = parser.parse_args()
    if a.action=='quickstart':
        from project_quickstart import run
        return run(a.out.resolve())
    if a.action=='pick':
        return picker()
    if a.action=='init':
        init(a.folder,a.out,a.model,a.database,a.reuse,a.profile,a.cases)
        return 0
    if a.action=='analyze':
        return investigate(a.folder,a.out,a.database,a.baseline)
    if a.action=='explore':
        import explore as exp_mod
        rc, _ = exp_mod.run_explore(
            a.folder, read(a.spec), a.out,
            audit=a.audit, compare_selected=not a.no_compare_selected, workers=a.workers,
        )
        return rc
    if a.action=='handoff':
        import handoff as ho_mod
        rc, _ = ho_mod.run_handoff(
            a.folder, a.case, a.out,
            trigger_ns=a.trigger_ns, pre_ms=a.pre_ms, post_ms=a.post_ms,
            deadband_ns=a.deadband_ns, cmp_prop_delay_ns=a.cmp_prop_delay_ns,
            cmp_leb_ns=a.cmp_leb_ns, cmp_threshold_a=a.cmp_threshold_a,
            isr_exec_delay_ns=a.isr_exec_delay_ns, r_line_ohm=a.r_line_ohm,
        )
        return rc
    observe = None
    if hasattr(a,'observe_start_ns'):
        if (a.observe_start_ns is None)!=(a.observe_stop_ns is None):
            raise ValueError('--observe-start-ns and --observe-stop-ns must be used together')
        if a.observe_start_ns is not None:
            observe = (a.observe_start_ns,a.observe_stop_ns)
    return launch(a.folder.resolve(),a.out.resolve(),a.action=='test',getattr(a,'compare',False),
                  a.audit or bool(a.baseline),a.baseline,observe)


if __name__=='__main__':
    try:
        sys.exit(main())
    except (ValueError,TypeError,KeyError,IndexError,OverflowError,AttributeError,OSError,RuntimeError,subprocess.SubprocessError) as exc:
        print('BLOCKED '+str(exc),file=sys.stderr)
        sys.exit(2)
