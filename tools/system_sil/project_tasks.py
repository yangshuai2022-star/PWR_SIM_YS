"""Validated Host task declarations shared by build, audit and execution."""
import re


BUILTINS = {'buck': ('system', 'control'), 'pfc_dab': ('frame', 'system', 'pfc', 'dab')}
ROLES = {'system': 'supervise', 'frame': 'receive'}
RESERVED = set('init end trip clear drop request reset load link pin vac oc zcd receive supervise inputs'.split())
RESERVED.update(name for keys in BUILTINS.values() for name in keys)
MAX_NS = 60_000_000_000


def enabled(cfg):
    return any(k in cfg for k in ('tasks', 'phase_ns', 'priority', 'cost_ns', 'deadline_ns', 'schedule_mode', 'irq'))


def schedule(cfg):
    model = cfg['model']
    builtin = BUILTINS[model]
    mode = cfg.get('schedule_mode', 'behavior')
    if mode not in ('behavior', 'native', 'mcu'):
        raise ValueError('schedule_mode must be behavior, native or mcu')
    if mode == 'mcu':
        import project_irq
        project_irq.validate(cfg)
    elif 'irq' in cfg:
        raise ValueError('irq requires schedule_mode=mcu')
    custom = cfg.get('tasks', {})
    if not isinstance(custom, dict) or (mode != 'behavior' and not custom):
        raise ValueError('tasks must map task names to firmware bindings')
    if custom and 'bindings' not in cfg:
        raise ValueError('custom tasks require a declarative firmware port')
    for name, binding in custom.items():
        if not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]{0,30}', name) or name in RESERVED:
            raise ValueError('invalid or reserved task name ' + name)
        if (not isinstance(binding, list) or len(binding) != 2 or not isinstance(binding[0], str)
                or not re.fullmatch(r'[A-Za-z_]\w*', binding[0]) or not isinstance(binding[1], list)
                or not all(isinstance(x, str) for x in binding[1])):
            raise ValueError('tasks.' + name + ' requires [function, [arguments]]')
    periods = cfg.get('periods_ns')
    if not isinstance(periods, dict) or not 1 <= len(periods) <= 24:
        raise ValueError('periods_ns requires 1..24 tasks')
    required = set(custom) | (set(builtin) if mode == 'behavior' else set())
    if not required <= set(periods) <= set(builtin) | set(custom):
        raise ValueError('periods_ns must match active model roles and tasks')
    for key in ('phase_ns', 'priority', 'cost_ns', 'deadline_ns'):
        values = cfg.get(key, {})
        if not isinstance(values, dict) or set(values) - set(periods):
            raise ValueError(key + ' must refer to scheduled tasks')
    costs = cfg.get('cost_ns', {})
    if costs and set(costs) != set(periods):
        raise ValueError('cost_ns must specify every periodic task in CPU mode')
    if cfg.get('deadline_ns') and not costs:
        raise ValueError('deadline_ns requires cost_ns')
    prefix = 'life_' if model == 'buck' else 'chain_'
    result = []
    for i, name in enumerate((*builtin, *custom)):
        if name not in periods:
            continue
        period = periods[name]
        phase = cfg.get('phase_ns', {}).get(name, 0)
        priority = cfg.get('priority', {}).get(name, i + 1)
        cost = costs.get(name, 0)
        deadline = cfg.get('deadline_ns', {}).get(name, period)
        if type(period) is not int or not 0 < period <= MAX_NS:
            raise ValueError('invalid periods_ns.' + name)
        if model == 'buck' and not enabled(cfg) and period % 20000:
            raise ValueError('legacy Buck periods_ns must be multiples of 20000')
        if type(phase) is not int or not 0 <= phase < period:
            raise ValueError('phase_ns.' + name + ' must be in [0, period_ns)')
        if type(priority) is not int or not 0 <= priority <= 255:
            raise ValueError('priority.' + name + ' must be an integer in [0,255]')
        if costs and (type(cost) is not int or not 0 < cost <= MAX_NS):
            raise ValueError('invalid cost_ns.' + name)
        if type(deadline) is not int or not 0 < deadline <= MAX_NS:
            raise ValueError('invalid deadline_ns.' + name)
        role = ROLES.get(name, name)
        item = dict(name=name, role=role, entry=prefix+role if name in builtin else 'sil_job_'+name,
                    period_ns=period, phase_ns=phase, priority=priority, cost_ns=cost, deadline_ns=deadline)
        if name in custom:
            item['handler'] = custom[name][0]
            if name in cfg.get('irq', {}).get('channels', {}):
                item['irq_channel'] = cfg['irq']['channels'][name]
        result.append(item)
    return result


def generate_header(cfg):
    model = 'LifeInput' if cfg['model'] == 'buck' else 'ChainInput'
    lines = ['static const SilTaskSpec sil_specs[] = {']
    for spec in schedule(cfg):
        lines.append('    {"%(name)s", %(period_ns)dULL, %(phase_ns)dULL, %(priority)du, '
                     '%(cost_ns)dULL, %(deadline_ns)dULL},' % spec)
    lines.append('};')
    proto = 'void sil_user_task(unsigned id, const '+model+' *in, int request, int reset, int link)'
    if cfg.get('tasks'):
        lines.append(proto+';')
    else:
        lines.append('static '+proto+' { (void)id; (void)in; (void)request; (void)reset; (void)link; }')
    return '\n'.join(lines)+'\n'


def generate_jobs(cfg):
    if not cfg.get('tasks'):
        return []
    chain = cfg['model'] == 'pfc_dab'
    model = 'ChainInput' if chain else 'LifeInput'
    fields = ['ns', 'bus_v', 'output_v', 'pin', 'vac_rms' if chain else 'current_a']
    args = {key: 'in->'+key for key in fields}
    args.update(us='in->ns/1000', time_s='in->ns*1e-9', request='request')
    if chain:
        args.update(reset='reset', link='link')
    obj = cfg.get('context', {}).get('object', '')
    if re.fullmatch(r'[a-zA-Z_]\w*', obj):
        args['context'] = '&'+obj
    params = 'const '+model+' *in, int request, int reset, int link'
    src, cases = [], []
    for i, spec in enumerate(schedule(cfg)):
        name = spec['name']
        if name not in cfg['tasks']:
            continue
        fn, keys = cfg['tasks'][name]
        if any(k not in args for k in keys):
            raise ValueError('tasks.'+name+' arguments must use '+str(list(args)))
        call = fn+'('+', '.join(args[k] for k in keys)+')'
        if 'irq_channel' in spec:
            call = 'sil_irq_raise('+str(spec['irq_channel'])+'u)'
        src.append('void '+spec['entry']+'('+params+') { '+call+'; }')
        cases.append(f'    case {i}: '+spec['entry']+'(in, request, reset, link); break;')
    return src + ['void sil_user_task(unsigned id, '+params+') {', '    switch (id) {',
                  *cases, '    }', '}']
