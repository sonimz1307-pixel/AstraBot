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
