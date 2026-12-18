import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const app = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
function section(start, end) {
  const from = app.indexOf(start);
  const to = app.indexOf(end, from + start.length);
  assert(from >= 0 && to > from);
  return app.slice(from, to);
}
const source = section('async function loadVideoHistory(', 'async function loadImageHistoryItem(');
const item = { id: 'one', status: 'completed', video_url: 'signed-url', image_urls: ['a','b'], compare_mode: true };
function harness(kind) {
  const list = { items: [], limit: 24, offset: 0, selectedId: '', selectedItem: null };
  const state = { authToken: 'fixture', studio: kind, history: kind === 'video' ? list : {},
    imageHistory: kind === 'image' ? list : {}, video: {panel:'library'}, image: {panel:'library'} };
  const calls = [];
  let respond;
  const context = vm.createContext({ state, URLSearchParams, runtime: {historyLoadedAt:{}}, render(){}, toast(){},
    apiFetch(url) { calls.push(url); return new Promise(resolve => {
      respond = (items) => resolve({json: async () => ({items})});
    }); } });
  vm.runInContext(source, context);
  return {state, list, calls, get run() { return context[kind === 'video' ? 'loadVideoHistory' : 'loadImageHistory']; },
    reply(items) { respond(items); }};
}
for (const kind of ['video','image']) {
  {
    const h = harness(kind);
    const p = h.run({silent:true});
    assert.match(h.calls[0], /compact=1/);
    h.reply([{id:'one'}]); await p;
    assert.equal(h.list.items.length, 1);
  }
  {
    const h = harness(kind);
    h.state[kind].requestStartedAt = 'pending';
    const p = h.run({silent:true});
    assert(!h.calls[0].includes('compact='));
    h.reply([item]); await p;
    assert.equal(h.list.items[0].video_url, 'signed-url');
  }
  {
    const h = harness(kind);
    h.list.selectedId = 'one';
    const p = h.run({silent:true});
    assert(!h.calls[0].includes('compact='));
    h.reply([item]); await p;
    assert.equal(h.list.selectedItem.compare_mode, true);
  }
  {
    const h = harness(kind);
    const p = h.run({silent:true, compact:false});
    assert(!h.calls[0].includes('compact='));
    h.reply([item]); await p;
  }
  {
    const h = harness(kind);
    const p = h.run({silent:true});
    assert.match(h.calls[0], /compact=1/);
    h.list.selectedId = 'one';
    h.list.selectedItem = item; // detail request completed before list response
    h.reply([{id:'one', video_url:null}]); await p;
    assert.equal(h.list.selectedItem.video_url, 'signed-url');
    assert.equal(h.list.items[0].image_urls.length, 2);
  }
}
assert.match(section('async function restorePendingVideoRun(', 'async function restorePendingImageRun('), /loadVideoHistory\([^\n]*compact: false/);
assert.match(section('async function restorePendingImageRun(', 'async function restorePendingVoiceRun('), /loadImageHistory\([^\n]*compact: false/);
console.log('History compact opt-in, selected details, concurrent detail and pending restore checks passed.');
