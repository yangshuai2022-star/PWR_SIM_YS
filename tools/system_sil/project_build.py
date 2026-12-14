"""Host build inputs. Only use parsed data, never execute database commands."""
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def contract(cfg):
    return {k:fingerprint(cfg[k]) for k in ('target_database','context_adapter','defines','headers','include_dirs',
            'sources','periods_ns','model') if k in cfg}


def common(units, key):
    if not units:
        return []
    return [x for x in units[0][key] if all(x in u[key] for u in units)]


def profiles(cfg, current, prior):
    """Reject unrepresentable targets even if a user cleared review by hand."""
    units = current['units']
    if 'context_adapter' in cfg and cfg.get('target_database')!=current['database']:
        raise ValueError('target_database 与实际目标不一致')
    if prior and (prior['units']!=units or prior['database']!=current['database']):
        raise ValueError('编译数据库变化，重新 init 并核对目标、宏和包含路径')
    if not current['database'] and any('多个编译数据库' in x for x in current['issues']):
        raise ValueError('编译数据库不唯一，请用 --database 选择目标')
    if current['database'] and (not units or any('部分编译单元' in x for x in current['issues'])):
        raise ValueError('编译数据库不完整，请检查缺失或工程外的编译单元')
    by_file = {}
    for unit in units:
        name = unit['file']
        if name in by_file or unit['ignored']:
            raise ValueError(f"编译数据库 {name} 重复或存在不支持的参数 {unit['ignored']}")
        by_file[name] = unit
    if len(set(cfg['sources']))!=len(cfg['sources']):
        raise ValueError('sources 存在重复编译单元')
    result = []
    for name in cfg['sources']:
        if units and name not in by_file:
            raise ValueError('源文件不属于所选编译数据库 '+name)
        unit = by_file.get(name,{})
        row = dict(file=name, differences={})
        for key in ('defines','include_dirs'):
            target = unit.get(key,[])
            extra = [v for v in cfg[key] if v not in common(units,key)]
            if units and any(v not in cfg[key] for v in common(units,key)):
                raise ValueError(f'{name} 缺少目标 {key}，请重新核对编译数据库')
            if units and any(v in u[key] for u in units for v in extra):
                raise ValueError(f'{name} 单元专用 {key} 不能作为公共参数，请重新 init')
            effective = list(target) + [v for v in extra if v not in target]
            if key=='defines':
                names = [x.partition('=')[0] for x in effective]
                if len(set(names))!=len(names):
                    raise ValueError('宏定义冲突 '+name+' '+str(effective))
            row[key] = effective
            if effective!=target:
                row['differences'][key] = dict(target=target,host=effective)
        result.append(row)
    return result


def check_schedule(cfg, current, analysis=None, *, audit_pending=False):
    periods = cfg['periods_ns']
    expected = {'system','control'} if cfg['model']=='buck' else {'frame','system','pfc','dab'}
    if set(periods)!=expected or any(type(x)!=int or not 0<x<=60000000000 or
            (cfg['model']=='buck' and x%20000) for x in periods.values()):
        raise ValueError('periods_ns 必须匹配模型和任务时基')
    phase = cfg.get('phase_ns',{})
    if not isinstance(phase,dict) or set(phase)-expected or any(type(v)!=int or v for v in phase.values()):
        raise ValueError('phase_ns 当前 Host 仅支持周期任务从 0 ns 开始，请适配调度器')
    if 'bindings' not in cfg:
        return
    entries = {role:v[0] for role,v in cfg['bindings'].items() if isinstance(v,list) and v and v[0]}
    if len(set(entries.values()))!=len(entries):
        raise ValueError('重复调度 '+str(entries))
    if audit_pending:
        return
    if analysis is not None:
        for task in analysis['tasks']:
            role = task.get('role')
            if role not in entries:
                continue
            names = {x.split('::')[-1] for x in task['reachable']}
            nested = (names & set(entries.values())) - {entries[role]}
            if nested:
                raise ValueError(f'重复调度 {role} 间接调用独立入口 {sorted(nested)}')
        return
    # In non-audited builds, a candidate nested call requires effective-path review.
    functions = {f['name']:f['calls'] for f in current['functions']}
    for role,entry in entries.items():
        todo,seen = [entry],set()
        while todo:
            fn = todo.pop()
            if fn in seen:
                continue
            seen.add(fn)
            if fn!=entry and fn in entries.values():
                raise ValueError(f'疑似重复调度 {entry} → {fn}，请用 --audit 核对有效路径')
            todo.extend(functions.get(fn,[]))


def compile_host(cc, cfg, root, exe, runner, adapter, units, extra, core, audit, checked):
    flags = ['-std=c99','-O2','-Wall','-Wextra','-Werror=implicit-function-declaration',
             '-Werror=incompatible-pointer-types','-Wno-unused-parameter']
    libs = []
    if cfg['model']=='buck':
        lib = Path(os.environ.get('SIM_LIB_DIR',core/'lib')).resolve()
        flags += ['-I',core/'include']
        libs = ['-L',lib,'-lsim_ys_core']
        if os.name!='nt':
            libs += ['-Wl,-rpath,'+str(lib)]
    if audit:
        flags.append('-save-temps=obj')
    jobs = [(runner,dict(include_dirs=[],defines=[])), (adapter,cfg)]
    jobs += [(x,cfg) for x in extra]
    jobs += [(checked(root,u['file']),u) for u in units]
    objects = []
    commands = []
    for index,(source,profile) in enumerate(jobs):
        opts = []
        for directory in profile['include_dirs']:
            opts.extend(['-I',checked(root,directory,True)])
        opts.extend(['-I',root,'-I',runner.parent])
        for macro in profile['defines']:
            if not re.fullmatch(r'[a-zA-Z_]\w*(?:=[\w.+-]+)?',macro):
                raise ValueError('不支持的宏 '+macro)
            opts.append('-D'+macro)
        obj = exe.parent/f'unit{index}.o'
        subprocess.run([cc,*flags,*opts,'-c',source,'-o',obj],check=True,timeout=90)
        objects.append(obj)
        commands.append(dict(source=str(source),flags=list(map(str,[*flags,*opts]))))
    subprocess.run([cc,*objects,*libs,'-lm','-o',exe],check=True,timeout=90)
    return commands


def check_context(cfg, current, root):
    import project_scan as scan
    ctx = cfg['context']
    if ctx not in current['contexts']:
        raise ValueError('context 对象或声明变化，需重新确认')
    typ, obj = ctx['type'], ctx['object']
    if not re.fullmatch(scan.ID,typ) or not re.fullmatch(scan.ID,obj):
        raise ValueError('context 需要可见类型和对象')
    definitions = []
    for name in cfg['sources']:
        path = (root/name).resolve()
        if not path.is_relative_to(root):
            raise ValueError('sources 路径越界')
        text = scan.stripped(path.read_text(errors='replace'))
        definitions.extend(re.findall(r'(?m)^\s*'+typ+r'\s+'+obj+r'\s*(?:=[^;]*)?;',text))
    if len(definitions)!=1:
        raise ValueError('context 对象定义不唯一或不可见 '+obj)
    for role in scan.PORTS[cfg['model']][0]:
        name,args = cfg['bindings'][role]
        if 'context' not in args:
            continue
        candidates = [f for f in current['functions'] if f['name']==name and not f['local']]
        pos = args.index('context')
        if (len(candidates)!=1 or pos>=len(candidates[0]['args']) or
                scan.context_for(current,candidates[0]['args'][pos])!=ctx):
            raise ValueError('context 原型不匹配 '+name)
