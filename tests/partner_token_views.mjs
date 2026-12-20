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
    state: model, requireAuth: () => true, partnerCashAllowed: () => true,
    partnerDashboard: () => ({}), render() {}, apiFetch: () => request.promise,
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
    state: model, requireAuth: () => true, partnerCashAllowed: () => true,
    partnerDashboard: () => ({}), render() {}, apiFetch: () => {sent++; return request.promise;},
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
