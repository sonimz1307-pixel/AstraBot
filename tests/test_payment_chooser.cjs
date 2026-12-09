// Run the Telegram checkout helper without a DOM. New purchases must go directly to T-Bank.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

test('Telegram checkout permits only T-Bank', async () => {
  const context = { window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '..', 'static', 'nabex-payments.js'), 'utf8'), context);
  const choose = context.window.NabexPayments.choose;
  const load = ids => async () => ({
    ok: true, json: async () => ({ ok: true, methods: ids.map(id => ({ id })), default: 'legacy' })
  });
  for (const ids of [['tbank'], ['legacy', 'new', 'tbank']]) {
    assert.equal(await choose(load(ids)), 'tbank');
  }
  for (const ids of [[], ['legacy'], ['new'], ['legacy', 'new']]) {
    await assert.rejects(() => choose(load(ids)), /Т-Банк/);
  }
  await assert.rejects(() => choose(async () => ({ ok: false })));
});
