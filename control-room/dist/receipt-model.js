(function(root){
'use strict';
const MAX_BYTES=8192, MAX_FILES=40, MAX_RECORDS=200;
const SOURCES=Object.freeze({fixture:'Mẫu / mô phỏng',local:'Local · do người vận hành ghi',live:'Live · do tệp khai báo'});
const UUID=/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$(?![\s\S])/;
const SHA=/^(?:[0-9a-f]{40}|[0-9a-f]{64})$(?![\s\S])/;
const UTC=/^([0-9]{4})-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$/;
const COMMON=['schema_version','event_id','project_id','subject_id','evidence_kind','domain','phase','occurred_at'];
const OUTCOMES=Object.freeze({run:['accepted','rejected','blocked'],incident:['recovered','escalated','unresolved'],
 deploy:['succeeded','failed','cancelled'],rollback:['succeeded','failed','cancelled']});
const has=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);
const obj=o=>o!==null&&typeof o==='object'&&!Array.isArray(o);
const candidate=x=>x===null||(typeof x==='string'&&SHA.test(x));
const count=(x,max=10000)=>Number.isSafeInteger(x)&&x>=0&&x<=max;
class ReceiptError extends Error{}
function need(ok,msg){if(!ok)throw new ReceiptError(msg);}
function uniqueKeys(raw){
 const stack=[];
 for(let i=0;i<raw.length;i++){
  const c=raw[i];
  if(c==='"'){
   const start=i++;
   while(raw[i]!=='"'){if(raw[i]==='\\')i++;i++;}
   let j=i+1;
   while(/[ \t\r\n]/.test(raw[j]||''))j++;
   const keys=stack[stack.length-1];
   if(keys&&raw[j]===':'){
    const key=JSON.parse(raw.slice(start,i+1));
    need(!keys.has(key),'Có trường trùng trong JSON.');
    keys.add(key);
    if(stack.length===1&&key==='schema_version'){
     need(/^[ \t\r\n]*1[ \t\r\n]*[,}]/.test(raw.slice(j+1)),'Chỉ hỗ trợ schema_version là số nguyên 1.');
    }
   }
  }else if(c==='{'||c==='['){
   stack.push(c==='{'?new Set():null);
   need(stack.length<=32,'JSON lồng quá sâu.');
  }else if(c==='}'||c===']')stack.pop();
 }
}
function receiptEvent(d,now){
 need(COMMON.every(key=>has(d,key)),'Thiếu trường bắt buộc của biên nhận sự kiện.');
 need(typeof d.evidence_kind==='string'&&has(SOURCES,d.evidence_kind)&&typeof d.domain==='string'&&
      has(OUTCOMES,d.domain)&&['started','finished'].includes(d.phase),
      'Nguồn, loại hoặc giai đoạn sự kiện không đúng.');
 const ids=[d.event_id,d.project_id,d.subject_id];
 need(ids.every(x=>typeof x==='string'&&UUID.test(x))&&new Set(ids).size===3,'Mã sự kiện, dự án hoặc đối tượng không đúng.');
 const at=d.occurred_at;
 need(typeof at==='string'&&UTC.test(at)&&!at.startsWith('0000')&&
      Number.isFinite(Date.parse(at))&&new Date(Date.parse(at)).toISOString()===at.replace('Z','.000Z')&&
      Date.parse(at)<=now+300000,'Thời điểm UTC không đúng.');
 const allowed=new Set(COMMON), delivery=d.domain==='deploy'||d.domain==='rollback';
 if(delivery){
  allowed.add('revision');allowed.add('environment');
  need(['staging','production'].includes(d.environment),'Môi trường của sự kiện không đúng.');
  if(d.domain==='rollback'){
   allowed.add('deployment_id');
   need(typeof d.deployment_id==='string'&&UUID.test(d.deployment_id)&&!ids.includes(d.deployment_id),
        'Mã lần triển khai được tham chiếu không đúng.');
  }
 }
 if(d.domain==='run'&&d.phase==='started')allowed.add('revision');
 if(d.phase==='finished'){
  allowed.add('outcome');
  need(OUTCOMES[d.domain].includes(d.outcome),'Kết quả của sự kiện không đúng.');
  if(d.domain==='run'){
   allowed.add('intervention');
   need(['none','occurred','unknown'].includes(d.intervention),'Tín hiệu can thiệp không đúng.');
   if(d.outcome==='accepted'||has(d,'revision'))allowed.add('revision');
  }
 }
 need(Object.keys(d).length===allowed.size&&[...allowed].every(k=>has(d,k)),
      'Có trường không được phép hoặc thiếu trường của loại sự kiện này.');
 if(allowed.has('revision'))need(typeof d.revision==='string'&&SHA.test(d.revision),'Cần Git SHA đầy đủ.');
 const clean=Object.fromEntries([...allowed].sort().map(k=>[k,d[k]]));
 return {id:d.event_id,subject:[d.project_id,d.evidence_kind,d.domain,d.subject_id,d.phase].join('|'),
         kind:d.evidence_kind,type:'event',when:d.occurred_at,data:clean};
}
function receiptSmoke(d){
 need(d.smoke==='shipping-smoke'&&['live','mock','plan'].includes(d.mode)&&
      ['not_started','blocked','smoke_passed_local'].includes(d.stage),'Không nhận diện được biên nhận smoke.');
 need((candidate(d.source_revision)||d.source_revision==='unavailable')&&candidate(d.candidate_head),'Git SHA smoke không đúng.');
 need(count(d.cases_expected)&&d.cases_expected>0&&(d.cases_executed===null||count(d.cases_executed,d.cases_expected))&&
      (d.cases_all_passed===null||typeof d.cases_all_passed==='boolean'),'Số lượt kiểm smoke không đúng.');
 need(count(d.provider_calls_max,1000)&&(d.provider_calls_reserved===null||count(d.provider_calls_reserved,d.provider_calls_max)),
      'Số lượt provider smoke không đúng.');
 need([d.pushed,d.merged,d.deployed].every(x=>x===false)&&typeof d.provider_cost_cap_enforced==='boolean'&&
      (d.provider_cost_usd===null||typeof d.provider_cost_usd==='number'&&Number.isFinite(d.provider_cost_usd)&&d.provider_cost_usd>=0),
      'Trạng thái phát hành hoặc chi phí không đúng.');
 need(d.mode!=='plan'||d.stage==='not_started','Chế độ kế hoạch không có kết quả thực thi.');
 if(d.stage==='smoke_passed_local'){
  need(d.candidate_head!==null&&d.mode!=='plan'&&d.cases_all_passed===true&&d.cases_expected===d.cases_executed,
       'Tệp tự báo đạt nhưng thiếu SHA hoặc bằng chứng test.');
 }
 // Deliberate projection: do not retain operator paths, diagnostics, free
 // text, or newly introduced fields, even in additive smoke receipts.
 const data={mode:d.mode,stage:d.stage,source_revision:d.source_revision,candidate_head:d.candidate_head,
  cases_expected:d.cases_expected,cases_executed:d.cases_executed,cases_all_passed:d.cases_all_passed,
  provider_calls_reserved:d.provider_calls_reserved,provider_calls_max:d.provider_calls_max,
  provider_cost_usd:d.provider_cost_usd,provider_cost_cap_enforced:d.provider_cost_cap_enforced,
  pushed:d.pushed,merged:d.merged,deployed:d.deployed};
 return {id:'smoke:'+JSON.stringify(data),kind:d.mode==='live'?'live':'fixture',type:'smoke',when:null,data};
}
function parseReceipt(raw,now=Date.now()){
 need(typeof raw==='string'&&new TextEncoder().encode(raw).length<=MAX_BYTES,'Tệp vượt giới hạn 8 KiB.');
 let value;
 try{value=JSON.parse(raw);}catch(_){throw new ReceiptError('Không đọc được JSON hợp lệ.');}
 need(obj(value)&&value.schema_version===1,'Chỉ hỗ trợ một biên nhận Factory JSON schema 1 trong mỗi tệp.');
 uniqueKeys(raw);
 return has(value,'event_id')?receiptEvent(value,now):receiptSmoke(value);
}
function mergeReceipts(existing,added){
 const rows=new Map(existing.map(r=>[r.id,r])), subjects=new Set(existing.map(r=>r.subject).filter(Boolean));
 for(const r of added){
  const old=rows.get(r.id);
  if(old){
   need(JSON.stringify(old.data)===JSON.stringify(r.data),'Hai biên nhận dùng cùng mã nhưng có dữ liệu khác.');
   continue;
  }
  need(!r.subject||!subjects.has(r.subject),'Hai biên nhận trùng giai đoạn của cùng đối tượng.');
  if(r.subject)subjects.add(r.subject);
  rows.set(r.id,r);
  need(rows.size<=MAX_RECORDS,'Đã đầy 200 biên nhận trong phiên. Hãy xóa rồi nạp lại.');
 }
 return [...rows.values()];
}
const api={MAX_BYTES,MAX_FILES,MAX_RECORDS,SOURCES,ReceiptError,parseReceipt,mergeReceipts};
if(typeof module==='object'&&module.exports)module.exports=api;else root.FactoryReceipts=api;
})(globalThis);
