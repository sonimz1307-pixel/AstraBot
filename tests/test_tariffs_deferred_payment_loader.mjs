import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import test from 'node:test';

const root = path.resolve(import.meta.dirname, '..');
const html = fs.readFileSync(path.join(root, 'web_workspace_frontend/tariffs.html'), 'utf8');
const helper = fs.readFileSync(path.join(root, 'web_workspace_frontend/nabex-payments.js'), 'utf8');

test('tariffs loads the payment chooser with defer', () => {
  const tags = html.match(/<script\\b[^>]*src=["']\\.\\/nabex-payments\\.js(?:\\?[^"']*)?["'][^>]*>/gi) || [];
  assert.equal(tags.length, 1, 'expected exactly one payment chooser script');
  assert.match(tags[0], /\\bdefer(?:\\s|>|=)/i, 'payment chooser must not block HTML parsing');
  assert.match(helper, /window\\.NabexPayments\\s*=\\s*Object\\.freeze\\(\\{\\s*choose\\s*\\}\\)/);
});

test('both tariff purchase flows resolve the deferred chooser on demand', () => {
  for (const name of ['createTopup', 'createSubscription']) {
    const start = html.indexOf('async function ' + name + '(');
    assert.ok(start >= 0, name + ' exists');
    const end = html.indexOf('async function ', start + 1);
    const body = html.slice(start, end < 0 ? html.length : end);
    assert.match(body, /window\\.NabexPayments\\.choose\\(/, name + ' uses the shared chooser');
  }
  assert.equal((html.match(/window\\.NabexPayments\\.choose\\(/g) || []).length, 2);
});

test('deferred chooser preserves single-method and unavailable-method fallbacks', async () => {
  const context = { window: {} };
  vm.runInNewContext(helper, context);
  const choose = context.window.NabexPayments.choose;
  const response = methods => ({ ok: true, status: 200, json: async () => ({ ok: true, methods }) });
  assert.equal(await choose(async () => response([{ id: 'tbank', label: 'Т-Банк' }])), 'tbank');
  assert.equal(await choose(async () => response([])), '');
  await assert.rejects(() => choose(async () => ({ ok: false, status: 503 })), /Не удалось загрузить способы оплаты/);
});
