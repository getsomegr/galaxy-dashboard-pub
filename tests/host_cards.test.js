'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '..', 'proto/index.html'), 'utf8');
const functions = [
  ['function cpuNum(', 'function fmtBytes('],
  ['function fmtBytes(', '\nfunction '],
  ['function ingest(', 'function pushHist('],
  ['function structMachine(', 'function structApp('],
].map(([start, end]) => {
  const i = html.indexOf(start);
  const j = html.indexOf(end, i + start.length);
  assert.ok(i >= 0 && j > i);
  return html.slice(i, j);
}).join('\n');

function harness(via, hostStats) {
  const fields = new Map();
  const member = {name:'example', cpu:'2.5%', mem:'128MiB / 8GiB'};
  const app = {id:'a', label:'Example', raw:{members:[member]}, o:{st:'ok'}, prim:'example'};
  const m = {st:'ok', loadedOnce:true, hostStats, order:[app], map:new Map(), hist:[]};
  const context = vm.createContext({
    MACH:{host:m}, SYS:{host:{}}, MVIA:{host:via}, MLABEL:{host:'HOST'},
    machineIcon:()=>'', esc:String, sysCount:()=>m.order.length,
    appSel:null, panelDirty:false, dirty:false, T:0, EMBER_S:1,
    recomputeRings:()=>{},
    F:key=>fields.get(key),
    setF:(key,value)=>{if(fields.has(key))fields.get(key).textContent=String(value);},
    numSet:(el,value)=>{if(el)el.textContent=String(value);},
    pbody:{querySelector:()=>null}, CSS:{escape:String},
  });
  vm.runInContext(functions, context);
  function render() {
    fields.clear();
    const markup = vm.runInContext('structMachine("host")', context);
    for (const match of markup.matchAll(/data-f="([^"]+)"/g)) {
      fields.set(match[1], {textContent:'—'});
    }
    vm.runInContext('fillMachine("host")', context);
    return {markup, value:key=>fields.get(key)?.textContent};
  }
  return {m, render, ingest:payload=>{
    context.payload=payload;
    m.order=[]; m.map.clear();
    vm.runInContext('ingest("host",payload)',context);
  }};
}

for (const via of ['local','ssh']) {
  test(via + ' without host metrics retains container values without empty host cards', () => {
    const {markup,value} = harness(via, undefined).render();
    assert.doesNotMatch(markup,/HOST (CPU|MEM|GPU)/);
    assert.equal(value('c1'),'2.50%');
    assert.equal(value('c2'),'128 MiB');
  });
}

test('demo host cards render actual values including zero', () => {
  const {value} = harness('demo',{cpu_pct:0,mem_pct:45,gpu_pct:18.6}).render();
  assert.equal(value('hcpu'),'0.0%');
  assert.equal(value('hmem'),'45.0%');
  assert.equal(value('hgpu'),'18.6%');
  assert.equal(value('c1'),'2.50%');
});

test('a new payload without metrics clears the old host snapshot, and metrics can return', () => {
  const h = harness('ssh',{cpu_pct:12,mem_pct:45,gpu_pct:18.6});
  h.ingest({apps:[]});
  assert.doesNotMatch(h.render().markup,/HOST CPU/);
  h.ingest({apps:[],host_stats:{cpu_pct:0,mem_pct:0,gpu_pct:0}});
  assert.equal(h.render().value('hcpu'),'0.0%');
});
