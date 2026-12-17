"""Render the R13-18 host run. Python standard library only."""
from pathlib import Path
import csv
import json
import sys


def chart(title,unit,data,tracks,marks,info,states=None):
    left=109
    end=1080
    h=80*len(tracks)+65
    start,last=data[0][0],data[-1][0]
    def x(t):
        return left+(t-start)*(end-left)/(last-start)
    parts=[f'<section><h2>{title}</h2><p>{info}</p><div class="window"><svg viewBox="0 0 1110 {h}" data-lo="{start}" data-hi="{last}">']
    for i in range(9):
        t=start+i*(last-start)/8
        parts.append(f'<path d="M{x(t)} 12V{h-36}" stroke="#d6e2e8" stroke-dasharray="3 3"/><text x="{x(t)}" y="{h-11}" text-anchor="middle">{t:.5g}</text>')
    parts.append(f'<text x="6" y="{h-11}">{unit}</text>')
    for j,(name,low,high,color,step) in enumerate(tracks,1):
        base=80*j
        parts.append(f'<text x="4" y="{base-24}" fill="{color}" font-weight="600">{name}</text><path d="M109 {base}H1080" stroke="#d6e2e8"/>')
        def y(v):
            return base-53*(v-low)/(high-low)
        if states and j==1:
            seg=[data[0]]
            for d in data[1:]:
                if d[j]!=seg[-1][j]:
                    seg.append(d)
            for a,b in zip(seg,seg[1:]+[data[-1]]):
                label,c=states[int(a[j])]
                w=x(b[0])-x(a[0])
                parts.append(f'<rect x="{x(a[0])}" y="26" width="{w}" height="50" fill="{c}"><title>{label} {a[0]:g}</title></rect>')
                if w>42:
                    parts.append(f'<text x="{x(a[0])+w/2}" y="56" text-anchor="middle" fill="white">{label}</text>')
            continue
        if not step:
            parts.append(f'<text x="102" y="{base-47}" text-anchor="end">{high}</text><text x="102" y="{base+1}" text-anchor="end">{low}</text>')
        path=f'M109 {y(data[0][j]):.2f}'
        for d in data[1:]:
            path+=(f'H{x(d[0]):.2f}V{y(d[j]):.2f}' if step else f'L{x(d[0]):.2f} {y(d[j]):.2f}')
        parts.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
    parts.append(f'<path class="cursor" stroke="#df5240" stroke-width="1.5" d="M0 12V{h-34}" transform="translate(109 0)"/></svg></div>')
    parts.append('<div class="buttons">'+''.join(f'<button type="button" data-t="{t}">{label}</button>' for t,label in marks)+'</div><output>点击标签或波形读取记录点</output>')
    vals=dict(rows=data,labels=[k[0] for k in tracks],unit=unit,states=[k[0] for k in states] if states else [])
    parts.append('<script type="application/json">'+json.dumps(vals,separators=(',',':'))+'</script></section>')
    return ''.join(parts)


def render(folder):
    def read(k):
        return json.loads((folder/(k+'.json')).read_text())
    def csv_rows(k):
        with (folder/(k+'.csv')).open() as f:
            return list(csv.DictReader(f))
    stats=read('verification')
    fast,tr=read('fast'),read('tr')
    li=csv_rows('lifecycle')
    hybrid=csv_rows('m2')
    full=csv_rows('m1')
    average=csv_rows('m0')
    html="""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SIM YS · 多速率系统仿真</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#eaf0f3;color:#19374a;font:16px/1.65 system-ui,sans-serif}
main{max-width:1180px;margin:auto;padding:14px}section,header{background:white;border-radius:14px;padding:clamp(16px,3vw,32px);margin-bottom:16px}
header{background:#0b2b40;color:white}small{letter-spacing:2px;color:#80e4d3}h1,h2{line-height:1.35;margin:8px 0 16px}h2{font-size:21px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:16px}.cards b{display:block;font-size:28px;color:#95ebdb}
svg{width:100%;min-width:740px;font:14px system-ui}button{border:1px solid #bdd4de;border-radius:6px;color:#035f6b;background:#fff;font-size:14px;padding:6px 10px;cursor:pointer}
button:hover,button:focus{background:#e4f8f4}.buttons{display:flex;flex-wrap:wrap;gap:7px;margin-top:8px}output{display:block;margin-top:10px;background:#f1f6f8;border-left:3px solid #028678;padding:10px;font-size:14px;font-variant-numeric:tabular-nums}
.window{overflow:auto}table{width:100%;border-collapse:collapse;font-size:14px}td,th{border-bottom:1px solid #e2e9ed;text-align:left;padding:8px;white-space:nowrap}th{background:#eef5f8}
@media print{.buttons,output{display:none}svg{min-width:0}section{break-inside:avoid}*{print-color-adjust:exact}}
</style><main><header><small>SIM YS　 /　 SYSTEM SIL　 ·　 R13–R18</small>
<h1>从开关机流程到两次采样之间的故障</h1>
<p>LI 原始固件负责整机流程。独立的两级 Buck 示例验证异步事件、多速率控制和模型切换。两个场景采用各自的时间轴。</p>"""
    html+=f"""<div class="cards"><div><b>{stats['run_entries']} 次</b>LI 进入运行</div><div><b>1.5 µs</b>异步脉冲宽度</div>
<div><b>{fast['speedup']:.2f}×</b>快速模型分支加速</div><div><b>{stats['full_delta']['vout']:.3f} V</b>混合与全开关最大输出差</div></div></header>"""
    teal,blue,amber,red='#007e70','#2068a6','#ae6309','#c3413a'
    states=list(zip('停机 初始化 验电 预充 就绪 软启 运行 故障'.split(),
                    ['#657885','#7b629a',blue,amber,'#47689c','#23948b',teal,red]))
    data=[[int(r['tick'])/60,int(r['state']),float(r['vbus_v']),int(r['enable']),int(r['trip'])] for r in li]
    html+=chart('01　LI 1.6 kW PFC · 上电、保护、复归与重启','ms',data,
                [('主状态',0,7,blue,1),('母线 V',0,450,blue,0),('拍初使能',0,1,teal,1),('故障输入',0,1,red,1)],
                [(1026,'首次软启动'),(2303,'故障注入'),(2400,'故障中复归'),(2800,'再次复归'),(3150,'重新开机'),(5700,'关机'),(6000,'再次开机')],
                '60 kHz 控制、1 kHz 保护、200 Hz 状态任务。母线按事件和趋势点连线，主状态取拍末。第一次复归时故障仍存在。',states)
    html+='<section><details><summary>逐次核对 LI 状态转移与故障码</summary><div class="window"><table><tr><th>控制拍</th><th>时间 ms</th><th>状态转移</th><th>故障码</th><th>母线 V</th></tr>'
    for r in li:
        if r['state']!=r['state_before']:
            html+=f"""<tr><td>{int(r['tick'])}</td><td>{int(r['tick'])/60:g}</td><td>{states[int(r['state_before'])][0]} → {states[int(r['state'])][0]}</td><td>{int(r['fault'])}</td><td>{float(r['vbus_v']):.3f}</td></tr>"""
    html+='</table></div></details></section>'
    short=[[(int(r['tick'])-720000)/60]+[float(r[k]) for k in ('pin','latch','q1','q2','state')]
           for r in hybrid if 719400<=int(r['tick'])<=730200]
    html+=chart('02　两级 Buck · 采样之间的短脉冲','µs',short,
                [('故障输入',0,1,red,1),('锁存',0,1,amber,1),('前级开关',0,1,teal,1),('后级开关',0,1,blue,1),('监控故障',0,1,red,1)],
                [(0,'同步采样'),(137/60,'触发封锁'),(227/60,'输入消失'),(50,'监控确认'),(100,'解除锁存'),(150,'监控恢复')],
                '以 12 ms 为零点。+2.283 µs 外部故障置位，+3.783 µs 消失。两路开关指令在触发时归零，监控任务在 +50 µs 观察到锁存。示例采用理想逻辑，未模拟实际驱动延迟。')
    def samples(records):
        return [r for r in records if r['event']=='sample']
    values=[[int(a['tick'])/60000,float(a['vout']),float(b['vout']),float(c['vout']),int(a['switched'])]
            for a,b,c in zip(samples(hybrid),samples(full),samples(average))]
    html+=chart('03　同一负载阶跃与故障 · 三种模型','ms',values,
                [('混合 V',8,13,teal,0),('开关 V',8,13,blue,0),('平均 V',8,13,amber,0),('开关区间',0,1,teal,1)],
                [(6,'负载阶跃'),(10,'进入开关模型'),(12,'故障附近'),(16,'切回平均模型'),(21,'恢复后')],
                '两级同步 Buck 共享中间母线。前级 60 kHz，后级 25 kHz。6 ms 时负载由 6 Ω 变为 4 Ω。混合模型在 10 至 16 ms 使用开关方程。图上每 5 µs 取样一次。')
    s=stats['cpu']
    g=stats['guard']
    html+=f"""<section><h2>04　误差、时序和加速边界</h2>
<p>独立比较器实验将电流从 0 以 1 mA/ns 上升至 3.75 A 后对称下降，阈值为 3 A。50 kHz ADC 只在 0 和 20 µs 采样，高电平采样计数为 {g['adc_high']}。预测器以 500 ns 扫描并二分，在 {g['rise_ns']} ns 检出上升，在 {g['fall_ns']} ns 检出下降。等于阈值仍算高。若一次扫描内出现多次穿越，不能保证全部检出。</p>
<p>混合模型与全程开关模型按 4400 个共同采样点比较。最大输出电压差 {stats['full_delta']['vout']:.4f} V，最大母线电压差 {stats['full_delta']['vbus']:.4f} V。混合模型最大步长从 0.5 µs 减半，最大输出差 {stats['fine_delta']['vout']*1000:.3f} mV。这些数字不包含采样点之间的峰值误差。</p>
<p>示例 CPU 使用给定耗时。ADC 延迟 0.8 µs，前后级 ISR 分别用时 2 µs、4 µs。{s['writes']} 次写入、{s['preemptions']} 次抢占、{s['late']} 次超期、{s['overrun']} 次采样覆盖。LI 任务沿用原始时序，未测量目标板 WCET。</p>
<div class="window"><table><tr><th>LI 模型</th><th>分支</th><th>共享历史</th><th>逐次冷启动</th><th>进程快照</th><th>加速</th></tr>"""
    for tag,r in [('快速',fast),('TR-BDF2',tr)]:
        html+=f"""<tr><td>{tag}</td><td>{r['branches']}</td><td>{r['prefix_ms']/1000:g} s</td><td>{r['cold_s']:.3f} s</td><td>{r['fork_s']:.3f} s</td><td>{r['speedup']:.2f}×</td></tr>"""
    html+='''</table></div><p>每条分支另运行 180 ms。Linux 单线程进程串行派生，拼接后与冷启动逐字节相同。耗时取 5 次墙钟测量的中位数，加速比为两个中位数之比，受机器负载影响。结果只适用于共同历史相同的实验。未验证 Windows 快照、实际门极、实板保护或跨 MCU 通信。</p></section></main>
<script>
for(const sec of document.querySelectorAll("section")){
 const node=sec.querySelector('script');if(!node)continue;
 const {rows,labels,unit,states}=JSON.parse(node.textContent);
 const svg=sec.querySelector("svg"), line=sec.querySelector(".cursor"),out=sec.querySelector("output");
 const lo=+svg.dataset.lo,hi=+svg.dataset.hi;
 function seek(t){
  let i=0,j=rows.length;
  while(i<j){let m=(i+j)>>1;if(rows[m][0]<=t+1e-9)i=m+1;else j=m}
  let r=rows[Math.max(0,i-1)];
  line.setAttribute("transform","translate("+(109+971*(r[0]-lo)/(hi-lo))+" 0)");
  out.textContent=(+r[0].toFixed(4))+ " "+unit+"　"+labels.map((k,n)=>k+" "+(states.length&&n===0?states[r[1]]:+r[n+1].toFixed(4))).join("　");
 }
 svg.onpointerdown=ev=>{const r=svg.getBoundingClientRect();seek(lo+(hi-lo)*((ev.clientX-r.left)*1110/r.width-109)/971)};
 const buttons=sec.querySelectorAll("button");for(const b of buttons)b.onclick=()=>seek(+b.dataset.t);
 seek(+buttons[1].dataset.t);
}
</script></html>'''
    (folder/'SIM_YS_R18.html').write_text(html,encoding='utf-8')


if __name__=='__main__':
    render(Path(sys.argv[1]))
