const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('web_workspace_frontend/app.js', 'utf8');

function extract(start, end) {
  const from = source.indexOf(start);
  assert.notEqual(from, -1, `missing function: ${start}`);
  const to = source.indexOf(end, from + start.length);
  assert.notEqual(to, -1, `missing end marker: ${end}`);
  return source.slice(from, to);
}

const groups = extract(
  'async function loadPromptGroups(category) {',
  'async function loadPromptItems(groupId) {'
);
const items = extract(
  'async function loadPromptItems(groupId) {',
  'async function sleep(ms) {'
);

function createHarness() {
  const context = {
    state: {
      prompts: {
        selectedCategory: '',
        selectedGroupId: '',
        groups: [],
        items: [],
        openItemId: '',
      },
    },
    apiFetch: async () => { throw new Error('apiFetch mock not configured'); },
    render() {},
    toast() {},
    shouldAutoOpenSinglePromptGroup() { return false; },
    encodeURIComponent,
    Array,
    String,
    Map,
  };
  vm.runInNewContext(
    `const promptGroupsInFlight = new Map();
     const promptItemsInFlight = new Map();
     ${groups}
     ${items}`,
    context
  );
  return context;
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function response(items) {
  return { json: async () => ({ items }) };
}

test('parallel requests for the same prompt category share one API call', async () => {
  const h = createHarness();
  const gate = deferred();
  let calls = 0;
  h.apiFetch = async () => { calls += 1; return gate.promise; };

  const first = h.loadPromptGroups('design');
  const second = h.loadPromptGroups('design');
  assert.equal(calls, 1);

  gate.resolve(response([{ id: 'g1' }]));
  await Promise.all([first, second]);
  assert.equal(calls, 1);
  assert.deepEqual(Array.from(h.state.prompts.groups, x => x.id), ['g1']);
});

test('late category response cannot overwrite the currently selected category', async () => {
  const h = createHarness();
  const a = deferred();
  const b = deferred();
  h.apiFetch = (url) => url.includes('design')
    ? a.promise
    : b.promise;

  const oldRequest = h.loadPromptGroups('design');
  const currentRequest = h.loadPromptGroups('marketing');

  b.resolve(response([{ id: 'marketing-group' }]));
  await currentRequest;
  a.resolve(response([{ id: 'design-group' }]));
  await oldRequest;

  assert.equal(h.state.prompts.selectedCategory, 'marketing');
  assert.deepEqual(Array.from(h.state.prompts.groups, x => x.id), ['marketing-group']);
});

test('parallel requests for the same prompt group share one API call', async () => {
  const h = createHarness();
  const gate = deferred();
  let calls = 0;
  h.apiFetch = async () => { calls += 1; return gate.promise; };

  const first = h.loadPromptItems('group-1');
  const second = h.loadPromptItems('group-1');
  assert.equal(calls, 1);

  gate.resolve(response([{ id: 'p1' }]));
  await Promise.all([first, second]);
  assert.equal(calls, 1);
  assert.deepEqual(Array.from(h.state.prompts.items, x => x.id), ['p1']);
});

test('late prompt-item response cannot overwrite the currently selected group', async () => {
  const h = createHarness();
  const a = deferred();
  const b = deferred();
  h.apiFetch = (url) => url.includes('group-a')
    ? a.promise
    : b.promise;

  const oldRequest = h.loadPromptItems('group-a');
  const currentRequest = h.loadPromptItems('group-b');

  b.resolve(response([{ id: 'item-b' }]));
  await currentRequest;
  a.resolve(response([{ id: 'item-a' }]));
  await oldRequest;

  assert.equal(h.state.prompts.selectedGroupId, 'group-b');
  assert.deepEqual(Array.from(h.state.prompts.items, x => x.id), ['item-b']);
});

test('failed request is removed from the in-flight map and can be retried', async () => {
  const h = createHarness();
  let calls = 0;
  h.apiFetch = async () => {
    calls += 1;
    if (calls === 1) throw new Error('temporary failure');
    return response([{ id: 'retry-item' }]);
  };

  await h.loadPromptItems('group-retry');
  await h.loadPromptItems('group-retry');

  assert.equal(calls, 2);
  assert.deepEqual(Array.from(h.state.prompts.items, x => x.id), ['retry-item']);
});
