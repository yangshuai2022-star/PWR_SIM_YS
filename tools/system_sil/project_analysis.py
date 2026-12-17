"""Read GCC preprocessed units without executing project build commands."""
from collections import defaultdict, deque
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

try:
    from pycparser import c_ast as A, c_generator, c_parser
except ImportError as exc:
    raise RuntimeError('深度分析需要 pycparser，基础扫描仍可用') from exc

GEN = c_generator.CGenerator()
MARK = re.compile(r'^# (\d+) "([^"]+)"(.*)')
STATE = re.compile(r'(?:^|[.>])(sys|state|mode|step|mainstate|main_state|sys_state|system_state|next|next_state|fsm)$',re.I)
SIGNAL = re.compile(r'adc|pwm|gate|trip|latch|lock|permit|fault|protect|enable|ovp|cmp(ss)?|current|voltage|vbus|bus_v|output_v|relay|precharge|duty|shift|phase|on_ns|pulse|power\.(pfc|dab)|vref|i_ref',re.I)
TRANSITION = re.compile(r'(?:^|_)(?:change|transition|set_?state|goto_?state|switch_?state|enter_?state)$',re.I)
STUBS = """typedef int int8_t,int16_t,int32_t,int64_t,uint8_t,uint16_t,uint32_t,uint64_t,
uintptr_t,intptr_t,size_t,ptrdiff_t,FILE,__clock_t,clock_t,time_t,va_list,intmax_t,uintmax_t;"""


def _collapse_builtin_call(text, name, replacement):
    """Replace balanced ``name(...)`` GCC extensions that pycparser cannot parse."""
    needle = name + '('
    out = []
    i = 0
    n = len(text)
    while i < n:
        pos = text.find(needle, i)
        if pos < 0:
            out.append(text[i:])
            break
        if pos > 0 and (text[pos - 1].isalnum() or text[pos - 1] == '_'):
            out.append(text[i:pos + len(needle)])
            i = pos + len(needle)
            continue
        out.append(text[i:pos])
        j = pos + len(needle)
        depth = 1
        while j < n and depth > 0:
            ch = text[j]
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
            j += 1
        out.append(replacement)
        i = j
    return ''.join(out)


def _sanitize_gcc_extensions(line):
    if '__builtin_choose_expr' in line:
        line = _collapse_builtin_call(line, '__builtin_choose_expr', '1')
    if '__builtin_types_compatible_p' in line:
        line = _collapse_builtin_call(line, '__builtin_types_compatible_p', '1')
    return line


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def prepare(text, root, cwd):
    # Keep expansions at user coordinates, even when a system macro supplies the token.
    root = root.resolve()
    system = set()
    lines = [STUBS]
    source = None
    skip = False
    for line in text.splitlines():
        m = MARK.match(line)
        if m:
            n, raw, flags = m.groups()
            if raw.startswith('<'):
                skip = True
                continue
            if '1' in flags.split() and '3' in flags.split():
                system.add(raw)
            skip = raw in system
            if not skip:
                path = (cwd/raw).resolve()
                label = path.relative_to(root).as_posix() if path.is_relative_to(root) else '@host/'+path.name
                if source is None:
                    source = label
                lines.append('#line '+n+' "'+label+'"')
        elif not skip:
            lines.append(_sanitize_gcc_extensions(line))
    return source,'\n'.join(lines)


def walk(node):
    if node is not None:
        yield node
        for _, child in node.children():
            yield from walk(child)


def show(node):
    return GEN.visit(node) if node is not None else ''


def place(node):
    return f'{node.coord.file}:{node.coord.line}' if node.coord else '?'


def number(node, values):
    if isinstance(node,A.Constant) and re.fullmatch(r'(?:0[xX][0-9a-fA-F]+|\d+)[uUlL]*',node.value):
        literal = node.value.rstrip('uUlL')
        return int(literal,8 if re.fullmatch(r'0[0-7]+',literal) else 0)
    if isinstance(node,A.ID):
        return values.get(node.name)
    if isinstance(node,A.BinaryOp):
        x,y = number(node.left,values),number(node.right,values)
        if None not in (x,y):
            if node.op=='*':
                return x*y
            if node.op=='+':
                return x+y
            if node.op=='-':
                return x-y
            if node.op=='/' and y:
                return x//y
    return None


def enum_values(tree):
    values = {}
    for enum in walk(tree):
        if not isinstance(enum,A.EnumeratorList):
            continue
        i = -1
        for member in enum.enumerators:
            if member.value is not None:
                i = number(member.value,values)
            elif i is not None:
                i += 1
            if i is not None:
                values[member.name] = i
    return values


def stops(node):
    if isinstance(node,A.Compound):
        return bool(node.block_items) and stops(node.block_items[-1])
    return isinstance(node,(A.Return,A.Break,A.Continue))


def references(n):
    if isinstance(n,(A.StructRef,A.ArrayRef,A.ID)):
        yield show(n)
    elif isinstance(n,A.FuncCall):
        yield show(n.name)
        yield from references(n.args)
    elif n is not None:
        for _,child in n.children():
            yield from references(child)


def signal_links(definition):
    # Symbolic links only. Ordering, aliases and feasible paths need runtime checks.
    links = []
    def edge(expr,dest,op,node):
        for source in dict.fromkeys(references(expr)):
            if source!=dest and dest:
                links.append(dict(source=source,target=dest,op=op,at=place(node)))
    for n in walk(definition.body):
        if isinstance(n,A.Decl) and n.init:
            edge(n.init,n.name,'init',n)
        if isinstance(n,A.Assignment):
            edge(n.rvalue,show(n.lvalue),n.op,n)
        if isinstance(n,A.FuncCall) and n.args:
            for i,arg in enumerate(n.args.exprs):
                edge(arg,show(n.name)+'['+str(i)+']','call',n)
        if isinstance(n,A.If):
            for side in (n.iftrue,n.iffalse):
                for sub in walk(side):
                    if isinstance(sub,(A.FuncCall,A.Assignment)):
                        dest = show(sub.name) if isinstance(sub,A.FuncCall) else show(sub.lvalue)
                        if SIGNAL.search(dest) or STATE.search(dest):
                            edge(n.cond,dest,'guard',n)
    keys = {end for e in links for end in (e['source'],e['target']) if SIGNAL.search(end)}
    for _ in range(3):
        keys.update({e['target'] for e in links if e['source'] in keys})
    return [e for e in links if e['source'] in keys or SIGNAL.search(e['target'])]


class Extract:
    def __init__(self, definition, unit, enums, callbacks=None):
        self.callbacks = callbacks or {}
        self.fn = definition.decl.name
        self.enums = enums
        self.values = {}
        body = definition.body
        self.out = dict(unit=unit, name=self.fn, at=place(definition.decl),
                        local='static' in definition.decl.storage,
                        fingerprint=digest(show(definition)), calls=[], indirect=[], registrations=[],
                        transitions=[], effects=[], links=signal_links(definition), empty=not body.block_items)
        self.pointers = {d.name for d in walk(definition) if isinstance(d,A.Decl)
                         and isinstance(d.type,A.PtrDecl) and isinstance(d.type.type,A.FuncDecl)}
        self.visit(body)

    def transition(self,node,src,target,guards,kind):
        if isinstance(target,A.TernaryOp):
            cond = show(target.cond)
            self.transition(node,src,target.iftrue,guards+[cond],kind)
            self.transition(node,src,target.iffalse,guards+['!('+cond+')'],kind)
            return
        if not isinstance(target,(A.ID,A.Constant)):
            return
        label = show(target)
        if isinstance(target,A.ID) and label not in self.enums and not label.isupper():
            return
        if src==label:
            return
        self.out['transitions'].append(dict(at=place(node),source=src,target=label,
                source_id=self.enums.get(src,int(src) if src.isdigit() else None),
                target_id=number(target,self.enums),condition=' && '.join('('+x+')' for x in guards),
                kind=kind))

    def register(self,node):
        fn = show(node.name)
        args = node.args.exprs if node.args else []
        record = dict(at=place(node),api=fn,unit=self.out['unit'])
        if fn==self.callbacks.get('register') and len(args)==2:
            channel = number(args[0],self.values)
            role = next((r for r,k in self.callbacks['channels'].items() if k==channel),None)
            if not role or not isinstance(args[1],A.ID):
                raise ValueError('未映射的回调注册 '+show(node))
            record.update(entry=args[1].name,hz=None,channel=channel,callback_role=role)
        elif fn=='sil_task' and len(args)==7:
            tick,hz,phase,priority = [number(a,self.values) for a in args[1:5]]
            record.update(entry=show(args[5]),hz=hz,tick_hz=tick,phase=phase,priority=priority)
        elif fn in ('Interrupt_register','HAL_RegisterCallback','xTaskCreate','xTaskCreateStatic','osThreadNew') and args:
            is_irq = 'register' in fn.lower()
            record.update(entry=show(args[-1] if is_irq else args[0]).lstrip('&'),hz=None,
                          channel=show(args[0]) if is_irq else None)
        else:
            return
        self.out['registrations'].append(record)

    def sequence(self,items,guards,src):
        for stmt in items or []:
            self.visit(stmt,guards,src)
            if stops(stmt):
                break
            if isinstance(stmt,A.If) and stops(stmt.iftrue) and not stmt.iffalse:
                guards = guards+['!('+show(stmt.cond)+')']

    def visit(self,n,guards=None,src='*'):
        if n is None:
            return
        guards = guards or []
        if isinstance(n,A.Compound):
            self.sequence(n.block_items,guards,src)
            return
        if isinstance(n,A.If):
            self.visit(n.cond,guards,src)
            cond = show(n.cond)
            self.visit(n.iftrue,guards+[cond],src)
            self.visit(n.iffalse,guards+['!('+cond+')'],src)
            return
        if isinstance(n,(A.Case,A.Default)):
            self.sequence(n.stmts,guards,show(n.expr) if isinstance(n,A.Case) else 'default')
            return
        if isinstance(n,A.Switch):
            self.visit(n.cond,guards,src)
            for item in getattr(n.stmt,'block_items',None) or []:
                self.visit(item,guards,src)
            return
        if isinstance(n,A.Return) and src!='*' and (src in self.enums or src.isupper() or src.isdigit()):
            self.transition(n,src,n.expr,guards,'return')
        if isinstance(n,A.Decl) and n.init is not None:
            if 'const' in n.quals:
                self.values[n.name] = number(n.init,self.values)
            if SIGNAL.search(show(n.init)) or SIGNAL.search(n.name or ''):
                self.effect(n,n.name,show(n.init),guards)
        if isinstance(n,A.Assignment):
            lhs,rhs = show(n.lvalue),show(n.rvalue)
            if STATE.search(lhs) and n.op=='=':
                self.transition(n,src,n.rvalue,guards,lhs)
            if SIGNAL.search(lhs+' '+rhs):
                self.effect(n,lhs,n.op+' '+rhs,guards)
        if isinstance(n,A.FuncCall):
            name = show(n.name)
            if isinstance(n.name,A.ID) and name not in self.pointers:
                self.out['calls'].append(dict(name=name,at=place(n)))
            else:
                self.out['indirect'].append(dict(name=name,at=place(n)))
            self.register(n)
            if TRANSITION.search(name) and n.args:
                for arg in n.args.exprs:
                    if isinstance(arg,A.ID) and arg.name in self.enums:
                        self.transition(n,src,arg,guards,name)
                        break
            if SIGNAL.search(name):
                self.effect(n,name,show(n.args),guards)
        for _,child in n.children():
            self.visit(child,guards,src)

    def effect(self,n,left,right,guards):
        self.out['effects'].append(dict(at=place(n),left=left,right=right[:240],guard=' && '.join(guards)[-250:]))


def index_functions(functions):
    local,external = defaultdict(list),defaultdict(list)
    for f in functions:
        key = f['unit']+'::'+f['name']
        f['id'] = key
        if f['local']:
            local[key].append(key)
        else:
            external[f['name']].append(key)
    for f in functions:
        for c in f['calls']:
            keys = local.get(f['unit']+'::'+c['name']) or external.get(c['name'],[])
            c['target'] = keys[0] if len(keys)==1 else None


def _direct_calls(node):
    calls = []
    for item in walk(node):
        if isinstance(item, A.FuncCall) and isinstance(item.name, A.ID):
            calls.append((item.name.name, place(item)))
    return calls


def _increment_name(node):
    if isinstance(node, A.UnaryOp) and node.op in ('p++', '++') and isinstance(node.expr, A.ID):
        return node.expr.name
    if isinstance(node, A.Assignment) and node.op in ('+=', '=') and isinstance(node.lvalue, A.ID):
        if node.op == '+=' and number(node.rvalue, {}) == 1:
            return node.lvalue.name
        if node.op == '=' and isinstance(node.rvalue, A.BinaryOp) and node.rvalue.op == '+':
            if isinstance(node.rvalue.left, A.ID) and node.rvalue.left.name == node.lvalue.name and number(node.rvalue.right, {}) == 1:
                return node.lvalue.name
    return None


def _divider_condition(node, values):
    if not isinstance(node, A.BinaryOp) or node.op not in ('>=', '>', '=='):
        return None
    for counter, bound in ((node.left, node.right), (node.right, node.left)):
        name = _increment_name(counter)
        limit = number(bound, values)
        if name and isinstance(limit, int) and limit > 0:
            return name, limit + (1 if node.op == '>' else 0)
    return None


def _flag_ids(node):
    result = []
    for item in walk(node):
        if isinstance(item, A.ID) and re.search(r'(?:_flag|_pending|_ready)$', item.name, re.I):
            result.append(item.name)
    return list(dict.fromkeys(result))


def _task_candidates(trees, functions):
    """Return source-supported scheduling observations without inventing a runnable period."""
    candidates = []
    function_by_name = defaultdict(list)
    for item in functions:
        function_by_name[item['name']].append(item)
        for reg in item['registrations']:
            api = reg['api']
            if api in ('Interrupt_register', 'HAL_RegisterCallback'):
                candidates.append(dict(kind='interrupt_registration', entry=reg['entry'], at=reg['at'],
                                       source_function=item['name'], api=api, period_ns=None,
                                       period_status='UNKNOWN_TRIGGER', confidence='DECLARED'))
            elif api in ('xTaskCreate', 'xTaskCreateStatic', 'osThreadNew'):
                candidates.append(dict(kind='rtos_task_registration', entry=reg['entry'], at=reg['at'],
                                       source_function=item['name'], api=api, period_ns=None,
                                       period_status='UNKNOWN_RTOS_SCHEDULE', confidence='DECLARED'))
    flags = defaultdict(lambda: dict(producers=[], consumers=[]))
    for unit, tree, values in trees:
        for definition in (item for item in tree.ext if isinstance(item, A.FuncDef)):
            name = definition.decl.name
            for node in walk(definition.body):
                if isinstance(node, A.If):
                    divider = _divider_condition(node.cond, values)
                    if divider:
                        counter, divisor = divider
                        calls = _direct_calls(node.iftrue)
                        for entry, call_at in calls:
                            candidates.append(dict(kind='software_divider', entry=entry, at=place(node),
                                                   call_at=call_at, source_function=name, counter=counter,
                                                   divisor=divisor, period_ns=None,
                                                   period_status='UNKNOWN_BASE_TICK', confidence='OBSERVED_SOURCE'))
                        if not calls:
                            candidates.append(dict(kind='software_divider', entry=None, at=place(node),
                                                   source_function=name, counter=counter, divisor=divisor,
                                                   released_flags=_flag_ids(node.iftrue), period_ns=None,
                                                   period_status='UNKNOWN_BASE_TICK', confidence='OBSERVED_SOURCE'))
                    for flag in _flag_ids(node.cond):
                        calls = _direct_calls(node.iftrue)
                        flags[flag]['consumers'].append(dict(function=name, at=place(node), calls=[x[0] for x in calls]))
                if isinstance(node, A.Assignment) and isinstance(node.lvalue, A.ID):
                    for flag in _flag_ids(node.lvalue):
                        flags[flag]['producers'].append(dict(function=name, at=place(node), value=show(node.rvalue)))
            for declaration in walk(definition.body):
                if isinstance(declaration, A.Decl) and declaration.init is not None:
                    for flag in _flag_ids(declaration):
                        flags[flag]['producers'].append(dict(function=name, at=place(declaration), value=show(declaration.init)))
        for declaration in tree.ext:
            if not isinstance(declaration, A.Decl) or not isinstance(declaration.type, A.ArrayDecl):
                continue
            entries = [item.name for item in walk(declaration.init) if isinstance(item, A.ID)
                       and item.name in function_by_name]
            if entries:
                candidates.append(dict(kind='function_table', table=declaration.name, at=place(declaration),
                                       entries=list(dict.fromkeys(entries)), period_ns=None,
                                       period_status='UNKNOWN_DISPATCH', confidence='OBSERVED_SOURCE'))
    for flag in sorted(flags):
        value = flags[flag]
        if value['producers'] and value['consumers']:
            candidates.append(dict(kind='flag_handoff', flag=flag, producers=value['producers'],
                                   consumers=value['consumers'], period_ns=None,
                                   period_status='UNKNOWN_CONSUMER_SCHEDULE', confidence='OBSERVED_SOURCE'))
    return candidates


def tasks_for(cfg,functions):
    tasks = [dict(**r,origin='注册调用') for f in functions for r in f['registrations']]
    registered = [t for t in tasks if 'callback_role' in t]
    tasks = [t for t in tasks if 'callback_role' not in t]
    if cfg.get('model') in ('buck','pfc_dab'):
        from project_tasks import schedule
        for item in schedule(cfg):
            task = dict(item, hz=1e9/item['period_ns'], origin='Host 配置', at='project.json')
            tasks.append(task)
        prefix = 'life_' if cfg['model']=='buck' else 'chain_'
        tasks.append(dict(entry=prefix+'trip',hz=None,origin='异步输入',at='Host',role='trip'))
    by_id = {f['id']:f for f in functions}
    for t in tasks:
        found = [f for f in functions if f['name']==t['entry']]
        found = [f for f in found if f['local'] and f['unit']==t.get('unit')] or [
            f for f in found if not f['local']]
        if not found and t.get('handler'):
            handler = t['handler']
            found = [f for f in functions if f['name']==handler]
            found = [f for f in found if f['local'] and f['unit']==t.get('unit')] or [
                f for f in found if not f['local']]
            if len(found) == 1:
                t.update(callback=handler, registration='project.json',
                         route='configured_irq' if 'irq_channel' in t else 'configured_task')
        t.update(paths=[],reachable=[],unresolved=[],empty=[])
        if len(found)!=1:
            t['unresolved'].append(t['entry'])
            continue
        queue = deque([(found[0],[t['entry']])])
        for reg in registered:
            if reg['callback_role']!=t.get('role'):
                continue
            callback = [f for f in functions if f['name']==reg['entry'] and
                        (not f['local'] or f['unit']==reg['unit'])]
            if len(callback)!=1 or 'callback' in t:
                raise ValueError('回调未解析或重复注册 '+reg['entry'])
            t.update(callback=reg['entry'],channel=reg['channel'],registration=reg['at'])
            queue.append((callback[0],[t['entry'],'sil_hal_dispatch',reg['entry']]))
        seen = set()
        while queue:
            f,path = queue.popleft()
            if f['id'] in seen:
                continue
            seen.add(f['id'])
            t['reachable'].append(f['id'])
            if f['empty']:
                t['empty'].append(f['name'])
            if len(path)>1 and (len(path)==2 or f['transitions'] or SIGNAL.search(f['name']) or f['empty']):
                t['paths'].append(path)
            for c in f['calls']+f['indirect']:
                if c.get('target'):
                    queue.append((by_id[c['target']],path+[c['name']]))
                else:
                    t['unresolved'].append(c['name'])
        t['unresolved'] = sorted(set(t['unresolved']))
    if cfg.get('context_adapter'):
        roles = cfg['context_adapter']['callbacks']['channels']
        handlers = {t['role']:t['callback'] for t in tasks if 'callback' in t}
        if set(handlers)!=set(roles) or len(set(handlers.values()))!=len(roles):
            raise ValueError('回调注册缺失或重复调度，请核对 callbacks.channels')
        for t in tasks:
            if 'callback' in t and any(x.split('::')[-1] in set(handlers.values())-{t['callback']}
                                       for x in t['reachable']):
                raise ValueError('回调重复调度 '+t['callback'])
    return tasks


def analyze(paths, root, cwd, cfg, expected, mode):
    functions,units,issues,trees = [],[],[],[]
    for path in sorted(paths):
        unit,code = prepare(path.read_text(errors='replace'),root,cwd)
        if not unit:
            issues.append(path.name+' 无源文件标记')
            continue
        units.append(dict(file=unit,sha256=digest(code)))
        try:
            tree = c_parser.CParser().parse(code,filename=unit)
            enums = enum_values(tree)
            values = dict(enums)
            for declaration in tree.ext:
                if isinstance(declaration, A.Decl) and declaration.init is not None:
                    value = number(declaration.init, values)
                    if value is not None:
                        values[declaration.name] = value
            trees.append((unit, tree, values))
            for d in tree.ext:
                if isinstance(d,A.FuncDef):
                    functions.append(Extract(d,unit,enums,cfg.get('context_adapter',{}).get('callbacks')).out)
        except (c_parser.ParseError,ValueError,RecursionError) as exc:
            issues.append(unit+' '+str(exc)[:240])
    missing = set(expected)-{x['file'] for x in units}
    if missing:
        issues.append('缺少编译单元 '+str(sorted(missing)))
    if not units or not functions:
        issues.append('未解析到 C 函数')
    for f in functions:
        if f['at'].startswith('@host/'):
            f['transitions'] = []
    incomplete = bool(issues)
    index_functions(functions)
    tasks = tasks_for(cfg,functions)
    if not tasks:
        issues.append('未识别任务注册，需确认中断向量和主循环调用周期')
    for t in tasks:
        if not t['reachable']:
            issues.append('入口未解析 '+t['entry'])
        if t['entry'] in t['empty']:
            issues.append('注册入口函数体为空 '+t['entry']+'，请核对当前构建分支和替代路径')
        elif t.get('role')=='trip' and t['empty']:
            issues.append('保护链含空函数 '+', '.join(t['empty'])+'，需验证锁存和撤销后门控')
    return dict(mode=mode,incomplete=incomplete,units=units,functions=functions,tasks=tasks,
                task_candidates=_task_candidates(trees, functions),
                issues=issues,defines=cfg.get('defines',[]),questions=questions(tasks,functions,cfg))


def questions(tasks,functions,cfg):
    q = []
    for t in tasks:
        if t.get('channel') is not None and not t.get('callback'):
            q.append('通道 '+str(t['channel'])+' 注册 '+t['entry']+'，触发源、频率或异步事件、优先级是什么？')
    if not tasks or any(not t.get('hz') and t.get('origin')!='异步输入' and not t.get('channel') for t in tasks):
        q.append('哪些函数从中断或后台任务进入？触发频率、首次相位和先后顺序是什么？')
    if any(f['indirect'] for f in functions):
        q.append('存在间接调用。请核对函数表、动态注册和实际回调目标。')
    if any(f['transitions'] for f in functions):
        q.append('哪些枚举代表系统主状态？故障解除后是自动恢复，还是先撤命令再复归？')
    if any(f['effects'] for f in functions):
        q.append('请核对采样比例、定点格式、使能极性及异步封锁后实际 PWM 恢复条件。')
    if cfg.get('model') is None:
        q.append('请确认功率级和 Host 端口，才能安排闭环行为测试。')
    return q


def diff(old,new):
    def table(a):
        return {f['id']:f for f in a['functions']}
    a,b = table(old),table(new)
    def macros(data):
        return {u['file']:{d.partition('=')[0]:d for d in u['defines']} for u in data.get('profiles',[])}
    prev,now = macros(old),macros(new)
    changes = {u:sorted(k for k in prev[u].keys() | now[u].keys() if prev[u].get(k)!=now[u].get(k))
               for u in prev.keys() & now.keys() if prev[u]!=now[u]}
    return dict(macro_changes=changes,removed=sorted(a.keys()-b.keys()),added=sorted(b.keys()-a.keys()),
                changed=[dict(id=k,before=[x['name'] for x in a[k]['calls']],
                              after=[x['name'] for x in b[k]['calls']],empty=b[k]['empty'])
                         for k in sorted(a.keys() & b.keys()) if a[k]['fingerprint']!=b[k]['fingerprint']])


def from_database(root,scan):
    if not scan['database'] or not scan['units']:
        raise ValueError('请选择有效的 compile_commands.json')
    units = scan['units']
    if any('部分编译单元' in x for x in scan['issues']):
        raise ValueError('数据库含外部、缺失或非 C 单元，请先选定完整 C 目标')
    if len(set(u['file'] for u in units))!=len(units):
        raise ValueError('源文件对应多个构建目标，请先拆分数据库')
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for i,u in enumerate(units):
            if u['ignored']:
                raise ValueError(u['file']+' 存在未解析参数 '+str(u['ignored']))
            path = Path(tmp)/(str(i)+'.i')
            cmd = [os.environ.get('CC','cc'),'-std=c99','-E']
            for folder in u['include_dirs']:
                cmd += ['-I',root/folder]
            cmd += ['-D'+d for d in u['defines']]
            subprocess.run([*cmd,root/u['file'],'-o',path],check=True,timeout=60,cwd=tmp)
            paths.append(path)
        a = analyze(paths,root,root,{},scan['sources'],'database')
        a['profiles'] = units
        a['issues'] += [x for x in scan['issues'] if not x.startswith('编译单元选项不一致')]
        return a


def proposals(cfg,cases,results):
    """Draft fault tests at measured dwell times. Never copy an observed path as a requirement."""
    if cfg['model'] not in ('pfc_dab','buck'):
        return {}
    drafts = {}
    for name,r in results.items():
        case = cases[name]
        if r['status']!='PASS' or any(e[1]=='pin' for e in case['inputs']):
            continue
        transitions = r['transitions']
        for left,right in zip(transitions,transitions[1:]):
            state = str(left[1])
            if state in drafts or not left[3] or left[2] or left[8]:
                continue
            t = round((left[0]+right[0])*500000)+2333
            if t+2>=right[0]*1e6:
                continue
            drafts[state] = dict(base=name,state=state,phase=cfg['names'][state],
                    inputs=[[t,'pin',1],[t+2,'pin',0]],
                    responses=[['trip',0,{'gate':0,'latched':1}]],
                    review=['确认 2 ns 输入在模型中的语义、硬件滤波与锁存策略',
                            '填写期望状态路径、关断保持时间及允许复归的条件'])
    return drafts
