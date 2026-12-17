"""Self-contained intake and evidence viewer. Treat firmware text as untrusted data."""
import json

PAGE = r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SIM YS · 工程接入与系统验证</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#152f41;font:15px/1.65 system-ui,sans-serif}
header{background:#102e40;color:white;padding:24px max(4vw,16px)}
main{max-width:1200px;width:94%;margin:20px auto 60px}h1{font-size:clamp(22px,4vw,32px);margin:5px 0}
h2{font-size:19px;margin:0 0 10px}small,.meta{color:#537080;font-size:13px}
header small{color:#81ddce;letter-spacing:2px}section,details{background:white;padding:18px;border:1px solid #dce6e9;border-radius:12px;margin:13px 0}
button,select,input,textarea{color:#12384c;background:white;border:1px solid #c5d6db;border-radius:6px;font:inherit;padding:7px 11px;max-width:100%}
input,textarea{width:100%}button,select,summary{cursor:pointer;font-weight:600}
button{background:#046b66;color:white;border:0}header button{margin:8px 8px 0 0;background:#23485b}header .on{background:#86e5cf;color:#143943}
.flex{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(285px,100%),1fr));gap:12px}
.box{border:1px solid #dce6e9;border-radius:9px;padding:12px;overflow-wrap:anywhere}
code,textarea,.num{font:13px/1.55 ui-monospace,monospace;overflow-wrap:anywhere}textarea{height:300px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-bottom:1px solid #e4ecef;text-align:left;padding:7px;vertical-align:top;overflow-wrap:anywhere}th{color:#426472;font-weight:600}
.scroll{overflow:auto;max-height:480px}.ok,.bad,.tag{display:inline-block;background:#def6ec;color:#076456;border-radius:5px;padding:2px 8px;font-weight:600}
.bad{background:#fff0e7;color:#a1371d}.tag{background:#e8f1fa;color:#235d82;font-size:13px}
svg{width:100%;display:block}.hint{border-left:4px solid #efac42;padding:8px 14px;background:#fffaef}p{margin:8px 0}
@media(max-width:600px){section,details{padding:11px}td,th{padding:5px;font-size:12px}header{padding:16px}select{font-size:14px}}
</style>
<header><small>SIM YS　 /　 SYSTEM SIL　　R18.7</small><h1>工程接入与系统行为验证</h1>
<div id="projects" class="flex"></div><nav id="tabs"></nav></header>
<main id="main"></main>
<script>
const data=__DATA__, el=id=>document.getElementById(id), esc=x=>String(x??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const list=a=>a.map(esc).join(' · ')||'—',code=x=>'<code>'+esc(x)+'</code>';
const tab=(cols,rows)=>'<div class="scroll"><table><thead><tr>'+cols.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
const section=(title,html)=>'<section><h2>'+esc(title)+'</h2>'+html+'</section>';
const box=(label,body)=>'<div class="box"><small>'+esc(label)+'</small><br>'+body+'</div>';
const grid=items=>'<div class="grid">'+items.join('')+'</div>';
const role={supervise:'系统调度',decision:'状态决策',control:'功率控制',pfc:'PFC',dab:'DAB',trip:'保护入口',receive:'通信',init:'初始化',actuator:'执行器',protection:'保护相关',isr:'中断',switch:'分支',sensor:'采样',system:'系统状态',stage:'功率子状态',fault:'故障码',feed:'预充',permit:'运行许可',latched:'锁存',on_ns:'导通时间 ns',reference_v:'参考 V',pfc_enable:'PFC 使能',dab_enable:'DAB 使能',pfc_w:'PFC 功率 W',shift:'移相角 / π'};
const models={li_tppfc:'LI 1.6 kW PFC · 已有适配',buck:'Buck · 开关模型',pfc_dab:'PFC ＋ DAB · 平均模型'};
let current=0,view='scan';
function select(i){
 current=i;const p=data[i];view=p.results?'run':p.scan?'scan':'audit';
 el('projects').innerHTML='<select id="picker" onchange="select(+this.value)">'+data.map((q,j)=>'<option '+(j===i?'selected':'')+' value="'+j+'">'+esc(q.label||models[q.model]||'未识别功率级')+'</option>').join('')+'</select>';
 render();
}
function render(){
 let p=data[current];
 el('tabs').innerHTML=[['scan','01　识别源码',p.scan],['bind','02　核对接口',p.cfg],['audit','03　构建分析',p.analysis],['run','04　查看回归',p.results]].filter(x=>x[2]).map(x=>'<button class="'+(view===x[0]?'on':'')+'" onclick="view=\''+x[0]+'\';render()">'+x[1]+'</button>').join('');
 if(view==='audit')audit(p);else if(view==='scan')discovery(p.scan);else if(view==='bind')binding(p.cfg,p.scan);else runs(p);
}
function audit(p){
 const a=p.analysis,hasRun=!!p.results;
 const files=a.units.map(x=>x.file),d=a.diff;
 const fs=a.functions, tasks=a.tasks, ast=a.mode==='host';
 const warns=a.issues.map(x=>'<p class="hint">'+esc(x)+'</p>').join('');
 const title=ast?'实际 Host 构建':'编译数据库 · Host 预处理';
 let html=section(title,grid([box('解析范围',files.length+' 单元 · '+new Set(fs.map(f=>f.at)).size+' 个定义位置'),box('调度入口',tasks.length+' 项 · '+(a.incomplete?'部分解析':'语法解析完成')),box('构建宏',a.profiles?'见各编译单元':list(a.defines))])+warns+
 '<p class="meta">'+(ast?'读取本次 GCC 输出的预处理单元。':'按单元重放受支持的 -D 和 -I，未编译链接。')+' 调用与条件来自语法树。存在分支、函数指针和硬件桩时，必须结合行为记录核对。</p>'+
 '<details><summary>查看单元及预处理内容指纹</summary>'+tab(['文件','导入宏','SHA-256'],a.units.map(u=>[code(u.file),list(a.profiles?.find(x=>x.file===u.file)?.defines||a.defines),code(u.sha256)]))+'</details>');
 if(d)html+=section('与上次分析的差异','<p>新增　'+list(d.added)+'<br>移除　'+list(d.removed)+'</p>'+tab(['变化的函数','原调用','现调用','函数体'],d.changed.map(x=>[code(x.id),list(x.before),list(x.after),x.empty?'<span class="bad">空函数</span>':'已变化'])));
 if(tasks.length)html+=section('调度与调用路径',grid(tasks.map(t=>box(t.origin+(t.channel?' · 通道 '+t.channel:'')+' · '+t.at,'<b>'+esc(t.entry)+'</b>　<span class="tag">'+(t.hz?esc(Number(t.hz.toFixed(4)))+' Hz':t.role==='trip'?'异步':'频率待确认')+'</span>'+
 (t.tick_hz?'<p>首次相位 '+esc(t.phase)+' / '+esc(t.tick_hz)+' s　优先级 '+esc(t.priority)+'</p>':'')+
 '<p>'+t.paths.slice(0,4).map(x=>code(x.join(' → '))).join('<br>')+'</p>'+
 (t.empty.length?'<p class="hint">空函数　'+list(t.empty)+'<br>请核对替代路径和 Host 桩。</p>':'')+
 '<details><summary>可达函数 '+t.reachable.length+' · 未解析 '+t.unresolved.length+'</summary>'+t.paths.map(x=>code(x.join(' → '))).join('<br>')+'<p>外部或未解析　'+list(t.unresolved)+'</p></details>'))));
 let rows=[],seen=new Set();
 for(let f of fs)for(let x of f.transitions){
  let id=JSON.stringify(x);if(seen.has(id))continue;seen.add(id);
  let known=hasRun&&x.source_id!=null&&x.target_id!=null&&p.names[x.source_id]!==undefined&&p.names[x.target_id]!==undefined;
  let hits=known?Object.values(p.results).filter(r=>r.states.some((v,i)=>i&&v===x.target_id&&r.states[i-1]===x.source_id)).length:0;
  rows.push([code(x.source+' → '+x.target),code(x.condition||'无局部条件'),code(f.name)+'<br>'+esc(x.at)+'<br>'+esc(x.kind),!known?'待核对':hits?'<span class="ok">'+hits+' 案</span>':'未观察']);
 }
 html+=section('状态转移候选 · '+rows.length+' 条','<p class="meta">* 表示未限定来源。只列局部条件，早退、间接转换、跨函数复位仍须沿调用链核对。按状态码对照轨迹，命中仅表示出现同一对编号，不能证明具体分支执行。</p>'+tab(['来源 → 目标','局部条件','位置与形式','轨迹对照'],rows));
 html+=section('信号读写与调用实参','<input id="filter186" oninput="signals(this.value)" placeholder="输入 ADC、PWM、gate、fault、总线变量或函数名"><div id="signals"></div><p class="meta">只列候选依赖。call 指实参，序号从 0 开始。guard 指条件控制，无法凭同名变量断定跨函数数据流。</p>');
 html+=section('待确认项',a.questions.map(q=>'<p>• '+esc(q)+'</p>').join(''));
 if(a.proposals&&Object.keys(a.proposals).length)html+=section('按状态停留时间生成的故障测试草案','<p>以下激励尚未运行。请审核输入滤波、锁存与复归规则，在 cases.json 中独立填写期望路径。</p>'+tab(['基准用例','注入阶段','上升 / 撤销 ns','拟检查'],Object.values(a.proposals).map(x=>[esc(x.base),esc(x.phase),list(x.inputs.map(y=>y[0])),code(JSON.stringify(x.responses))])));
 el('main').innerHTML=html;signals('');
}
function signals(q){
 let rows=[],seen=new Set();
 for(let f of data[current].analysis.functions)for(let x of f.links){
  let s=f.name+' '+JSON.stringify(x);if(seen.has(s)||!s.toLowerCase().includes(q.toLowerCase()))continue;
  seen.add(s);rows.push([code(x.source),esc(x.op),code(x.target),code(f.name)+'<br>'+esc(x.at)]);
 }
 el('signals').innerHTML='<p>'+rows.length+' 条依赖，最多显示 120 行</p>'+tab(['输入或判据','关系','目标','位置'],rows.slice(0,120));
}
function discovery(s){
 let keys=s.functions.filter(f=>f.roles.some(r=>['supervise','decision','control','pfc','dab','trip','receive'].includes(r)));
 let issue=[...s.issues,...(data[current].cfg?.review||[]),...(s.missing?.length?['待绑定或确认　'+s.missing.join(' / ')]:[])];
 let intake=data[current].intake,diagnosis='';
 if(intake){
  diagnosis=section('接入结论 · '+intake.status,
   '<p>当前阶段　'+esc(intake.stage)+'　问题 '+intake.issues.length+' 项。以下内容与 intake_status.json 来自同一份诊断数据。</p>'+tab(['编号','阶段 / 证据','位置','影响','最小修正动作'],intake.issues.map(x=>{let loc=x.location.path||'配置';if(x.location.line)loc+=':'+x.location.line;if(x.location.field)loc+=' · '+x.location.field;return [code(x.id),esc(x.stage)+'<br><span class="tag">'+esc(x.evidence)+'</span>',code(loc)+'<br>'+esc(x.summary),esc(x.impact),esc(x.action)]}))+
   '<p class="meta">'+intake.limits.map(esc).join('　')+'</p>');
 }
 el('main').innerHTML=diagnosis+section('扫描摘要',grid([box('建议模型',esc(models[s.guess]||'待确认')),box('编译数据库',code(s.database||'未指定')),box('候选范围',s.sources.length+' 个源文件　'+s.headers.length+' 个头文件　'+s.functions.length+' 个函数')])+
 '<p class="hint">'+esc(issue.join('　'))+' 静态调用可能受条件编译、函数指针和宏影响。请先核对调用者与输入输出，再选择任务入口。有匹配模型时，可从 init 生成的接入页核对接口。</p>')+
 section('优先核对的任务与状态机',!keys.length?'请在下方查询工程自定义命名。':grid(keys.map(f=>box(f.roles.map(x=>role[x]).join(' / '),'<b>'+esc(f.name)+'</b> '+(f.local?' · static':'')+'<br>'+code(f.file+':'+f.line)+'<br>调用者　'+list(f.callers)+'<br>内部调用　'+list(f.calls)+(f.cases.length?'<br>分支　'+list(f.cases):'')))))+
 section('构建目标与时间基准',s.builds.map(b=>'<p>'+esc(b.tool)+'　'+code(b.path)+'　'+list(b.targets)+'</p>').join('')+tab(['宏候选','源码值','位置'],s.cycles.map(c=>[code(c.key),code(c.value),code(c.file+':'+c.line)]))+
 '<details><summary>编译单元与导入选项</summary>'+tab(['文件','-D','-I','待核对'],s.sources.map(f=>{let u=s.units.find(a=>a.file===f)||{};return [code(f),list(u.defines||[]),list(u.include_dirs||[]),list(u.ignored||[])]}))+'</details>')+
 section('搜索函数、调用方、状态写入或 case','<input id="query" placeholder="例如 system、gate、PRECHARGE、adc 或文件名" oninput="findFns(this.value)"><div id="funcs"></div>')+
 section('状态与故障枚举',tab(['位置','源码成员'],s.enums.map(e=>[code(e.file+':'+e.line),list(e.members)])));
 findFns('');
}
function findFns(q){
 let fs=data[current].scan.functions.filter(f=>JSON.stringify(f).toLowerCase().includes(q.toLowerCase()));
 el('funcs').innerHTML='<p>'+fs.length+' 个匹配，最多显示 150 行</p>'+tab(['函数 / 位置','调用者与内部调用','判据与写入'],fs.slice(0,150).map(f=>[code(f.returns+' '+f.name+'('+f.args.join(', ')+')')+'<br>'+esc(f.file+':'+f.line),list(f.callers)+'<br>↳ '+list(f.calls),list([...f.selectors,...f.cases,...f.writes,...f.state_changes.map(x=>x.join(' ← '))])]));
}
function binding(c,s){
 if(c.model==='li_tppfc'){
 el('main').innerHTML=section('匹配到已注册的 LI 固件',grid([box('系统任务 · 200 Hz',code('state_task_200hz → System_Stats_Step → system_stats_decide_next')),box('功率控制 · 60 kHz',code('pfc_ctrl_func')),box('Host 构建',code('li_1k6_tppfc/build.sh · LI_SYSTEM_SIL=1'))])+'<p>此预设复用固件专用 BSP、测量换算与断言。适配代码和编译清单由仓库维护。</p>');return;}
 if(!c.model){el('main').innerHTML=section('还需要确认功率级','若匹配已有电路，请用 init 加 --model buck 或 --model pfc_dab，输出到新目录。其他拓扑需新增模型与端口。');return;}
 if(!c.bindings){
  el('main').innerHTML=section(c.context_adapter?'上下文与虚拟 HAL':'工程配置','<pre style="white-space:pre-wrap">'+esc(JSON.stringify(c,null,2))+'</pre>');return;
 }
 let b=c.bindings,ks=Object.keys(b);
 let rows=ks.map((k,i)=>{
 let arr=Array.isArray(b[k]),cand=arr?s.functions.filter(f=>!f.local).map(f=>f.name):s.choices[k];
 return [esc(role[k]||k)+'<br>'+code(k),'<input id="v'+i+'" list="l'+i+'" value="'+esc(arr?b[k][0]:b[k])+'" oninput="sync()"><datalist id="l'+i+'">'+cand.map(o=>'<option value="'+esc(o)+'"></option>').join('')+'</datalist>',arr?'<input id="a'+i+'" value="'+esc(b[k][1].join(','))+'" oninput="sync()">':'变量或无参 getter'];});
 el('main').innerHTML=section('接口映射 · '+models[c.model],'<p class="hint">建议值只来自名称与声明。逐项核对原型、时间单位、测量比例、使能极性和复归策略。参数按实际函数顺序填写。</p>'+tab(['角色','函数名或读取表达式','实参，用英文逗号分隔'],rows)+'<p>时间可用 ns、us、time_s。电气信号按模型选择 bus_v、output_v、vac_rms、current_a。命令与保护可用 request、reset、pin 或 reason。</p>')+
 section('保存接入配置','<p>先改上方映射，再修改下方 JSON。手动修正 headers、sources、defines、periods_ns 和 review。下载后替换接入目录中的 project.json。场景与预期另存于 cases.json。</p><textarea id="cfg" spellcheck="false"></textarea><button onclick="download()">下载 project.json</button> <span id="msg"></span>');
 el('cfg').value=JSON.stringify(c,null,2);
}
function sync(){
 let c=data[current].cfg;
 try{let d=JSON.parse(el('cfg').value);
 Object.keys(c.bindings).forEach((k,i)=>{let v=el('v'+i).value.trim(),a=el('a'+i);d.bindings[k]=a?[v,a.value.trim()?a.value.split(',').map(x=>x.trim()):[]]:v});
 el('cfg').value=JSON.stringify(d,null,2);el('msg').textContent='';}catch(e){el('msg').textContent='请先修正 JSON 格式';}
}
function download(){
 try{let d=JSON.parse(el('cfg').value),a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(d,null,2)],{type:'application/json'}));a.download='project.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}
 catch(e){el('msg').textContent='请先修正 JSON 格式';}
}
function eventTable(rows){
 const cols=['ns','event','system','request','reset','pin','fault','latched','pfc_cmd','dab_cmd','pfc_gate','dab_gate','permit','gate','bus_v','output_v'];
 const keys=cols.filter(k=>rows.some(x=>k in x));
 return tab(keys,rows.map(x=>keys.map(k=>esc(x[k]??'—'))));
}
function runs(p){
 let cs=Object.entries(p.results),n=cs.filter(([k,r])=>r.status==='PASS').length;
 const b=p.build,first=cs.find(([,r])=>r.status!=='PASS')||cs[0];
 let head=b?grid([box('固件与源码指纹',code(b.firmware)+'<br>'+code(b.source_sha256)),box('Host 构建目标',code(b.target)+'<br>'+esc(b.compiler)+'<br>'+list(b.defines)),box('未验证项','UNKNOWN · 实际 ADC 相位、PWM 装载延迟、独立硬件锁存与板级保护时延')]):'';
 el('main').innerHTML=head+section(models[p.model]+'　'+n+' / '+cs.length+' 通过','<p>当前 Host 构建下的场景结果。'+(p.model==='li_tppfc'?'LI 使用原生稀疏窗口记录，enable 表示软件使能。':'下列转移覆盖仅针对配置声明的状态图，波形为抽样显示。')+'</p>'+
 (p.missed.length?'<p>尚未覆盖　'+list(p.missed.map(a=>a.join(' → ')))+'</p>':'')+
 '<select id="case" onchange="detail(this.value)">'+cs.map(([k,r])=>'<option value="'+esc(k)+'">'+esc(r.status+'　'+r.title+'　'+k)+'</option>').join('')+'</select>')+'<div id="detail"></div>';
 el('case').value=first[0];detail(first[0]);
}
function plot(w,col,title,color){
 let max=w.reduce((a,x)=>Math.max(a,x[col]),1),end=w[w.length-1][0]||1,points=[],last;
 for(let row of w){let x=(row[0]/end*610+44).toFixed(2),y=(138-row[col]/max*116).toFixed(2);
 if(col<4&&last!==undefined)points.push(x+','+last);points.push(x+','+y);last=y;}
 return box(title,'<svg viewBox="0 0 670 166"><path d="M44 22H654M44 80H654M44 138H654" stroke="#d0dcdf"/><polyline points="'+points.join(' ')+'" stroke="'+color+'" stroke-width="2" fill="none"/><g fill="#4e6570" font-size="14"><text x="2" y="26">'+max.toFixed(1)+'</text><text x="5" y="139">0</text><text x="44" y="159">0 ms</text><text x="654" text-anchor="end" y="159">'+end.toFixed(2)+' ms</text></g></svg>');
}
function detail(k){
 let p=data[current],r=p.results[k],w=r.wave;
 let html='<span class="'+(r.status==='PASS'?'ok':'bad')+'">'+esc(r.status)+'</span>　'+esc(r.title)+'<p>'+list(r.states.map(x=>x+' '+(p.names[x]||'')))+'</p>';
 const d=r.first_deviation;
 if(d)html+='<p class="hint">首次偏差 · trace.csv 第 '+esc(d.csv_line)+' 行　'+esc(d.reason)+'</p>'+eventTable(d.rows);
 if(r.errors.length)html+='<p class="hint">'+esc(JSON.stringify(r.errors))+'</p>';
 if(r.event_evidence?.length)html+='<h3>风险与事件证据</h3><p class="meta">逐次检查事件本行。列出首个违规样本，全部通过时展示首次命中。替代路径与反证条件由用例提供，需另行核实。</p>'+tab(['风险 / 规则','结果 / 次数','事件与原始行','预期 / 实测','替代路径 / 反证条件'],r.event_evidence.map(x=>[code(x.risk)+'<br>'+esc(x.id),esc(x.status)+' · '+x.count+' 次，违规 '+x.violations+' 次',esc(x.event)+'<br>'+(x.sample?esc(x.sample.ns)+' ns<br>trace.csv #'+esc(x.sample.csv_line):'未观测'),code(JSON.stringify(x.expect))+'<br>'+code(JSON.stringify(x.sample?.actual||{})),esc(x.alternative)+'<br>'+esc(x.falsifier)]));
 if(w.length)html+=grid([plot(w,4,'母线 / V','#087b71'),w[0][5]===null?'':plot(w,5,'输出 / V','#276bba'),plot(w,1,'系统状态码','#6d55a6'),plot(w,3,'门控 / 使能','#c36427')].filter(Boolean));
 const protection=r.events?.length?section('故障与恢复时间轴',eventTable(r.events)+'<p>'+esc(r.protection)+'</p>'):'';
 const schedule=r.schedule?section('任务时基与生效顺序',esc(r.order)+tab(['任务','首次 ns','周期 ns','调度次数','实际收帧'],Object.entries(r.schedule).map(([k,v])=>[esc(k),v.first_ns,v.period_ns,v.calls,v.delivered??'—']))):'';
 el('detail').innerHTML=section('实测路径与波形',html)+protection+schedule+section('关键变化记录',tab(['ms','事件','系统','子状态','故障','锁存','门控','母线 V','输出 V'],r.transitions.map(t=>[t[0],esc(t[6]),esc(t[1]+' '+(p.names[t[1]]||'')),t[7]??'—',t[2],t[8]??'—',t[3],t[4],t[5]??'—'])))+section('执行计数与对照结果',code(JSON.stringify({stats:r.stats,comparison:r.comparison,trace_sha256:r.trace_sha256})));
}
select(0);
</script></html>"""


def results(path, projects):
    payload = json.dumps(projects,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    path.write_text(PAGE.replace('__DATA__',payload),encoding='utf8')


def intake(path,s,cfg,status=None,analysis=None):
    payload = dict(model=cfg.get('model'),scan=s,cfg=cfg)
    if status is not None:
        payload['intake'] = status
    if analysis is not None:
        payload['analysis'] = analysis
    results(path,[payload])
