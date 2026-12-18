import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const app = await readFile(process.argv[2] || new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
function section(start, end) {
  const from = app.indexOf(start);
  const to = app.indexOf(end, from + start.length);
  assert(from >= 0 && to > from);
  return app.slice(from, to);
}
const source = section('function queueWorkspaceHistoryRead(', 'async function loadVoiceHistoryItem(') +
  section('async function loadVideoHistory(', 'async function loadImageHistoryItem(');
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

// Real loader behavior with deferred, artificial API responses; no network.
function flightHarness() {
  const createList = () => ({ items: [], limit: 24, offset: 0, selectedId: '', selectedItem: null, hasMore: false });
  const state = {
    authToken: 'fictional-a', studio: 'video',
    history: createList(), imageHistory: createList(), voiceHistory: createList(),
    video: {panel:'library'}, image: {panel:'library'}, voice: {},
  };
  const runtime = { historyLoadedAt: {} };
  const calls = [];
  const ctx = vm.createContext({
    state, runtime, URLSearchParams, render(){}, toast(){}, saveState(){},
    requireAuth: () => !!state.authToken,
    voiceHistoryStatus: (item) => item.status,
    voiceHistoryCanHydrateWorkspace: () => false,
    apiFetch(url) {
      return new Promise((resolve, reject) => {
        calls.push({url, token: state.authToken, resolve: (items) => resolve({json: async () => ({items})}), reject});
      });
    },
  });
  vm.runInContext(source, ctx);
  return {state, runtime, calls, run: (kind, options) => ctx['load' + kind[0].toUpperCase() + kind.slice(1) + 'History'](options),
    list: kind => kind === 'video' ? state.history : state[kind+'History']};
}
const tick = () => new Promise(resolve => setImmediate(resolve));
const filled = {id:'one', status:'completed', video_url:'signed-url', image_urls:['a','b'], audio_url:'audio-url'};
for (const kind of ['video','image','voice']) {
  {
    const h = flightHarness();
    // Nonzero previous page offset must not split an otherwise identical refresh.
    h.list(kind).offset = 48;
    const jobs = Array.from({length:10}, () => h.run(kind, {silent:true}));
    let secondDone = false;
    jobs[1].then(() => { secondDone = true; });
    await tick();
    assert.equal(h.calls.length, 1, kind + ' concurrent background calls must coalesce');
    assert.equal(secondDone, false, kind + ' duplicate callers must await a fresh result');
    h.calls[0].resolve([filled]); await Promise.all(jobs);
    assert.equal(h.list(kind).items[0].id, 'one');
    assert.equal(h.list(kind).loading, false);
    assert.equal(h.runtime.historyReadLanes[kind], undefined);
    const refreshed = h.run(kind, {silent:true});
    assert.equal(h.calls.length, 2, kind + ' no completed-response cache');
    h.calls[1].resolve([{id:'fresh'}]); await refreshed;
    assert.equal(h.list(kind).items[0].id, 'fresh');
  }
  {
    const h = flightHarness();
    const initial = h.run(kind, {silent:true});
    const manual = h.run(kind, {silent:false});
    assert.equal(h.calls.length, 1, kind + ' manual refresh waits rather than races');
    h.calls[0].resolve([{id:'old'}]); await initial; await tick();
    assert.equal(h.calls.length, 2, kind + ' manual refresh gets a new response');
    h.calls[1].resolve([filled]); await manual;
    assert.equal(h.list(kind).items[0].id, 'one');
  }
  {
    const h = flightHarness();
    const initial = h.run(kind, {silent:true});
    const selection = h.run(kind, {silent:true, selectId:'one'});
    h.calls[0].resolve([{id:'old'}]); await initial; await tick();
    assert.equal(h.calls.length, 2, kind + ' explicit selection never shares a background read');
    h.calls[1].resolve([filled]); await selection;
    assert.equal(h.list(kind).selectedId, 'one');
  }
  {
    const h = flightHarness();
    const initial = h.run(kind, {silent:true});
    const joined = h.run(kind, {silent:true});
    h.calls[0].reject(new Error('synthetic error')); await Promise.all([initial, joined]);
    assert.equal(h.list(kind).loading, false);
    assert.equal(h.list(kind).lastError, 'synthetic error');
    const retry = h.run(kind, {silent:true});
    h.calls[1].resolve([filled]); await retry;
    assert.equal(h.list(kind).lastError, '');
  }
  {
    const h = flightHarness();
    const old = h.run(kind, {silent:true});
    const queued = h.run(kind, {silent:false});
    h.state.authToken = 'fictional-b';
    const current = h.run(kind, {silent:true});
    assert.equal(h.calls.length, 2, kind + ' account switch cannot wait on/share old account');
    assert.equal(h.calls[1].token, 'fictional-b');
    h.calls[1].resolve([{id:'new-account'}]); await current;
    h.calls[0].resolve([{id:'old-account'}]); await Promise.all([old, queued]); await tick();
    assert.equal(h.calls.length, 2, kind + ' queued previous-account read must not start');
    assert.equal(h.list(kind).items[0].id, 'new-account');
  }
  if (kind !== 'voice') {
    const h = flightHarness();
    const background = h.run(kind, {silent:true});
    h.state[kind].requestStartedAt = 'pending';
    const recovery = h.run(kind, {silent:true, compact:false});
    assert.equal(h.calls.length, 1);
    h.calls[0].resolve([{id:'partial'}]); await background; await tick();
    assert.equal(h.calls.length, 2, kind + ' recovery must actually fetch rather than return stale rows');
    assert(!h.calls[1].url.includes('compact='));
    h.calls[1].resolve([filled]);
    assert.equal((await recovery)[0].video_url, 'signed-url');
  }
}
{
  const h = flightHarness();
  const jobs = ['video','image','voice'].map(kind => h.run(kind, {silent:true}));
  assert.equal(h.calls.length, 3, 'independent studios do not block each other');
  h.calls.forEach(call=>call.resolve([filled])); await Promise.all(jobs);
}
// Main supports append; the independently customized deployed frontend does not.
if (source.includes('append = false')) {
  for (const kind of ['video','image']) {
    const h = flightHarness();
    const list = h.list(kind);
    list.limit = 2;
    const initial = h.run(kind,{silent:true});
    h.calls[0].resolve([{id:'one'},{id:'two'}]); await initial;
    assert.equal(list.offset,2);
    assert.equal(list.hasMore,true);
    const pages = [h.run(kind,{append:true}),h.run(kind,{append:true})];
    assert.equal(h.calls.length,2);
    assert.match(h.calls[1].url,/offset=2(?:&|$)/);
    h.calls[1].resolve([{id:'two'},{id:'three'}]); await Promise.all(pages);
    assert.deepEqual(Array.from(list.items, x=>x.id),['one','two','three']);
    assert.equal(list.offset,4);
  }
}
console.log('History single-flight: duplicate background callers, fresh manual/selection/recovery reads, failure retry, account isolation, independent studios and append checks passed.');
