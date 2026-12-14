"""Combine the five offline scopes and the validation evidence."""
import csv
import json
from pathlib import Path
from statistics import median
import sys
from ode_report import MODELS


def render(root):
    audit=root/'audit'
    def load(name):
        return json.loads((audit/name).read_text(encoding='utf-8'))
    def table(name):
        with (audit/name).open() as f:
            return list(csv.DictReader(f))
    bench=load('bench.json')
    extended=load('extended.json')
    matrix=table('matrix.csv')
    scan=table('scan.csv')
    oracle=load('oracle.json')
    if (len(matrix)!=195 or len(oracle)!=150 or len(scan)!=15000 or
        any(int(r['center_ns'])!=k+2 for k,r in enumerate(scan)) or set(bench)!=set(MODELS)):
        raise ValueError('incomplete validation')
    pages={}
    lines=[]
    for key,(name,_) in MODELS.items():
        record=bench[key]
        short,long=record['short'],record['long']
        if not short['pass'] or not long['pass']:
            raise ValueError(key)
        times=short['times_ms']
        lines.append(f"""<tr><td>{name}</td><td>{median(times['ode']):.2f}</td>
<td>{median(times['fast']):.2f}</td><td><b>{short['ratio']:.1f}×</b></td>
<td>{record['case']['end_ns']/1e6:g} ms</td><td>{long['rows']:,}</td>
<td>{long['max_abs']['ns']:.6f}</td><td>{long['max_abs']['vsw_v']*1000:.3f}</td></tr>""")
        pages[name]=(root/key/'SIM_YS_R18_3.html').read_text(encoding='utf-8')
    failed='、'.join(MODELS[k][0] for k,b in bench.items() if not b['default_long']['pass'])
    order='、'.join(MODELS[k][0] for k,b in bench.items() if 'first_discrete_difference' in b['default_long'])
    notice=('常规积分未通过长窗验收的模型有 '+failed+'。' if failed else '常规积分长窗对照通过。')
    if order:
        notice+=order+' 出现离散顺序或状态分歧。'
    page="""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SIM YS R18.3 · 多拓扑事件验证</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#edf2f5;color:#12324a;font:16px/1.65 system-ui,sans-serif}
main{max-width:1160px;margin:auto;padding:14px}header,article{border-radius:14px;padding:clamp(14px,3vw,30px);margin-bottom:14px;background:white}
header{background:#102d43;color:white}small{color:#8be6cf;letter-spacing:2px}h1{font-size:clamp(23px,4vw,34px);line-height:1.3;margin:10px 0}
h2{font-size:21px;margin:0 0 12px}p{margin:10px 0}.grid{display:flex;gap:1.2em;flex-wrap:wrap}
.grid div{flex:1;min-width:138px}strong{display:block;color:#8be6cf;font-size:26px}
table{width:100%;font:14px/1.55 system-ui;font-variant-numeric:tabular-nums;border-collapse:collapse}
td,th{padding:9px;text-align:right;white-space:nowrap;border-bottom:1px solid #dfe8ec}
td:first-child,th:first-child{text-align:left}th{background:#edf4f6}b{color:#00716b}
.note{border-left:4px solid #bb6620;background:#fff6e9;padding:12px}
button{cursor:pointer;padding:8px 14px;background:white;border:1px solid #aec7cb;border-radius:6px;color:#22455a;margin:3px;font:15px system-ui}
button[aria-pressed=true]{background:#087867;border-color:#087867;color:white}
iframe{border:0;display:block;width:100%;height:2600px}summary{cursor:pointer;font-weight:bold}
</style><main><header><small>SIM YS　 /　 SYSTEM SIL　 ·　 R18.3</small>
<h1>开关事件、异步保护与用户状态机</h1>
<p>在同一份 C 控制器上，比较分段快速求解和 TR-BDF2。先核对事件顺序与状态，再看运行时间。</p>"""
    page+=f"""<div class="grid"><div><strong>{len(matrix)}</strong>跨模型对照工况</div>
<div><strong>{len(scan):,}</strong>Boost 窄脉冲相位</div>
<div><strong>{extended['rows']:,}</strong>100 ms 参考记录</div>
<div><strong>{max(extended['error_ns'].values()):.5f} ns</strong>长窗最大时间差</div></div></header>
<article><h2>速度与误差分开测量</h2>
<p>左侧为 1 ms 仿真耗时。每条路径交替运行五次取中位数，单位 ms，包含启动进程和解析事件，不含编译与绘图。右侧为快速路径与加密积分的长窗对照。</p>
<div style="overflow:auto"><table><tr><th>模型</th><th>常规积分</th><th>快速</th><th>加速比</th><th>长窗</th><th>对照行数</th><th>时间差 ns</th><th>电压差 mV</th></tr>
{''.join(lines)}</table></div>
<p>长窗各行逐项核对事件、模式、门控、锁存、许可、状态和比较器电平。最大绝对误差限为 1 ns、1 mA、50 mV。电压指开关管 Vds 或 LLC 谐振电容电压。长窗行数含终点标记。</p>
<p class="note">{notice}表中长窗采用加密积分作参考，常规积分的对照结果见 bench.json。</p>
<details><summary>查看边界、反例与验证范围</summary>
<p>Boost 另跑 {len(oracle)} 组解析对照。2 ns 全宽扰动在 15.5 µs 窗口内逐纳秒平移，每次捕获一次保护和一次回落。相位扫描最大时间差 {max(float(r['max_error_ns']) for r in scan):.6g} ns。</p>
<p>单次 100 ms Boost 主机运行耗时 {extended['elapsed_s']:.3f} s，最大电流差 {extended['amps']*1000:.6g} mA，最大电压差 {extended['volts']*1000:.6g} mV。运行时间随主机负载变化。</p>"""
    for key,b in bench.items():
        err=b['default_long'].get('first_discrete_difference')
        if err:
            page+=f"""<p>{MODELS[key][0]} 首次离散分歧发生在第 {err['index']+1} 行。加密积分在 {err['refined']['ns']} ns 记录 {err['refined']['event']}，常规积分在 {err['ode']['ns']} ns 记录 {err['ode']['event']}。</p>"""
    page+="""<p>输入分段、模型参数与搜索上限受限。PFC 只覆盖冻结输入与正弦波峰后 2 ms。LLC 为原边折算的电阻负载。没有模拟实机延迟、互补桥臂死区或中断超时。结果不代表任意输入或硬件可靠性。</p></details></article>
<article><h2>切换模型，回看同一个故障</h2><p>以下为单独的 110 µs 交互示例，扰动全宽 10 ns。先点「异步保护」，再看「请求复归」。底部可改写 C 函数绑定和导出配置。</p><div id="tabs"></div></article>
<iframe id="scope" title="单模型交互波形与配置"></iframe></main>"""
    page+='<script>const pages='+json.dumps(pages,ensure_ascii=False).replace('<','\\u003c')+""";
const frame=document.getElementById('scope'), tabs=document.getElementById('tabs');
frame.onload=()=>{const doc=frame.contentDocument;
 const resize=()=>{frame.style.height=doc.querySelector('main').offsetHeight+30+'px'};
 resize();if(window.ResizeObserver)new ResizeObserver(resize).observe(doc.querySelector('main'));
};
for(const [name,html] of Object.entries(pages)){
 const button=document.createElement('button');button.textContent=name;tabs.append(button);
 button.onclick=()=>{for(const b of tabs.children)b.setAttribute('aria-pressed',b===button);frame.srcdoc=html};
}
tabs.firstElementChild.click();
</script></html>"""
    (root/'SIM_YS_R18_3.html').write_text(page,encoding='utf-8')


if __name__=='__main__':
    render(Path(sys.argv[1]))
