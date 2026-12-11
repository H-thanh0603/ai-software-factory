'use strict';
const assert=require('node:assert/strict');
const {scenarios,getState}=require('../dist/model.js');
for(const k of Object.keys(scenarios)){
 const init=getState(k,0),end=getState(k,Infinity);
 assert.equal(init.run,'wait');
 assert.equal(end.step,0);
 const n=scenarios[k].events.length;
 assert.equal(getState(k,99).step,n);
 assert.equal(getState(k,-4).step,0);
 assert.equal(getState(k,n).finish,true);
 assert.ok(scenarios[k].events.every((e,i,a)=>i===0||a[i-1].t<e.t));
}
assert.deepEqual(getState('smooth',12).states,Array(6).fill('pass'));
assert.equal(getState('smooth',12).agents,2);
assert.deepEqual(getState('stale',6).states,['pass','pass','block','skip','skip','skip']);
assert.deepEqual(getState('skip',8).states,['pass','pass','pass','block','skip','skip']);
assert.deepEqual(getState('readonly',4).states,['pass','block','skip','skip','skip','skip']);
assert.equal(getState('readonly',4).agents,1);
assert.deepEqual(getState('readonly',3).states,['pass','running','wait','wait','wait','wait']);
console.log('Scenario, stop gates, rewind and bounds passed.');
