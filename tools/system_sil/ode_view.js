const el=id=>document.getElementById(id), plot=el("plot");
const end=rows[rows.length-1][0], esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const labels=cfg.states||{};
const llc=cfg.case.plant==='llc', volt=llc?'Cr 电压':'Vds';
const extent=(i,lo,hi)=>rows.reduce(([a,b],r)=>[Math.min(a,Math.floor(r[i])),Math.max(b,Math.ceil(r[i]))],[lo,hi]);
const lanes=[['电感 A',1,...extent(1,-0.2,llc?1:3.2),'#037d70'],[volt+' V',2,...extent(2,0,1),'#2369a5'],
 ['检测 A',3,...extent(3,-0.2,4),'#ac6b15'],['门控',4,0,1,'#037d70'],['锁存',6,0,1,'#be4538']];
const first=t=>{let i=0,j=rows.length;while(i<j){const m=(i+j)>>1;if(rows[m][0]<=t)i=m+1;else j=m}return Math.max(0,i-1)};
let left=0,right=end;
function seek(t){
 const r=rows[first(t)], point=Math.max(left,r[0]);
 el("line").setAttribute("transform","translate("+(115+930*(point-left)/(right-left))+" 0)");
 el("read").textContent=r[0].toFixed(5)+" ns　"+(labels[r[7]]??r[7])+"　电感 "+r[1].toFixed(4)+" A　"+volt+" "+r[2].toFixed(4)+" V　比较器输入 "+r[3].toFixed(4)+" A　门控 "+r[4]+"　锁存 "+r[6]+"　许可 "+r[8];
}
function draw(center,radius){
 left=center<0?0:Math.max(0,center-radius);
 right=center<0?end:Math.min(end,center+radius);
 const span=right-left, x=t=>115+930*(t-left)/span;
 const set=rows.slice(Math.max(0,first(left)-1),first(right)+2);
 let s='<defs><clipPath id="area"><rect x="115" width="930" height="490"/></clipPath></defs>';
 for(let k=0;k<=6;k++){
  const t=left+k*span/6;
  s+='<path stroke="#d6e2e7" stroke-dasharray="3 3" d="M'+x(t)+' 10V480"/><text text-anchor="middle" x="'+x(t)+'" y="505">'+(span>4000?t/1000:t).toFixed(2)+'</text>';
 }
 s+='<text x="4" y="505">'+(span>4000?'时间 µs':'时间 ns')+'</text><text x="4" y="39">用户状态</text>';
 const colors=['#61768b','#087867','#b44437','#7561a6','#33759d'];
 let from=left,st=rows[first(left)][7];
 for(const r of [...set,[right,0,0,0,0,0,0,null]]){
  if(r[0]<left||r[7]===st)continue;
  const stop=Math.min(right,r[0]),w=x(stop)-x(from);
  if(w>0){
   s+='<rect x="'+x(from)+'" width="'+w+'" y="14" height="40" fill="'+colors[Math.abs(st)%5]+'"/>';
   if(w>65)s+='<text fill="white" x="'+(x(from)+w/2)+'" y="40" text-anchor="middle">'+esc(labels[st]??st)+'</text>';
  }
  from=stop;st=r[7];if(stop>=right)break;
 }
 lanes.forEach(([name,k,lo,hi,col],j)=>{
  const y=v=>141+82*j-(v-lo)*58/(hi-lo);
  s+='<text x="4" y="'+(118+82*j)+'" fill="'+col+'">'+name+'</text><path d="M115 '+y(lo)+'H1045" stroke="#d9e4e9"/>';
  for(const v of [lo,hi])s+='<text x="108" text-anchor="end" y="'+(y(v)+4)+'">'+v+'</text>';
  let d='';
  for(const r of set){
    const a=x(r[0]).toFixed(3),b=y(r[k]).toFixed(3);
    d+=!d?'M'+a+' '+b:k>=4?'H'+a+'V'+b:'L'+a+' '+b;
  }
  s+='<path clip-path="url(#area)" fill="none" stroke-width="2" stroke="'+col+'" d="'+d+'"/>';
  if(k===1&&cfg.case.plant==='pfc_crest'){
   let ref='M'+x(set[0][0])+' '+y(set[0][9]);
   for(const r of set)ref+='H'+x(r[0])+'V'+y(r[9]);
   s+='<path clip-path="url(#area)" stroke="#bd4837" fill="none" stroke-dasharray="6 4" d="'+ref+'"/>';
  }else if((k===1&&!llc)||k===3)s+='<path stroke="#bd4837" stroke-dasharray="6 4" d="M115 '+y(k===1?cfg.case.peak_a:3.4)+'H1045"/>';
 });
 plot.innerHTML=s+'<path id="line" d="M0 8V482" stroke="#b44231" stroke-width="1.5"/>';
 seek(center<0?0:center);
}
plot.onpointerdown=e=>{
 const r=plot.getBoundingClientRect();
 seek(left+Math.min(1,Math.max(0,((e.clientX-r.left)*1080/r.width-115)/930))*(right-left));
};
for(const b of document.querySelectorAll('[data-at]'))b.onclick=()=>{
 draw(+b.dataset.at,+b.dataset.width);
 if(b.closest("td"))el('scope').scrollIntoView({block:'start'});
};
if(el('plant'))el('plant').onchange=()=>{el('vin').value=el('plant').selectedOptions[0].dataset.nom};
if(el('export'))el('export').onclick=()=>{
 const copy=JSON.parse(JSON.stringify(cfg));
 for(const input of document.querySelectorAll("input[data-key]")){
  const k=input.dataset.key,v=input.value.trim();
  const target=k in copy.bindings?copy.bindings:copy;
  target[k]=Array.isArray(target[k])?v.split(",").map(x=>x.trim()).filter(Boolean):v;
 }
 try{
  const plant=el('plant'),input=Number(el('vin').value),range=plant.selectedOptions[0].dataset;
  if(!(input>=Number(range.lo)&&input<=Number(range.hi)))throw Error('输入电压超出当前模型范围');
  if(plant.value==='pfc_crest'&&copy.case.end_ns>2000000)throw Error('波峰段最长 2 ms');
  copy.case.plant=plant.value;copy.case.vin=input;copy.case.engine=el('engine').value;
  if(copy.case.engine==='fast'&&copy.case.noise_a>0&&copy.case.half_width_ns>35)throw Error('快速模式下扰动半宽最大 35 ns');
  const period=Number(el('period').value);
  if(!Number.isSafeInteger(period)||period<1||period>copy.case.end_ns)throw Error('请设置有效的任务周期');
  copy.case.task_ns=period;
  copy.states=JSON.parse(el('states').value);
  copy.checks=JSON.parse(el('checks').value);
  if(!copy.states||typeof copy.states!=='object'||Array.isArray(copy.states))throw Error('状态名称需要 JSON 对象');
  if(!Array.isArray(copy.checks)||copy.checks.some(([t,v])=>!Number.isSafeInteger(t)||t<0||t%period||t>copy.case.end_ns||
   !v||typeof v!=='object'||Array.isArray(v)))throw Error('请检查任务时刻与检查点格式');
 }catch(e){el('message').textContent=e.message;return}
 el('message').textContent='已生成配置，请在本机重新运行';
 const a=document.createElement('a'),u=URL.createObjectURL(new Blob([JSON.stringify(copy,null,2)],{type:"application/json"}));
 a.href=u;a.download='profile.json';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);
};
draw(-1,0);
