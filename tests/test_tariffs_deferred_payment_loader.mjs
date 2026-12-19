import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import test from 'node:test';

const root = path.resolve(import.meta.dirname, '..');
const html = fs.readFileSync(path.join(root, 'web_workspace_frontend/tariffs.html'), 'utf8');
const helper = fs.readFileSync(path.join(root, 'web_workspace_frontend/nabex-payments.js'), 'utf8');

test('tariffs loads the payment chooser with defer', () => {
  const tags = html.split('\n').filter(line => line.includes('<script') && line.includes('nabex-payments.js'));
  assert.equal(tags.length, 1, 'expected exactly one payment chooser script');
  assert.ok(tags[0].includes('defer'), 'payment chooser must not block HTML parsing');
  assert.match(helper, /window\.NabexPayments\s*=\s*Object\.freeze\(\{\s*choose\s*\}\)/);
});

test('both tariff purchase flows resolve the deferred chooser on demand', () => {
  for (const name of ['createTopup', 'createSubscription']) {
    const start = html.indexOf('async function ' + name + '(');
    assert.ok(start >= 0, name + ' exists');
    const end = html.indexOf('async function ', start + 1);
    const body = html.slice(start, end < 0 ? html.length : end);
    assert.match(body, /window\.NabexPayments\.choose\(/, name + ' uses the shared chooser');
  }
  assert.equal((html.match(/window\.NabexPayments\.choose\(/g) || []).length, 2);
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


test('payment chooser dialog selects T-Bank and restores focus', async () => {
  const { chromium } = await import('playwright');
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent('<button id="open">Open checkout</button>');
    await page.addScriptTag({ content: helper });
    await page.locator('#open').focus();
    await page.evaluate(() => {
      window.__choicePromise = window.NabexPayments.choose(async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          default: 'tbank',
          methods: [
            { id: 'legacy', label: 'Старый способ' },
            { id: 'tbank', label: 'Т-Банк' }
          ]
        })
      }));
    });
    const dialog = page.getByRole('dialog', { name: 'Способ оплаты' });
    await dialog.waitFor({ state: 'visible' });
    await page.getByRole('button', { name: 'Т-Банк' }).click();
    assert.equal(await page.evaluate(async () => await window.__choicePromise), 'tbank');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'open');
    assert.equal(await dialog.count(), 0);
  } finally {
    await browser.close();
  }
});

test('payment chooser dialog supports cancel button and Escape', async () => {
  const { chromium } = await import('playwright');
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent('<button id="open">Open checkout</button>');
    await page.addScriptTag({ content: helper });
    const startChooser = async () => page.evaluate(() => {
      window.__choicePromise = window.NabexPayments.choose(async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          methods: [
            { id: 'legacy', label: 'Старый способ' },
            { id: 'tbank', label: 'Т-Банк' }
          ]
        })
      }));
    });
    await startChooser();
    await page.getByRole('dialog', { name: 'Способ оплаты' }).waitFor({ state: 'visible' });
    await page.getByRole('button', { name: 'Отмена' }).click();
    assert.equal(await page.evaluate(async () => await window.__choicePromise), null);

    await startChooser();
    await page.getByRole('dialog', { name: 'Способ оплаты' }).waitFor({ state: 'visible' });
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(async () => await window.__choicePromise), null);
    assert.equal(await page.getByRole('dialog', { name: 'Способ оплаты' }).count(), 0);
  } finally {
    await browser.close();
  }
});
