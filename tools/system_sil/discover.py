"""Read-only C source discovery. Candidates are never execution evidence."""
from pathlib import Path
import re, json, argparse

GROUPS = {
    'state': r'state|stats_step|fsm|sequence',
    'schedule': r'isr|interrupt|task|periodic|scheduler|timer|main$',
    'control': r'ctrl|control|loop|regulat|soft_start',
    'actuation': r'pwm|relay|gate|driver|precharge',
    'protection': r'fault|protect|trip|ocp|ovp|reset|latch',
    'command': r'cmd|command|permission|request|start|stop'
}
QUESTIONS = {
 'state':'哪个状态机拥有最终开机权？还有哪些并行或从属状态机？',
 'schedule':'请确认生效的构建目标、任务周期、相位、抢占和 PWM 装载点。',
 'control':'电压就绪如何判定？软启动斜坡、限流、完成和超时由谁处理？',
 'actuation':'继电器变量是命令还是实测反馈？PWM 禁止后哪一路硬件仍可独立关断？',
 'protection':'哪些故障自动恢复、哪些锁存？允许重试几次，延时多久，何时禁止重启？',
 'command':'上电、停机和复归分别来自哪个接口？复归后需要新命令还是自动开机？'
}
def scan(root):
    output = {k:[] for k in GROUPS}
    for p in sorted(root.rglob('*')):
        if p.suffix.lower() not in ('.c','.h','.cpp') or p.is_symlink() or not p.is_file():
            continue
        src=p.read_text(errors='replace')
        src=re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"',lambda m:'\n'*m[0].count('\n')+' ',src,flags=re.S)
        for match in re.finditer(r'\b([a-zA-Z_]\w*)\s*\([^{};]*?\)\s*\{',src):
            name=match[1]
            if name in ('if','switch','for','while','else'): continue
            start=match.end()
            depth=1
            end=start
            while end<len(src) and depth:
                depth+=(src[end]=='{')-(src[end]=='}')
                end+=1
            body=src[start:end]
            states=re.findall(r'\bcase\s+(\w+)\s*:',body)
            calls=sorted(set(re.findall(r'\b(\w+)\s*\(',body))-{'if','for','while','switch','return','sizeof'})
            for group,pattern in GROUPS.items():
                if re.search(pattern,name,re.I) or (group=='state' and len(states)>1):
                    output[group].append(dict(file=p.relative_to(root).as_posix(),line=src.count('\n',0,match.start())+1,
                                              name=name,cases=states,calls=calls))
    return dict(evidence='source candidates only',groups=output,
                interview=[dict(group=k,question=q,answer=None,source=None) for k,q in QUESTIONS.items()])
if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    args=parser.parse_args()
    if not args.root.is_dir(): parser.error('firmware root missing')
    print(json.dumps(scan(args.root),ensure_ascii=False,indent=2))
