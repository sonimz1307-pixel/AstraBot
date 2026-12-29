import {randomUUID} from 'node:crypto';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

function extract(path, start, end) {
  const text = readFileSync(path, 'utf8');
  const a = text.indexOf(start), b = text.indexOf(end, a);
  assert.ok(a >= 0 && b > a);
  return text.slice(a, b);
}
const web = runInNewContext(extract('web_workspace_frontend/app.js',
  'function partnerTokenSummary(', 'function renderPartnerWorkspace(') + '\npartnerTokenSummary',
  {escapeHtml: String});
const nodes = {};
const node = id => nodes[id] ??= {style: {}};
const state = {};
const render = runInNewContext(extract('webapp_account.html',
  'function renderAccount()', '\n    }') + '\n}\nrenderAccount', {
  state, document: {getElementById: node, querySelector: node},
  balanceValue: {}, tariffName: null, tariffNote: null, updateTariffPreviewState() {},
  refCode: {}, siteRefText: {}, botRefText: {}, partnerTerms: {}, cashEnabled: () => false
});
const good = {earned_tokens: 321, credited_tokens: 321, carry_tenths: 5};
function check(status, stats, valid) {
  const html = web({ok: true, mode: 'tokens', status, stats});
  assert.equal(html.includes('321 ток.'), valid);
  if (!valid) assert.match(html, /Сверяем начисления/);
  state.partnerBalance = {mode: 'tokens', status, ...stats};
  render();
  for (const id of ['refMonthIncome', 'refTotalIncome'])
    assert.equal(node(id).textContent, valid ? '321 ток.' : '—');
  assert.equal(node('.partner-payout-wrap').style.display, 'none');
}
for (const patch of [{credited_tokens: 320}, {earned_tokens: 322}, {carry_tenths: 10},
  {carry_tenths: -1}, {carry_tenths: undefined}, {carry_tenths: 0.5}, {credited_tokens: '321'}]) {
  check('ready', good, true);
  check('ready', {...good, ...patch}, false);
}
check('ready', good, true);
check('review', good, false);
assert.doesNotMatch(web({ok: false, mode: 'tokens', status: 'ready', stats: good}), /321 ток/);
state.partnerBalance = null;
render();
assert.equal(node('refTotalIncome').textContent, '—');

function browserStorage() {
  const data = new Map(), active = new Set();
  return {
    data,
    localStorage: {
      getItem: key => data.get(key) ?? null,
      setItem: (key, value) => data.set(key, value),
      removeItem: key => data.delete(key)
    },
    navigator: {locks: {async request(key, options, callback) {
      assert.equal(options.ifAvailable, true);
      if (active.has(key)) return callback(null);
      active.add(key);
      try { return await callback({name: key}); }
      finally { active.delete(key); }
    }}}
  };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => {resolve = ok; reject = fail;});
  return {promise, resolve, reject};
}
const site = 'web_workspace_frontend/app.js';
for (const fail of [false, true]) {
  const older = deferred(), newer = deferred();
  const requests = [older, newer];
  const sessionState = {authToken: 'same-token', me: {}, studio: 'other'};
  const api = runInNewContext(
    extract(site, 'function resetPartnerSession()', 'function setSession(') +
    extract(site, 'async function loadPartnerDashboard(', 'async function submitPartnerPayout(') +
    '({resetPartnerSession, loadPartnerDashboard})',
    {state: sessionState, apiFetch: () => requests.shift().promise});
  api.resetPartnerSession();
  const first = api.loadPartnerDashboard();
  api.resetPartnerSession();
  const second = api.loadPartnerDashboard();
  if (fail) older.reject(new Error('old'));
  else older.resolve({ok: true, json: async () => ({ok: true, owner: 'old'})});
  assert.equal(await first, false);
  assert.equal(sessionState.partner.dashboard, null);
  assert.equal(sessionState.partner.lastError, '');
  assert.equal(sessionState.partner.loading, true);
  newer.resolve({ok: true, json: async () => ({ok: true, owner: 'new'})});
  assert.equal(await second, true);
  assert.equal(sessionState.partner.dashboard.owner, 'new');

  const oldTg = deferred(), newTg = deferred(), queue = [oldTg, newTg];
  const tgState = {};
  let renders = 0;
  const load = runInNewContext(extract('webapp_account.html', 'let accountLoadVersion',
    'document.addEventListener("click"') + 'loadAccount', {
    state: tgState, tg: null, URLSearchParams, query: new URLSearchParams(),
    fetch: () => queue.shift().promise, topupEmailInput: null,
    renderAccount: () => renders++, showToast: () => assert.fail('unexpected toast')
  });
  const slow = load(), fast = load();
  const response = owner => ({ok: true, json: async () => ({ok: true, partner_balance: {owner}})});
  newTg.resolve(response('new'));
  await fast;
  if (fail) oldTg.reject(new Error('old'));
  else oldTg.resolve(response('old'));
  await slow;
  assert.equal(tgState.partnerBalance.owner, 'new');
  assert.equal(renders, 1);
}

for (const fail of [false, true]) {
  const request = deferred();
  const model = {authToken: 'first', partner: {}};
  const calls = [];
  const submit = runInNewContext(extract(site, 'async function submitPartnerPayout(',
    'async function loadVoices(') + 'submitPartnerPayout', {
    ...browserStorage(), crypto: {randomUUID}, state: model, requireAuth: () => true, partnerCashAllowed: () => true,
    partnerDashboard: () => ({profile: {user_id: 41}}), render() {}, apiFetch: () => request.promise,
    document: {getElementById: () => ({value: '0000000000001234'})},
    toast: () => calls.push('toast'), loadPartnerDashboard: () => calls.push('refresh')
  });
  const result = submit();
  assert.equal(model.partner.payoutSending, true);
  model.authToken = 'second';
  model.partner = {loaded: true, payoutSending: true};
  if (fail) request.reject(new Error('old'));
  else request.resolve({});
  await result;
  assert.deepEqual(calls, []);
  assert.deepEqual(model.partner, {loaded: true, payoutSending: true});
}

const confirmed = {ok: true, created: true, idempotent_replay: false, payout_id: 'p1',
  payout: {id: 'p1', amount_rub: 1234, status: 'pending'}};
for (const [body, expected] of [
  [confirmed, 'success'],
  [{...confirmed, created: false, idempotent_replay: true}, 'info'],
  [{...confirmed, ok: false}, 'error'],
  [{...confirmed, payout_id: 'None', payout: null}, 'error'],
  [{...confirmed, payout_id: 'p2'}, 'error'],
  [{...confirmed, payout: {...confirmed.payout, amount_rub: 9999}}, 'error'],
  [{...confirmed, payout: {...confirmed.payout, status: 'rejected'}}, 'error'],
  [null, 'error'], [new SyntaxError(), 'error'], [new Error('timeout'), 'error'],
  [Object.assign(new Error('rejected'), {status: 400}), 'error']
]) {
  const request = deferred(), notices = [];
  let sent = 0, refreshed = 0;
  const model = {authToken: 'test', partner: {}};
  const submit = runInNewContext(extract(site, 'async function submitPartnerPayout(',
    'async function loadVoices(') + 'submitPartnerPayout', {
    ...browserStorage(), crypto: {randomUUID}, state: model, requireAuth: () => true, partnerCashAllowed: () => true,
    partnerDashboard: () => ({profile: {user_id: 41}}), render() {}, apiFetch: () => {sent++; return request.promise;},
    document: {getElementById: () => ({value: '0000000000001234'})},
    toast: type => notices.push(type), loadPartnerDashboard: () => refreshed++
  });
  const first = submit(), second = submit();
  assert.equal(sent, 1);
  if (body instanceof SyntaxError) request.resolve({json: async () => {throw body;}});
  else if (body instanceof Error) request.reject(body);
  else request.resolve({json: async () => body});
  await Promise.all([first, second]);
  assert.deepEqual(notices, [expected]);
  assert.equal(refreshed, body?.status === 400 ? 0 : 1);
  assert.equal(sent, 1);
  assert.equal(model.partner.payoutSending, false);
}

{
  const keys = [], notices = [];
  const model = {authToken: 'test', partner: {}};
  const context = {
    state: model, ...browserStorage(), crypto: {randomUUID}, requireAuth: () => true,
    partnerCashAllowed: () => true, partnerDashboard: () => ({profile: {user_id: 41}}), render() {},
    document: {getElementById: () => ({value: '0000000000001234'})},
    toast: type => notices.push(type), loadPartnerDashboard() {},
    apiFetch: async (url, options) => {
      const key = JSON.parse(options.body).idempotency_key;
      assert.match(key, /^webpayout_[0-9a-f-]{36}$/);
      keys.push(key);
      if (keys.length === 1) throw new Error('lost response');
      if (keys.length === 2) throw Object.assign(new Error('conflict'), {status: 400});
      const replay = keys.length === 3;
      return {json: async () => ({...confirmed, created: !replay, idempotent_replay: replay})};
    }
  };
  const submit = runInNewContext(extract(site, 'async function submitPartnerPayout(',
    'async function loadVoices(') + 'submitPartnerPayout', context);
  await submit();
  assert.ok(!JSON.stringify(model.partner).includes('0000000000001234'));
  await submit();
  await submit();
  assert.equal(context.data.size, 0);
  await submit();
  assert.equal(keys[0], keys[1]);
  assert.equal(keys[1], keys[2]);
  assert.notEqual(keys[2], keys[3]);
  context.crypto = undefined;
  await submit();
  assert.equal(keys.length, 4);
  assert.deepEqual(notices, ['error', 'error', 'info', 'success', 'error']);
}

{
  const shared = browserStorage();
  const waiting = deferred(), keys = [], notices = [];
  function tab(owner, storage = shared) {
    return runInNewContext(extract(site, 'async function submitPartnerPayout(',
      'async function loadVoices(') + 'submitPartnerPayout', {
      ...storage, crypto: {randomUUID}, state: {authToken: 'test', partner: {}},
      requireAuth: () => true, partnerCashAllowed: () => true,
      partnerDashboard: () => ({profile: {user_id: owner}}), render() {},
      document: {getElementById: () => ({value: '0000000000001234'})},
      toast: type => notices.push(type), loadPartnerDashboard() {},
      apiFetch: async (url, opts) => {
        keys.push(JSON.parse(opts.body).idempotency_key);
        if (keys.length === 1) return waiting.promise;
        return {json: async () => confirmed};
      }
    });
  }
  const first = tab(41)();
  await tab(41)();
  assert.deepEqual(notices, ['info']);
  assert.equal(keys.length, 1);
  await tab(42)();
  assert.notEqual(keys[0], keys[1]);
  waiting.reject(new Error('timeout'));
  await first;
  assert.deepEqual([...shared.data.values()], [keys[0]]);
  await tab(41)();
  assert.equal(keys[0], keys[2]);
  assert.equal(shared.data.size, 0);
  await tab(41, {...shared, navigator: {}})();
  await tab(41, {...shared, localStorage: {getItem: () => {throw Error();}}})();
  shared.data.set('nabex:partner:payout:41', 'bad-key');
  await tab(41)();
  assert.equal(keys.length, 3);
}

for (const [status, title] of [['paid', 'Выплата уже выполнена'],
    ['rejected', 'Заявка отклонена'], ['cancelled', 'Заявка отменена'],
    ['canceled', 'Заявка отменена'], ['processing', 'Заявка в обработке']]) {
  const storage = browserStorage();
  storage.data.set('nabex:partner:payout:41', 'webpayout_' + randomUUID());
  const messages = [];
  const submit = runInNewContext(extract(site, 'async function submitPartnerPayout(',
    'async function loadVoices(') + 'submitPartnerPayout', {
    ...storage, state: {authToken: 'test', partner: {}}, requireAuth: () => true,
    partnerCashAllowed: () => true, partnerDashboard: () => ({profile: {user_id: 41}}),
    render() {}, loadPartnerDashboard() {}, toast: (type, message) => messages.push([type, message]),
    document: {getElementById: () => ({value: '0000000000001234'})},
    apiFetch: async () => ({json: async () => ({...confirmed, created: false,
      idempotent_replay: true, payout: {...confirmed.payout, status}})})
  });
  await submit();
  assert.deepEqual(messages, [['info', title]]);
  assert.equal(storage.data.size, 0);
}

for (const status of [400, 422, 500]) {
  const messages = [];
  const submit = runInNewContext(extract(site, 'async function submitPartnerPayout(',
    'async function loadVoices(') + 'submitPartnerPayout', {
    ...browserStorage(), crypto: {randomUUID}, state: {authToken: 'test', partner: {}},
    requireAuth: () => true, partnerCashAllowed: () => true,
    partnerDashboard: () => ({profile: {user_id: 41}}), render() {}, loadPartnerDashboard() {},
    document: {getElementById: () => ({value: '0000000000001234'})},
    toast: (...args) => messages.push(args),
    apiFetch: async () => { throw Object.assign(new Error('PrivateMemo 0000000000001234'), {status}); }
  });
  await submit();
  assert.equal(messages.length, 1);
  assert.doesNotMatch(JSON.stringify(messages), /PrivateMemo|0000000000001234/);
}
