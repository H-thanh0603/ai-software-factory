(function(){
'use strict';
const {STAGES,scenarios,text,getState}=FactorySim, $=id=>document.getElementById(id);
let key='smooth',view=3,index=0,selected=0,playing=false,timer=null;
const icons={issue:'M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8 M8 16h6',cube:'M12 2l9 5v10l-9 5-9-5V7z M3 7l9 5 9-5 M12 12v10',eye:'M2 12s4-6 10-6 10 6 10 6-4 6-10 6S2 12 2 12z M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',shield:'M12 2l8 4v6c0 5-8 10-8 10S4 17 4 12V6z M8 12l3 3 5-6',branch:'M7 5v14m0-6c0-6 10-1 10-8 M5 3h4v4H5z M5 17h4v4H5z M15 3h4v4h-4z',box:'M3 5l9-3 9 3v14l-9 3-9-3z M3 5l9 3 9-3 M12 8v14 M8 4l9 3'};
const svgStart='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 740 335" role="group" aria-label="Sơ đồ các trạm"><defs><marker id="arrow-idle" viewBox="0 0 8 8" refX="6.5" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0l8 4-8 4z" fill="#617f9e"/></marker><marker id="arrow-hot" viewBox="0 0 8 8" refX="6.5" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0l8 4-8 4z" fill="#67ddff"/></marker></defs>';
const line=(d,i,s)=>{const on=s.states[i]==='pass'&&!['wait','skip'].includes(s.states[i+1]);const dead=s.states[i]==='block'||s.states[i+1]==='skip';return '<path class="edge '+(on?'on':'')+(dead?' dead':'')+'" d="'+d+'" marker-end="url(#arrow-'+(on?'hot':'idle')+')"/>'};
const icon=(name,x,y)=>'<svg x="'+x+'" y="'+y+'" width="24" height="24" viewBox="0 0 24 24" class="node-icon" aria-hidden="true"><path d="'+icons[name]+'"/></svg>';
const formatTime=t=>'00:'+String(t).padStart(2,'0');
const a11y=(i,s)=>'class="node" role="button" tabindex="0" aria-label="'+STAGES[i].name+' · '+text[s.states[i]]+'" aria-pressed="'+(selected===i)+'" data-node="'+i+'" data-state="'+s.states[i]+'"';
function flat(s){
 const pos=[[126,89],[370,89],[614,89],[614,254],[370,254],[126,254]], ds=['M210 89H281','M454 89H525','M614 131V205','M530 254H459','M286 254H215'];
 let c=svgStart+ds.map((d,i)=>line(d,i,s)).join('');
 pos.forEach(([x,y],i)=>{
  const t=STAGES[i],state=s.states[i];
  c+='<g '+a11y(i,s)+'><rect class="frame" x="'+(x-84)+'" y="'+(y-42)+'" width="168" height="84" rx="9"/>'+
   icon(t.icon,x-70,y-27)+'<text class="num" x="'+(x+67)+'" y="'+(y-22)+'" text-anchor="end">0'+(i+1)+'</text>'+
   '<text class="main-text" x="'+(x-70)+'" y="'+(y+8)+'">'+t.name+'</text><text class="sub-text" x="'+(x-70)+'" y="'+(y+30)+'">'+text[state]+'</text>'+
   (state==='running'?'<circle class="pulse" cx="'+(x+63)+'" cy="'+(y+25)+'" r="4"/>':'')+'</g>';
 });
 return c+'</svg>';
}
function iso(s){
 const pts=[[0,0],[178,0],[356,0],[356,163],[178,163],[0,163]];
 const pr=(x,y,z=0)=>[266+0.91*x-0.89*y,90+0.335*x+0.335*y-z];
 const xy=(x)=>x.map(n=>n.toFixed(1)).join(',');
 const polygon=(p,style)=>'<polygon points="'+p.map(xy).join(' ')+'" '+style+'/>';
 let c=svgStart;
 for(let x=-60;x<=420;x+=30)c+='<path d="M'+xy(pr(x,-70))+'L'+xy(pr(x,230))+'" stroke="#28425e" stroke-width="1" opacity=".64"/>';
 for(let y=-65;y<=230;y+=30)c+='<path d="M'+xy(pr(-65,y))+'L'+xy(pr(424,y))+'" stroke="#28425e" stroke-width="1" opacity=".64"/>';
 pts.slice(0,-1).forEach(([x,y],i)=>{
  const [u,v]=pts[i+1],dx=Math.sign(u-x),dy=Math.sign(v-y);
  c+=line('M'+xy(pr(x+49*dx,y+49*dy))+'L'+xy(pr(u-56*dx,v-56*dy)),i,s);
 });
 pts.map((p,i)=>[...p,i]).sort((a,b)=>a[0]+a[1]-b[0]-b[1]).forEach(([x,y,i])=>{
  const t=STAGES[i],state=s.states[i],p=pr(x,y),height=state==='running'?43:32;
  const corners=(r,z)=>[pr(x-r,y-r,z),pr(x+r,y-r,z),pr(x+r,y+r,z),pr(x-r,y+r,z)];
  const floor=corners(49,0), top=corners(36,height), bottom=corners(36,0);
  c+='<g '+a11y(i,s)+'>'+polygon(floor,'class="frame" opacity=".62"')+
     polygon([top[1],top[2],bottom[2],bottom[1]],'class="frame" style="fill:#162437"')+
     polygon([top[2],top[3],bottom[3],bottom[2]],'class="frame" style="fill:#101d2e"')+
     polygon(top,'class="frame"')+ icon(t.icon,p[0]-12,p[1]-height-13)+
     '<rect class="label-back" x="'+(p[0]-60)+'" y="'+(p[1]+27)+'" width="120" height="37" rx="5"/>'+
     '<text class="main-text" style="font-size:14px" x="'+p[0]+'" y="'+(p[1]+43)+'" text-anchor="middle">'+t.name+'</text>'+
     '<text class="sub-text" style="font-size:11px" x="'+p[0]+'" y="'+(p[1]+57)+'" text-anchor="middle">'+text[state]+'</text>'+
     (state==='running'?'<circle class="pulse" cx="'+(p[0]+43)+'" cy="'+(p[1]+13)+'" r="4"/>':'')+'</g>';
 });
 return c+'</svg>';
}
function render(){
 const s=getState(key,index),st=s.states[selected],active=s.last[selected],row=STAGES[selected];
 $('scenario-info').textContent=s.scenario.desc;
 $('run-status').dataset.tone=s.run;
 $('run-status').innerHTML='<span class="tiny">TRẠNG THÁI LƯỢT CHẠY</span><b>'+({wait:'Sẵn sàng mô phỏng',running:'Đang mô phỏng',block:'Dừng do điều kiện gác cổng',pass:'Chờ người duyệt'}[s.run])+'</b>';
 $('mPassed').textContent=s.passed+' / '+STAGES.length;
 $('mAgents').textContent=s.agents+' / 2';
 $('mTime').textContent=formatTime(s.current?.t||0);
 $('map').innerHTML=view===3?iso(s):flat(s);
 $('board-caption').textContent=view===3?'3D ISOMETRIC · BẤM ĐỂ XEM TRẠM':'SƠ ĐỒ 2D · BẤM ĐỂ XEM TRẠM';
 $('view2').setAttribute('aria-pressed',String(view===2));$('view3').setAttribute('aria-pressed',String(view===3));
 $('position').textContent='TRẠM 0'+(selected+1)+'/0'+STAGES.length;
 $('inspection').innerHTML='<div><div class="eyebrow">'+row.code+'</div><h3>'+row.name+'</h3></div>'+
  '<div class="stage-status '+st+'"><i class="status-dot '+st+'"></i>'+text[st]+'</div>'+
  '<div class="sections"><div><b>Điều kiện để đi tiếp</b><p>'+row.gate+'</p></div><div><b>'+ (active?active.title:'Quan sát trong kịch bản')+'</b><p>'+
  (active?active.note:st==='skip'?'Không chạy vì một trạm trước đã chặn luồng.':'Chưa có sự kiện ở trạm này. Chạy mô phỏng hoặc chọn bước khác.')+
  '</p><div class="evidence">'+(active?active.evidence:'Dự kiến: '+row.artifact)+'</div></div></div>';
 $('scrub').max=s.scenario.events.length;$('scrub').value=s.step;$('seek-label').textContent='Bước '+s.step+'/'+s.scenario.events.length;
 $('scrub').setAttribute('aria-valuetext',$('seek-label').textContent);
 $('play').textContent=playing?'Ⅱ Tạm dừng':s.finish?'↻ Chạy lại':'▶ Chạy';
 $('back').disabled=!s.step;$('next').disabled=s.finish;
 $('log-count').textContent=s.rows.length+' SỰ KIỆN';
 $('entries').innerHTML=s.rows.length?s.rows.map((e,i)=>'<button class="entry '+(i+1===index?'current':'')+'" data-jump="'+(i+1)+'"><time>'+formatTime(e.t)+'</time><i class="status-dot '+e.status+'"></i><strong>'+STAGES[e.i].name+'</strong><span>'+e.title+'</span></button>').join(''):'<p class="empty">Chưa có sự kiện. Chọn “Chạy” hoặc bấm “Bước tiếp”.</p>';
 if(playing)$('entries').scrollTop=$('entries').scrollHeight;
}
function pause(){playing=false;clearTimeout(timer);}
function move(i){const s=getState(key,i);index=s.step;selected=s.current?.i||0;if(s.finish)pause();render()}
function tick(){clearTimeout(timer);if(playing)timer=setTimeout(()=>{move(index+1);tick()},1050/Number($('speed').value));}
$('play').addEventListener('click',()=>{if(playing){pause();render();return}if(getState(key,index).finish)move(0);playing=true;move(index+1);tick()});
$('back').addEventListener('click',()=>{pause();move(index-1)});$('next').addEventListener('click',()=>{pause();move(index+1)});
$('reset').addEventListener('click',()=>{pause();move(0)});$('speed').addEventListener('change',tick);
$('scenario').addEventListener('change',e=>{if(!scenarios[e.currentTarget.value])return;key=e.currentTarget.value;pause();move(0)});
$('scrub').addEventListener('input',e=>{pause();move(Number(e.currentTarget.value))});
$('view2').addEventListener('click',()=>{view=2;render()});$('view3').addEventListener('click',()=>{view=3;render()});
function selectNode(e){const n=e.target.closest('[data-node]');if(!n)return;if(e.type==='keydown'&&![' ','Enter'].includes(e.key))return;e.preventDefault();selected=Number(n.dataset.node);if(playing)pause();render();if(e.type==='keydown')$('map').querySelector('[data-node="'+selected+'"]')?.focus();}
$('map').addEventListener('click',selectNode);$('map').addEventListener('keydown',selectNode);
$('entries').addEventListener('click',e=>{const n=e.target.closest('[data-jump]');if(n){pause();move(Number(n.dataset.jump))}});
document.addEventListener('visibilitychange',()=>{if(document.hidden&&playing){pause();render()}});
render();
})();
