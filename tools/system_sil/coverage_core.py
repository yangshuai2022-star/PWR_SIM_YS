"""Common GCC 14+ host build inspection, profile-driven SIL scenario expansion."""
import gzip
import json
import os
import re
import shutil
import subprocess
from functools import cache
from pathlib import Path


@cache
def coverage_tools():
    """Find matching GNU tools, including versioned Homebrew executables."""
    versions = set()
    for directory in os.get_exec_path():
        for path in Path(directory).glob('gcc-[0-9]*'):
            if path.name[4:].isdigit():
                versions.add(int(path.name[4:]))
    suffixes = [''] + [f'-{v}' for v in sorted(versions, reverse=True) if v >= 14]
    for suffix in suffixes:
        compiler = shutil.which('gcc' + suffix)
        reader = shutil.which('gcov' + suffix)
        if not compiler or not reader:
            continue
        banner = subprocess.check_output([compiler, '--version'], text=True)
        if 'clang' in banner.lower():
            continue
        version = subprocess.check_output([compiler, '-dumpversion'], text=True).strip()
        major = version.split('.')[0]
        if not major.isdigit() or int(major) < 14:
            continue
        gcov = subprocess.check_output([reader, '--version'], text=True)
        if re.match(rf'^gcov .* {major}\.', gcov):
            return compiler, reader
    raise RuntimeError('System SIL requires GNU GCC 14+ and matching gcov on PATH')


def graph(build):
    calls={}
    for path in sorted(build.glob('*.cgraph')):
        # First symbol table only. Never infer that a call executed.
        source=path.read_text(errors='replace').split('Initial Symbol table:',1)[1]
        for record in re.split(r'(?m)(?=^\w+/\d+ \()',source.split('\n\nRemoving',1)[0]):
            m=re.match(r'\s*(\w+)/\d+ \(',record)
            if not m or 'Type: function' not in record: continue
            links=re.search(r'^  Calls: (.*)$',record,re.M)
            if links:
                calls.setdefault(m[1],set()).update(re.findall(r'(\w+)/\d+',links[1]))
    return {k:sorted(v) for k,v in sorted(calls.items())}


def transitions(build, profile):
    text=(build/('sim-'+profile['unit']+'.i')).read_text()
    text=re.sub(r'^#.*','',text,flags=re.M)
    name=re.escape(profile['machine'])
    match=re.search(r'\b'+name+r'\s*\([^;{}]*\)\s*\{',text)
    if not match: raise ValueError('state dispatcher not found')
    body=text[match.end():].split('\n}',1)[0]
    prefix=re.escape(profile['prefix'])
    states=profile['states']
    pieces=re.split(r'\bcase\s+'+prefix+r'(\w+)\s*:',body.split('default:',1)[0])
    if sorted(pieces[1::2])!=sorted(states): raise ValueError('profile differs from compiled switch')
    edges={}
    for origin,code in zip(pieces[1::2],pieces[2::2]):
        for ret in re.findall(r'\breturn\s+([^;]+);',code):
            for dest in re.findall(prefix+r'(\w+)',ret):
                if origin!=dest: edges.setdefault((states.index(origin),states.index(dest)),[]).append(profile['machine'])
    for rule in profile['priority']:
        for src in rule['from']:
            edges.setdefault((src,rule['to']),[]).append(rule['source'])
    return edges


def expand(profile, base, trace, hz):
    """Observe injection windows only. Test oracles come from the profile."""
    import itertools
    if hz%1000: raise ValueError('integer ticks per ms required')
    scale=hz//1000
    path=base['path']
    visits=[(int(s),int(next(g)['tick'])) for s,g in itertools.groupby(trace,key=lambda r:r['state'])]
    if [s for s,t in visits]!=path: raise ValueError('baseline path changed')
    result={}
    for idx,((s,t),(n,u)) in enumerate(zip(visits,visits[1:])):
        if s in path[:idx] or not 0<s<len(profile['states'])-1: continue
        at=int((t+u)//2)
        ms,off=divmod(at,scale)
        for rule in profile['injections']:
            sense=ms+rule['after_ms']
            events=[e for e in base['events'] if e['ms']*scale+e.get('offset_ticks',0)<at]
            events.append(dict(ms=ms,offset_ticks=off,**rule['inputs']))
            target=rule['target']
            result[rule['label']+'_'+profile['states'][s]]=dict(
                duration_ms=sense+30,events=events,audit_stop=True,path=path[:idx+1]+([target] if target!=s else []),
                checks=[[ms-1,dict(state=s)],[sense,dict(state=target,**rule['require'])]])
    return result


def coverage(build, profile):
    out={}
    for fn in profile['source_files']:
        unit='sim-'+Path(fn).stem
        subprocess.run([coverage_tools()[1],'-b','-g','-j',unit+'.gcno'],cwd=build,check=True,stdout=subprocess.DEVNULL)
        with gzip.open(build/(unit+'.gcov.json.gz')) as f: obj=json.load(f)
        file,=[x for x in obj['files'] if Path(x['file']).name==fn]
        lines=file['lines']
        branches=[b for l in lines for b in l['branches']]
        terms=[c for l in lines for c in l.get('conditions',[])]
        if not terms: raise ValueError('condition instrumentation missing for '+fn)
        out[fn]=dict(lines=[sum(l['count']>0 for l in lines),len(lines)],
                     branches=[sum(b['count']>0 for b in branches),len(branches)],
                     conditions=[sum(c['covered'] for c in terms),sum(c['count'] for c in terms)],
                     functions={x['name']:[x['start_line'],x['end_line'],x['execution_count']] for x in file['functions']},
                     gaps=[dict(line=l['line_number'],**c) for l in lines for c in l.get('conditions',[]) if c['covered']<c['count']])
    return out


def review_intake(data, cov, graph):
    if data.get('schema')!='sim_ys.system_intake.v1':
        raise ValueError('expected system_intake.json from R6 intake')
    evidence=[]
    for role in data['roles']:
        for item in role.get('selected',[]):
            file=Path(item['path'].replace(chr(92),'/')).name
            name=item['name']
            match=cov.get(file,{}).get('functions',{}).get(name)
            evidence.append(dict(role=role['role'],name=name,file=file,
                location=item['line'],host_location=match[0] if match else None,
                executions=match[2] if match else None,
                callers=sorted(k for k,v in graph.items() if name in v)))
    return dict(project=data['project'],build=data['build'],selected=evidence,
                pending=[r['question'] for r in data['roles'] if not r.get('answer')],
                requirements=data['cases'])
