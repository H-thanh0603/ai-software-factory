(function(){
'use strict';
const api=FactoryReceipts, $=id=>document.getElementById(id);
const files=$('receipt-files'),load=$('receipt-load'),clear=$('receipt-clear'),source=$('receipt-source'),
      status=$('receipt-status'),results=$('receipt-list'),count=$('receipt-count');
const words={run:'Lượt chạy',incident:'Sự cố',deploy:'Triển khai',rollback:'Khôi phục',
 accepted:'Chấp nhận',rejected:'Từ chối',blocked:'Bị chặn',recovered:'Đã phục hồi',
 escalated:'Cần xử lý thêm',unresolved:'Chưa giải quyết',succeeded:'Thành công',failed:'Thất bại',
 cancelled:'Đã hủy',staging:'Staging',production:'Production',none:'Không',occurred:'Có',unknown:'Không rõ',
 started:'Bắt đầu',finished:'Kết thúc',not_started:'Chưa chạy',smoke_passed_local:'Smoke local đạt',
 live:'Live',mock:'Mô phỏng',plan:'Kế hoạch'};
let records=[],busy=false;
function node(tag,body,cls){
 const el=document.createElement(tag);
 if(cls)el.className=cls;
 if(body!==undefined)el.textContent=body;
 return el;
}
function say(text,bad=false){status.textContent=text;status.dataset.tone=bad?'bad':'normal';}
function format(value){return value===null||value===undefined?'Chưa ghi':value;}
function facts(container,rows){
 const list=node('dl',undefined,'receipt-facts');
 for(const [key,value] of rows){
  if(value===undefined)continue;
  const item=node('div');
  item.append(node('dt',key),node('dd',format(value)));
  list.append(item);
 }
 container.append(list);
}
function card(r){
 const d=r.data,isEvent=r.type==='event';
 const article=node('article',undefined,'receipt-card'), header=node('div',undefined,'receipt-heading');
 const title=isEvent?words[d.domain]+' · '+words[d.phase]:'Smoke kiểm phí vận chuyển';
 const conclusion=isEvent?(words[d.outcome]||'Chưa có kết quả'):words[d.stage];
 header.append(node('h3',title),node('span',conclusion,'stage-status'));
 article.append(header);
 if(isEvent){
  facts(article,[['Thời điểm (UTC)',r.when],['Môi trường',words[d.environment]],
                 ['Có người can thiệp',words[d.intervention]],['Commit Git',d.revision]]);
  const details=node('details');
  details.append(node('summary','Mã đối soát'));
  facts(details,[['Sự kiện',d.event_id],['Dự án',d.project_id],['Đối tượng',d.subject_id],['Lần triển khai liên quan',d.deployment_id]]);
  article.append(details);
 }else{
  const yes=x=>x?'Có':'Không';
  facts(article,[['Chế độ',words[d.mode]],['Ca đã chạy / yêu cầu',d.cases_executed===null?'Chưa ghi':d.cases_executed+' / '+d.cases_expected],
                 ['Lượt provider đã giữ / tối đa',d.provider_calls_reserved===null?'Chưa ghi':d.provider_calls_reserved+' / '+d.provider_calls_max],
                 ['Chi phí USD',d.provider_cost_usd===null?'Chưa đối soát':d.provider_cost_usd],
                 ['Đã push / merge / deploy',[d.pushed,d.merged,d.deployed].map(yes).join(' / ')],
                 ['Commit ứng viên',d.candidate_head],['Commit mã Factory',d.source_revision]]);
 }
 return article;
}
function render(){
 const shown=records.filter(r=>r.kind===source.value).sort((a,b)=>(b.when||'').localeCompare(a.when||''));
 results.replaceChildren(...(shown.length?shown.map(card):[node('p','Chưa có biên nhận thuộc nguồn này.','empty')]));
 count.textContent=shown.length+' BIÊN NHẬN';
 clear.disabled=busy||!records.length;
 load.disabled=busy||!files.files.length;
}
files.addEventListener('change',render);
source.addEventListener('change',render);
clear.addEventListener('click',()=>{
 records=[];files.value='';source.value='fixture';say('Đã xóa biên nhận khỏi phiên xem này.');render();
});
load.addEventListener('click',async()=>{
 const selected=[...files.files];
 if(!selected.length||busy)return;
 if(selected.length>api.MAX_FILES){say('Chỉ nạp tối đa 40 tệp một lượt.',true);return;}
 busy=true;files.disabled=true;say('Đang đọc tệp đã chọn…');render();
 let index=0;
 try{
  const batch=[];
  for(const file of selected){
   index++;
   if(file.size>api.MAX_BYTES)throw new api.ReceiptError('Tệp vượt giới hạn 8 KiB.');
   let raw;
   try{raw=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());}
   catch(_){throw new api.ReceiptError('Không đọc được tệp UTF-8.');}
   batch.push(api.parseReceipt(raw));
  }
  index=0;
  const next=api.mergeReceipts(records,batch), added=next.length-records.length;
  records=next;files.value='';source.value=batch[0].kind;
  say(added?'Đã nạp '+added+' biên nhận vào phiên này. Dùng bộ lọc để xem từng nguồn.':'Các biên nhận này đã được nạp.');
 }catch(err){
  say((index?'Tệp số '+index+': ':'')+(err instanceof api.ReceiptError?err.message:'Không đọc được biên nhận.')+
      ' Chưa nạp thêm dữ liệu.',true);
 }finally{busy=false;files.disabled=false;render();}
});
render();
})();
