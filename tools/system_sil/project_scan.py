"""Offline, read-only C candidate discovery. No project command is executed."""
from pathlib import Path
import json
import re
import shlex
from xml.etree import ElementTree
from collections import Counter

IGNORE={'.git','.svn','.venv','node_modules','__pycache__'}
ID=r'[a-zA-Z_]\w*'
ROLES={
 'init':r'^(?:boot|init|(?:app|fw|system|power|ctrl|systemstats)init)$',
 'supervise':r'(?:state|system|fsm|supervis|sequence|stats)(?:machine)?(?:task|step|run|update|process|main)|task(?:state|system)|mainfsm',
 'control':r'(power|ctrl|control|fast|current|voltage|buck)(loop|isr|task|step|control)|controlisr',
 'trip':r'(fault|protect|trip|ocp|overcurrent|tz)(?:isr|handler|trip|callback|irqhandler)|(?:power|on)trip$',
 'receive':r'(?:uart|frame|can|comm|message)(?:rx|receive|isr|parse|handler)|receiveframe',
 'pfc':r'^(?:pfc)(?:fast|current|ctrl)?(?:loop|isr|step|task|control|func|run)(?:[0-9]+[k]?hz)?$',
 'dab':r'^dab(?:fast|current|ctrl)?(?:loop|isr|step|task|control|func|run)(?:[0-9]+[k]?hz)?$'}
READS={
 'system':['systemstate','mainstate','state','sysstate'],
 'stage':['stagestate','step','powerstate','substate','stage'],
 'fault':['faultstate','faultcode','reason','fault'],
 'feed':['feed','precharge','supply'],
 'permit':['enable','permit','powerenabled'],
 'latched':['latch','lock','faultlatched','latched'],
 'on_ns':['pulse','onns','pulsens'],
 'reference_v':['reference','target','referencev','vref'],
 'pfc_enable':['pfc','pfcenable'],'dab_enable':['dab','dabenable'],
 'pfc_w':['inputw','pfcw'],'shift':['phase','shift']}
PORTS={'buck':(['init','supervise','control','trip'],['system','stage','fault','feed','permit','latched','on_ns','reference_v']),
       'pfc_dab':(['init','supervise','pfc','dab','receive','trip'],['system','stage','fault','feed','pfc_enable','dab_enable','latched','pfc_w','shift','reference_v'])}
SIGNALS={'ns':['ns','timestampns','timens'],'us':['us','timeus','timestampus'],'time_s':['times'],
         'bus_v':['bus','busv','vbus','vdc'],'output_v':['out','vout','outputv','output'],
         'current_a':['il','current','currenta'],'vac_rms':['vac','vacrms'],'pin':['pin','faultpin','trippin'],
         'request':['run','request','enable','cmd'],'reset':['reset','clear'],'reason':['reason','cause']}
TOOLS={'.project':'CCS / Eclipse','.cproject':'CCS / Eclipse','CMakeLists.txt':'CMake','Makefile':'Make',
       'compile_commands.json':'Compilation database','.ewp':'IAR','.uvprojx':'Keil','.uvproj':'Keil','.ccsproject':'CCS','.ioc':'STM32Cube'}
def norm(s):
    return re.sub(r'[^a-z0-9]','',s.lower())


def stripped(text):
    return re.sub(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""",
                  lambda x:' '+'\n'*x[0].count('\n'),text,flags=re.S)


def functions(src,file):
    src=re.sub(r'(?m)^[ \t]*#.*$','',src)
    for m in re.finditer(r'\b('+ID+r')\s*\(([^;{}()]*)\)\s*\{',src):
        name=m[1]
        if name in ('if','while','switch','for','else'): continue
        start=m.start()
        prefix=src[max(src.rfind(ch,0,start) for ch in '{};')+1:start].strip()
        if not prefix or len(prefix)>350 or '=' in prefix: continue
        depth=1
        for end in range(m.end(),len(src)):
            depth+=(src[end]=='{')-(src[end]=='}')
            if not depth:break
        if depth:continue
        body=src[m.end():end]
        args=[] if m[2].strip() in ('','void') else [x.strip() for x in m[2].split(',')]
        calls=[x for x in dict.fromkeys(re.findall(r'\b('+ID+r')\s*\(',body))
               if x not in ('for','if','while','switch','sizeof','return')]
        cases=list(dict.fromkeys(re.findall(r'\bcase\s+(\w+)\s*:',body)))
        roles=[k for k,v in ROLES.items() if re.search(v,norm(name))]
        selectors=re.findall(r'\bswitch\s*\(([^()]{1,80})\)',body)
        state_changes=re.findall(r'\b(\w*(?:state|mode|step)\w*)\s*=\s*(\w+)',body,re.I)
        if len(cases)>=2:
            roles.append('switch')
            if re.search(r'state|step|mode|stats|fsm|precharge|soft_?start',' '.join([name,*selectors,*cases]),re.I):
                roles.append('decision')
        elif len(set(state_changes))>=2 and re.search(r'\bif\s*\(',body):
            roles.append('decision')
        if re.search(r'\b(?:ADC|ADCRESULT|ADC_read|.*_adc_|.*_sample_)[A-Za-z0-9_]*',name,re.I):
            roles.append('sensor')
        if re.search(r'isr|interrupt|irqhandler',prefix+name,re.I):roles.append('isr')
        if re.search('pwm|gate|relay|ost|forceoff',name,re.I):roles.append('actuator')
        if re.search('fault|protect|ocp|ovp|trip',name,re.I):roles.append('protection')
        writes=sorted(set(re.findall(r'\b(\w*(?:state|enable|latch|gate|trip|fault)\w*)\s*=(?!=)',body,re.I)))
        yield dict(name=name,file=file,line=src.count('\n',0,start)+1,args=args,
                   returns=' '.join(prefix.split()),local=bool(re.search(r'\bstatic\b',prefix)),
                   calls=calls,cases=cases,roles=roles,writes=writes,
                   selectors=selectors,state_changes=state_changes)


def metadata(root,path):
    kind=TOOLS.get(path.name,TOOLS.get(path.suffix.lower()))
    if not kind:return None
    target=[]
    if path.suffix.lower() in ('.ewp','.uvprojx','.uvproj') or path.name=='.cproject':
        try:
            text=path.read_text(errors='replace')
            if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():raise ValueError
            tree=ElementTree.fromstring(text)
            for e in tree.iter():
                if e.tag=='configuration':
                    target.append(e.get('name') or e.findtext('name'))
                if e.tag=='TargetName':target.append(e.text)
        except (ElementTree.ParseError,ValueError):pass
    return dict(tool=kind,path=path.relative_to(root).as_posix(),targets=sorted(set(filter(None,target))))


def database(root,path):
    # Import data only. Never replay shell commands, response files or plugin flags.
    entries=json.loads(path.read_text(encoding='utf-8-sig'))
    units=[]
    for e in entries:
        folder=Path(e.get('directory',root))
        if not folder.is_absolute():folder=root/folder
        src=(folder/e['file']).resolve()
        if not src.is_relative_to(root) or not src.is_file() or src.suffix.lower()!='.c':continue
        args=e.get('arguments')
        if not args:
            raw=e.get('command','')
            args=shlex.split(raw) if '\\' not in raw else [
                x.strip('"') for x in re.findall(r'(?:[^\s"]|"[^"]*")+',raw)]
        flags={'include_dirs':[],'defines':[]}
        ignored=[]
        it=iter(args[1:])
        for arg in it:
            if arg in ('-I','-D'):arg+=next(it,'')
            if arg.startswith(('-I"','-D"')) and arg.endswith('"'):
                arg=arg[:2]+arg[3:-1]
            if arg.startswith('-I'):
                inc=(folder/arg[2:]).resolve()
                if inc.is_relative_to(root) and inc.is_dir():
                    flags['include_dirs'].append(inc.relative_to(root).as_posix())
                else:ignored.append('external include')
            elif arg.startswith('-D') and re.fullmatch(r'[A-Za-z_]\w*(?:=[\w.+-]+)?',arg[2:]):
                flags['defines'].append(arg[2:])
            elif arg.startswith(('-D','-U','-include','-isystem','@','-imacros','-iquote','--define',
                                 '--include_path','--preinclude','/D','/I','-fplugin','-Xclang','--sysroot')):
                ignored.append(arg.split('=')[0])
        units.append(dict(file=src.relative_to(root).as_posix(),ignored=ignored,**flags))
    return units


def inspect(root,target=None):
    root=Path(root).resolve()
    if not root.is_dir():raise ValueError('firmware folder missing')
    paths=[p for p in sorted(root.rglob('*')) if not IGNORE.intersection(p.relative_to(root).parts)
           and not p.is_symlink() and p.is_file()]
    builds=[m for p in paths if (m:=metadata(root,p))]
    databases=[m['path'] for m in builds if m['tool']=='Compilation database']
    if target and target not in databases:raise ValueError('unknown --database, choose '+str(databases))
    selected=target or (databases[0] if len(databases)==1 else None)
    units=database(root,root/selected) if selected else []
    active={u['file'] for u in units}
    funcs=[]; clocks=[]; headers={}; sources=[]; enums=[]; variables=[]; topology=Counter()
    for p in paths:
        ext=p.suffix.lower()
        if ext not in ('.h','.c','.cpp','.hpp','.cc'):continue
        file=p.relative_to(root).as_posix()
        if ext in ('.c','.cc','.cpp'):
            if selected and file not in active:continue
            sources.append(file)
        src=stripped(p.read_text(errors='replace'))
        if ext in ('.h','.hpp'):
            headers[file]=src
            for typ,var in re.findall(r'\bextern\s+(?:volatile\s+)?(\w+)\s+(\w+)\s*;',src):
                variables.append((typ,var,file))
        for m in re.finditer(r'(?m)^\s*#\s*define\s+(\w+)\s+([^\n]{1,120})',src):
            if re.search(r'_HZ$|_PERIOD_S$|_FREQ$|_US$|_MS$|_RATE$|_FS$',m[1],re.I):
                clocks.append(dict(file=file,line=src.count('\n',0,m.start(1))+1,key=m[1],value=m[2].strip()))
        for m in re.finditer(r'\benum\s*\w*\s*\{([^{}]+)\}',src):
            members=[x.strip() for x in m[1].split(',') if x.strip()]
            if re.search('state|precharge|soft_start|fault|run|ready',' '.join(members),re.I):
                enums.append(dict(file=file,line=src.count('\n',0,m.start())+1,members=members))
        for f in functions(src,file):
            funcs.append(f)
            for part in ('pfc','dab','llc','buck'):
                if part in norm(f['name']):topology[part]+=1
    names={f['name'] for f in funcs}
    callers={k:[] for k in names}
    for f in funcs:
        for name in set(f['calls']) & names:callers[name].append(f['name'])
    choices={k:[] for k in (*ROLES,*READS)}
    decls={}
    for f in funcs:
        f['callers']=sorted(set(callers[f['name']]))
        if f['local'] or not f['file'].endswith('.c'):continue
        nm=f['name']
        for role in f['roles']:
            if role in ROLES:choices[role].append(nm)
        if not f['args'] and 'void' not in f['returns']:
            for k,aliases in READS.items():
                if re.sub(r'^get','',norm(nm)) in aliases:choices[k].append(nm+'()')
    for typ,var,h in variables:
        m=re.search(r'typedef\s+struct\s*\w*\s*\{([^{}]*)\}\s*'+re.escape(typ)+r'\s*;',headers[h])
        if not m:continue
        for group in m[1].split(';'):
            for field in group.split(','):
                tokens=re.findall(ID,field)
                if tokens:
                    for k,aliases in READS.items():
                        if norm(tokens[-1]) in aliases:
                            expr=var+'.'+tokens[-1];choices[k].append(expr);decls[expr]=h
    for f in funcs:
        n=f['name']
        if any(n in opts or n+'()' in opts for opts in choices.values()):
            for h,body in headers.items():
                if re.search(r'\b'+re.escape(n)+r'\s*\(',body):
                    decls[n]=decls[n+'()']=h
                    break
    guess='pfc_dab' if topology['pfc'] and topology['dab'] else (
        'buck' if topology['buck'] or (choices['on_ns'] and choices['control']) else None)
    if ({'state_task_200hz','System_Stats_Step','pfc_ctrl_func','system_stats_decide_next'}<=names
        and {'app/src/system_stats.c','app/src/pwr_ctrl.c','app/src/pfc_state_adapter.c','bsp/src/adc_config.c'}<=set(sources)):
        guess='li_tppfc'
    if guess=='pfc_dab' and topology['llc']:
        guess=None
    issues=[]
    if not sources:issues.append('未找到匹配的编译单元，请核对编译数据库路径。')
    if len(databases)>1 and not selected:issues.append('存在多个编译数据库，须选择一个构建目标。')
    if selected and any(u['ignored'] for u in units):
        issues.append('编译单元存在无法复现的目标选项或外部依赖，见 units.ignored。')
    if len(active)!=len(units):issues.append('同一源文件出现多个构建条目，请核对目标与宏。')
    if selected and len(units)!=len(json.loads((root/selected).read_text(encoding='utf-8-sig'))):
        issues.append('部分编译单元位于工程外、不存在或非 C 文件，请核对。')
    if not selected:issues.append('未选定编译数据库，函数均为源码候选。')
    contexts = [dict(type=t,object=v,header=h) for t,v,h in variables
                if re.search(r'typedef\s+struct\b[^;{]*\{[^{}]*\}\s*'+re.escape(t)+r'\s*;',headers[h])]
    return dict(contexts=contexts,builds=builds,database=selected,units=units,sources=sources,headers=list(headers),
        functions=funcs,cycles=clocks,enums=enums,topology=dict(topology),guess=guess,
        choices=choices,declarations=decls,issues=issues)


def context_for(scan,arg):
    match = re.fullmatch(r'('+ID+r')\s*\*\s*'+ID,arg)
    if match:
        choices = [c for c in scan.get('contexts',[]) if c['type']==match[1]]
        if len(choices)==1:
            return choices[0]


def binding_gaps(cfg):
    """Check the selected port, which may override the scanner's candidates."""
    if cfg.get('model') not in PORTS or 'bindings' not in cfg:
        return []
    entries, outputs = PORTS[cfg['model']]
    values = cfg['bindings']
    gaps = []
    for name in entries:
        item = values.get(name)
        if (not isinstance(item, list) or len(item) != 2 or not item[0]
                or not isinstance(item[1], list) or not all(item[1])):
            gaps.append(name)
    return gaps + [name for name in outputs if not values.get(name)]


def mapping(scan,plant):
    entries,outputs=PORTS[plant]
    result={};missing=[];headers=set()
    for key in entries+outputs:
        opts=scan['choices'][key]
        name=opts[0] if len(opts)==1 else ''
        if not name:missing.append(key)
        if name and name not in scan['declarations']:missing.append(key+' header')
        if name in scan['declarations']:headers.add(scan['declarations'][name])
        if key in outputs:
            result[key]=name
            continue
        info=next((f for f in scan['functions'] if f['name']==name and not f['local']),None)
        args=[]
        if info:
            for arg in info['args']:
                words=re.findall(ID,arg)
                token=norm(words[-1]) if words else ''
                signal=next((s for s,aliases in SIGNALS.items() if token in aliases),'')
                context = context_for(scan,arg)
                if context:
                    signal='context'
                    headers.add(context['header'])
                elif '*' in arg or not signal:
                    missing.append(key+'.'+arg)
                    signal=''
                args.append(signal)
        result[key]=[name,args]
    return result,sorted(headers),missing
