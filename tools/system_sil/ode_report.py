"""Offline System SIL viewer. Retain switch edges and all discrete records."""
import csv
import json
from html import escape
from pathlib import Path
import sys

MODELS={
    'boost':('Boost','30 V 刚性母线，40 µH，1 nF'),
    'buck':('Buck','12 V 刚性输出，22 µH，680 pF。纵轴为高侧 Vds，开关节点电压等于输入电压减去 Vds'),
    'pfc':('PFC 定点','400 V 刚性母线，350 µH，220 pF。整流输入冻结于当前电压'),
    'pfc_crest':('PFC 波峰段','400 V 母线，350 µH，220 pF。50 Hz 输入从波峰下降，每 5 µs 更新输入与峰值电流指令'),
    'llc':('LLC','100 kHz 双极性方波，Lr 20 µH，Cr 100 nF，Lm 80 µH，原边等效负载 16 Ω。门控表示桥使能，极性见事件表')
}
LABEL={'line':'电网更新','bridge':'桥换向或使能','peak_update':'新限值关断','task':'状态任务','reset':'请求复归','gate_on':'开通','peak':'峰值关断',
       'diode':'二极管导通','zcd':'电流过零','valley':'谷底','crest':'波峰',
       'trip':'异步保护','pin_clear':'比较器回落','end':'结束'}


def render(folder):
    def load(name):
        return json.loads((folder/name).read_text(encoding='utf-8'))
    result=load('result.json')
    cfg=result['profile']
    names=cfg.get('states',{})
    c=cfg['case']
    plant=c.get('plant','boost')
    engine=c.get('engine','ode')
    title,parameters=MODELS[plant]
    method={'ode':'TR-BDF2','refined':'TR-BDF2 加密','fast':'矩阵指数' if plant=='llc' else '分段解析'}[engine]
    llc=plant=='llc'
    voltage='Cr 电压' if llc else 'Vds'
    with (folder/'events.csv').open() as f:
        events=list(csv.DictReader(f))
    data=[]
    with (folder/'wave.csv').open() as f:
        last=-1e20
        for row in csv.DictReader(f):
            t=float(row['ns'])
            near_pulse=abs(t-c['pulse_ns'])<=c['half_width_ns']+12
            if not near_pulse and row['event']=='sample' and t-last<c['end_ns']/10000:
                continue
            data.append([t]+[float(row[k]) for k in
                     ('i_a','vsw_v','sense_a','gate','pin','latch','state','permit')])
            if plant=='pfc_crest':
                data[-1].append(float(row['limit_a']))
            last=t
    def first(key):
        return next((float(r['ns']) for r in events if r['event']==key),None)
    def count(key):
        return sum(x['event']==key for x in events)
    stats=result['stats']
    status='未设置检查点' if not result['checks'] else '检查点通过'
    if result['errors']:
        status='检查失败'
    page="""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SIM YS · 多拓扑事件验证</title><style>
*{box-sizing:border-box}body{margin:0;background:#edf2f5;color:#12324a;font:16px/1.65 system-ui,sans-serif}
main{max-width:1160px;margin:auto;padding:14px}
header,section{border-radius:14px;padding:clamp(14px,3vw,30px);margin-bottom:14px;background:#fff}
header{background:#102d43;color:white}small{color:#8be6cf;letter-spacing:2px}
h1,h2{line-height:1.3;margin:10px 0 16px}h2{font-size:21px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:12px}
.grid strong{color:#8be6cf;font-size:26px;display:block}.window,pre{overflow:auto}pre{background:#f2f6f8;padding:12px}
button,input,textarea,select{border:1px solid #bfd0db;background:#f6fafb;color:#095662;font-size:14px;border-radius:6px;padding:7px 10px;margin:3px}
button{cursor:pointer}button:hover,button:focus{background:#dcf7ed}
output{display:block;padding:12px;background:#eaf6f4;border-left:4px solid #008071;font-size:14px;font-variant-numeric:tabular-nums}
svg{width:100%;min-width:720px;font:14px system-ui;touch-action:pan-y}
table{border-collapse:collapse;width:100%;font:14px/1.55 system-ui;font-variant-numeric:tabular-nums}
td,th{white-space:nowrap;padding:7px;text-align:left;border-bottom:1px solid #e0e8ec}
th{background:#edf4f6;position:sticky;top:0}tr:hover{background:#edf8f6}
details{padding:12px 0}summary{cursor:pointer;color:#00716b;font-weight:bold}
label{display:flex;flex-direction:column;font-size:14px}input,textarea{min-width:0}textarea{font:14px monospace;width:100%}
@media print{.buttons,button{display:none}svg{min-width:0}section{break-inside:avoid}}
</style><main><header><small>SIM YS　 /　 SYSTEM SIL　 ·　 R18.3</small>
"""
    note='谐振电流绝对值保护' if llc else f"初始峰值设定 {c['peak_a']} A"
    action=f"{count('bridge')} 次桥驱动更新" if llc else f"{count('peak')+count('peak_update')} 次峰值关断"
    page+=f"""<h1>{title}　·　{method}</h1><p>输入 {c['vin']} V　·　{note}　·　任务周期 {c['task_ns']/1000:g} µs</p>
<p>{parameters}</p>
<div class="grid"><div><strong>{action}</strong>驱动动作</div><div><strong>{count('zcd')}</strong>电流过零</div><div><strong>{'不适用' if llc else count('valley')}</strong>检测到谷底</div><div><strong>{count('trip')}</strong>保护触发</div><div><strong>{status}</strong>{result['checks']} 个状态检查点</div></div></header>"""
    if (folder/'comparison.json').exists():
        pair=load('comparison.json')
        if pair['pass']:
            d=pair['max_abs']
            page+=f"""<section><strong>与加密 TR-BDF2 对照通过</strong>　{pair['rows']} 条记录一致。最大偏差为 {d['ns']:.6g} ns、{d['i_a']*1000:.6g} mA、{d['vsw_v']*1000:.6g} mV。</section>"""
        else:
            page+='<section>对照失败<pre>'+escape(json.dumps(pair,indent=2))+'</pre></section>'
    if result['errors']:
        page+='<section><pre>'+escape(str(result['errors']))+'</pre></section>'
    page+='''<section id="scope"><h2>01　状态机与功率级共用时间轴</h2>
<div class="buttons"><button data-at="-1">全程</button>'''
    for key,radius in [('trip',12),('zcd',1350),('reset',1500),('peak',60),('valley',800)]:
        if first(key) is not None:
            page+=f'<button data-at="{first(key)}" data-width="{radius}">{LABEL[key]}</button>'
    page+='''</div><div class="window"><svg id="plot" viewBox="0 0 1080 520"></svg></div>
<output id="read">点击波形读取相邻记录。多个事件同刻发生时，光标显示最后一条。</output>
<p>折线来自求解器接受步，显示时抽稀并保留事件点。红色虚线标出比较阈值。点击读取离散记录，连线仅供浏览。</p></section>'''
    changes=[]
    last_state=None
    for r in events:
        st=r['state']
        if st!=last_state:
            changes.append(f"{float(r['ns'])/1000:g} µs　{escape(str(names.get(st,st)))}")
            last_state=st
    page+='<section><h2>用户状态变化</h2><p>'+'　→　'.join(changes)+'</p>'
    if first('trip') is not None:
        page+=f"<p>首次异步保护发生在 {first('trip'):.5f} ns。周期任务共读到 {stats['adc_hits']} 次比较器高电平。对照门控与锁存轨迹，可区分异步关断和后台状态更新。</p>"
    page+='</section>'
    page+='<section><h2>02　按事件回看因果顺序</h2><p>点时间跳转至对应波形。事件表保留同一时刻的先后记录。</p><div class="window" style="max-height:400px"><table><tr>'
    page+=''.join(f'<th>{s}</th>' for s in ('时间 ns','事件','模式','电流 A',voltage+' V','检测 A','门控','锁存','状态','许可'))+'</tr>'
    for r in events:
        key=r['event']
        rad=14 if key in ('trip','pin_clear') else 1300
        page+=f"""<tr><td><button data-at="{float(r['ns'])}" data-width="{rad}">{float(r['ns']):.4f}</button></td>
<td>{LABEL[key]}</td><td>{escape(r['mode'])}</td><td>{float(r['i_a']):.5f}</td><td>{float(r['vsw_v']):.4f}</td>
<td>{float(r['sense_a']):.5f}</td><td>{int(r['gate'])}</td><td>{int(r['latch'])}</td>
<td>{escape(str(names.get(r['state'],r['state'])))}</td><td>{int(r['permit'])}</td></tr>"""
    page+='</table></div></section>'
    page+=f"""<section><h2>03　{method} 数值检查</h2>
<p>当前场景接受 {stats['accepted']:,} 步，步长范围 {stats['min_ns']:.6g}～{stats['max_ns']:.6g} ns。</p>"""
    if engine=='fast':
        page+='<p>快速路径按事件分段，不执行牛顿迭代。上方步数只统计实际推进段，不含根定位试算。</p>'
    else:
        page+=f"""<p>误差拒步 {stats['error_reject']} 次，牛顿拒步 {stats['newton_reject']} 次，定位重试 {stats['event_retry']} 次。单步牛顿迭代累计最大值 {stats['newton_max']}，密集事件告警 {stats['zeno']} 次。</p>"""
    if (folder/'audit.json').exists():
        a=load('audit.json')
        page+=f"""<p>以下基准固定使用 Boost 示例固件和常规 TR-BDF2。{a['total']} 组对照中，解析解和积分器的 {a['records']:,} 条记录逐项核对了事件类型、顺序、开关指令、锁存和状态。表内为最大绝对时间差。</p>
<table><tr><th>事件</th><th>时间差 ns</th></tr>"""
        for k in ('peak','diode','zcd','valley','crest','trip','pin_clear','gate_on'):
            page+=f"<tr><td>{LABEL[k]}</td><td>{a['maximum_ns'][k]:.6f}</td></tr>"
        page+=f"""</table><p>反例中，保持电路参数不变，取消外部扰动区间限制后检测到 {a['unbounded_trips']} 次保护。区间限制只提供三角扰动的起点、顶点和终点，实际跳闸由求解出的电感电流和传感器扰动共同决定。</p>"""
    if (folder/'scan.csv').exists():
        with (folder/'scan.csv').open() as f:
            cases=list(csv.DictReader(f))
        if len(cases)!=15000 or any(int(x['center_ns'])!=i+2 for i,x in enumerate(cases)):
            raise ValueError('incomplete phase scan')
        worst=max(cases,key=lambda r:float(r['max_error_ns']))
        page+=f"""<p>另用当前求解方式对 Boost 示例扫描 15,000 个相位。全宽 2 ns 的三角扰动逐纳秒移动，窗口为 15.5 µs。最大事件时间偏差 {float(worst['max_error_ns']):.6f} ns，出现在中心时刻 {worst['center_ns']} ns 的工况。此项只覆盖示例输入域。</p>"""
    page+='''<p>忽略器件传播延迟和实际电网寄生。数值一致性不能用于判定真实硬件的保护性能。</p></section>
<section><h2>04　接入自己的 C 状态机</h2><p>先复制示例工程，再填写原有函数名。导出的配置与自有源码放在同一目录。检查点与开关机命令可在 JSON 中修改。自定义接口可直接实现 user_port.h。</p>
<pre>python3 tools/system_sil/run_ode.py --init my_power
python3 tools/system_sil/run_ode.py --inspect my_power
python3 tools/system_sil/run_ode.py --profile my_power/profile.json --out build/my_run</pre>'''
    if 'bindings' in cfg:
        from run_ode import PLANTS,ENGINES
        page+='<div class="grid"><label>功率级<select id="plant">'
        for key,(lo,nom,hi) in PLANTS.items():
            sel='selected' if key==plant else ''
            page+=f'<option {sel} data-lo="{lo}" data-hi="{hi}" data-nom="{nom}" value="{key}">{MODELS[key][0]}　{lo}～{hi} V</option>'
        page+=f'</select></label><label>输入 V<input id="vin" type="number" value="{c["vin"]}"></label><label>求解方式<select id="engine">'
        for key in ENGINES:
            sel='selected' if key==engine else ''
            page+=f'<option {sel} value="{key}">{key}</option>'
        page+='</select></label></div>'
        page+='<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(210px,1fr))">'
        for k,name in [('sources','源文件，逗号分隔'),('headers','头文件，逗号分隔'),('init','初始化'),('trip','异步故障入口'),('task','状态任务'),('task_args','状态任务参数顺序'),('state','状态编号读取'),('permit','开机许可读取'),('latched','锁存读取')]:
            v=cfg.get(k,cfg['bindings'].get(k))
            if isinstance(v,list):
                v=','.join(v)
            page+=f'<label>{name}<input data-key="{k}" value="{escape(v,quote=True)}"></label>'
        page+='</div><label>状态任务周期 ns<input id="period" type="number" min="1" step="1" value="'+str(c['task_ns'])+'"></label>'
        for key,label in [('states','状态编号和名称'),('checks','任务执行后的检查点，时间单位 ns')]:
            val=json.dumps(cfg.get(key,{} if key=='states' else []),ensure_ascii=False)
            page+=f'<label>{label}<textarea rows="3" id="{key}">{escape(val)}</textarea></label>'
        page+='''<p>任务参数可选 run、reset、trip_pin、ns、current_a、switch_v。无参数函数留空。检查点须对齐任务时刻。修改后点击导出，重新运行才会得到新结果。</p>
<button id="export">导出 profile.json</button><span id="message" role="status"></span>'''
    page+='<details><summary>本次实际使用的配置</summary><pre>'+escape(json.dumps(cfg,indent=2,ensure_ascii=False))+'</pre></details></section></main>'
    page+='<script>const rows='+json.dumps(data,separators=(',',':'))+',cfg='+json.dumps(cfg,ensure_ascii=False).replace('<','\\u003c')+';\n'
    page+=(Path(__file__).with_name('ode_view.js')).read_text(encoding='utf-8')+'</script></html>'
    (folder/'SIM_YS_R18_3.html').write_text(page,encoding='utf-8')


if __name__=='__main__':
    render(Path(sys.argv[1]))
