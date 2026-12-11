const assert=require('node:assert/strict');
const test=require('node:test');
const {parseReceipt,mergeReceipts,ReceiptError,MAX_BYTES}=require('../dist/receipt-model.js');
const at=Date.parse('2026-12-11T10:00:00Z');
const event={schema_version:1,event_id:'11111111-1111-4111-8111-111111111111',
 project_id:'22222222-2222-4222-8222-222222222222',subject_id:'33333333-3333-4333-8333-333333333333',
 evidence_kind:'local',domain:'run',phase:'started',occurred_at:'2026-12-11T09:56:00Z',revision:'a'.repeat(40)};
const smoke={schema_version:1,smoke:'shipping-smoke',source_revision:'b'.repeat(40),
 candidate_head:'c'.repeat(40),mode:'live',stage:'smoke_passed_local',cases_expected:9,cases_executed:9,cases_all_passed:true,
 provider_calls_reserved:2,provider_calls_max:2,provider_cost_usd:null,
 provider_cost_cap_enforced:false,pushed:false,merged:false,deployed:false};
const parse=(x)=>parseReceipt(typeof x==='string'?x:JSON.stringify(x),at);

test('normalized fixture/local/live evidence remains separate',()=>{
 const rows=[parse(event),parse({...event,evidence_kind:'fixture',event_id:event.project_id.replace(/^2/,'9')}),
  parse({...smoke}),parse({...smoke,mode:'mock'})];
 assert.deepEqual(rows.map(r=>r.kind),['local','fixture','live','fixture']);
 assert.equal(rows[2].data.provider_cost_usd,null);
 assert.equal(rows[2].data.cases_executed,9);
});
test('smoke ignores additive fields without storing or rendering them',()=>{
 const privateMarker='do not retain this marker';
 const proof=parse({...smoke,provider_diagnostic:{raw:privateMarker},extra_usage:{raw:privateMarker}});
 assert(!JSON.stringify(proof).includes(privateMarker));
 assert.equal(proof.data.provider_calls_reserved,2);
});
test('strict events and malformed input fail without showing raw content',()=>{
 for(const bad of [
  '{', '{"schema_version":1,"schema_version":1}',JSON.stringify(event).replace('"schema_version":1','"schema_version":1.0'),
  JSON.stringify(event).replace('"domain":"run"','"domain":"run","\\u0064omain":"run"'),
  {...event,free_text:'do not retain this marker'}, {...event,domain:['run']},{...event,evidence_kind:['local']},
  {...event,occurred_at:'2026-02-30T09:56:00Z'},{...event,occurred_at:'2026-12-11T10:09:00Z'},
  {...event,project_id:event.event_id},{...event,revision:'a'.repeat(7)},{...event,revision:'a'.repeat(40)+'\n'}, 'a'.repeat(MAX_BYTES+1)
 ]) assert.throws(()=>parse(bad),e=>e instanceof ReceiptError&&!e.message.includes('do not retain'));
});
test('smoke success requires actual test count, SHA and no release action',()=>{
 for(const bad of [
  {...smoke,cases_executed:0},{...smoke,candidate_head:null},{...smoke,cases_all_passed:false},
  {...smoke,pushed:true},{...smoke,mode:'plan'}, {...smoke,provider_cost_usd:-1}
 ]) assert.throws(()=>parse(bad),ReceiptError);
});
test('duplicate retry idempotent, conflict does not mutate existing',()=>{
 const first=parse(event), before=[first];
 assert.equal(mergeReceipts(before,[first]).length,1);
 assert.throws(()=>mergeReceipts(before,[parse({...event,occurred_at:'2026-12-11T09:57:00Z'})]),ReceiptError);
 assert.throws(()=>mergeReceipts(before,[parse({...event,event_id:'99999999-9999-4999-8999-999999999999'})]),ReceiptError);
 assert.deepEqual(before,[first]);
});
