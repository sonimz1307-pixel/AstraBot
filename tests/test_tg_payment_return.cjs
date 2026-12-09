const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const script = fs.readFileSync(path.join(__dirname, '../static/nabex-tg-payment-status.js'), 'utf8');

function cabinet(initialId, results, options = {}) {
  let id = initialId;
  let timer;
  const messages = [];
  const listeners = {};
  const ctx = {
    window: { addEventListener(event, fn) { listeners[event] = fn; } },
    document: { hidden: false, addEventListener(event, fn) { listeners[event] = fn; } },
    localStorage: { getItem: () => id, removeItem: () => { id = null; } },
    setTimeout: fn => { timer = fn; }, clearTimeout: () => { timer = null; },
    fetch: async (url, request) => {
      assert.equal(url, '/api/tg/payment/status');
      assert.equal(request.headers['X-Telegram-Init-Data'], 'signed');
      assert.equal(JSON.parse(request.body).payment_id, id);
      return { ok: true, json: async () => ({ ok: true, ...results.shift() }) };
    }
  };
  vm.runInNewContext(script, ctx);
  const check = ctx.window.NabexTelegramPaymentStatus({
    storageKey: 'key', tg: { initData: 'signed' }, uid: '42', onApplied: r => messages.push(r.credit_message), ...options
  });
  return { check, ctx, messages, listeners, next: () => timer(), id: () => id, replace: v => { id = v; } };
}

test('return before bank confirmation shows the verified credit and balance exactly once', async () => {
  const receipt = '✅ Зачислено 5 токенов.\nТеперь на балансе 355 токенов.';
  const page = cabinet('tb-order', [{ status: 'pending' }, { status: 'applied' }, { status: 'applied', credit_message: receipt }]);
  await page.check();
  await page.next();
  assert.deepEqual(page.messages, []);
  await page.next();
  await page.listeners.focus();
  assert.deepEqual(page.messages, [receipt]);
  assert.equal(page.id(), null);
});

test('hidden return waits, canceled checkout shows no credit, standby topup preserves YooKassa handoff', async () => {
  const page = cabinet('tb-order', [{ status: 'canceled' }]);
  page.ctx.document.hidden = true;
  await page.check();
  assert.equal(page.id(), 'tb-order');
  page.ctx.document.hidden = false;
  await page.listeners.visibilitychange();
  assert.equal(page.id(), null);
  assert.deepEqual(page.messages, []);
  const standalone = cabinet('old-yookassa-id', [], { tbankOnly: true });
  await standalone.check();
  assert.equal(standalone.id(), 'old-yookassa-id');
});

test('stale status cannot consume a newer checkout', async () => {
  const page = cabinet('tb-first', []);
  page.ctx.fetch = async () => {
    page.replace('tb-second');
    return { ok: true, json: async () => ({ ok: true, status: 'applied', credit_message: 'old' }) };
  };
  await page.check();
  assert.equal(page.id(), 'tb-second');
  assert.deepEqual(page.messages, []);
});
