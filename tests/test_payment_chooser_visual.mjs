import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const tariffs = await readFile(new URL('../web_workspace_frontend/tariffs.html', import.meta.url), 'utf8');
const chooser = await readFile(new URL('../web_workspace_frontend/nabex-payments.js', import.meta.url), 'utf8');
const browser = await chromium.launch({ headless: true });
const checkoutUrl = 'https://pay.tbank-online.com/offline-fixture';

try {
  for (const width of [320, 375, 390, 430, 1440]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    const purchases = [];
    let tbankAvailable = true;
    const respond = (route, json) => route.fulfill({ json });
    await page.route('**/*', async route => {
      const request = route.request();
      switch (new URL(request.url()).pathname) {
        case '/tariffs.html':
          return route.fulfill({ body: tariffs, contentType: 'text/html; charset=utf-8' });
        case '/nabex-payments.js':
          return route.fulfill({ body: chooser, contentType: 'text/javascript; charset=utf-8' });
        case '/api/workspace/me':
          return respond(route, { user: { id: 42 } });
        case '/api/workspace/payment/methods':
          return respond(route, { ok: true, methods: tbankAvailable ? [{ id: 'tbank' }] : [{ id: 'legacy' }] });
        case '/api/workspace/topup/create':
        case '/api/workspace/subscription/create':
          assert.equal(request.method(), 'POST');
          purchases.push(request.postDataJSON());
          return respond(route, { ok: true, payment_id: 'tb-fixture', confirmation_url: checkoutUrl });
        case '/api/workspace/payment/reconcile/tb-fixture':
          assert.equal(request.method(), 'POST');
          return respond(route, { ok: true, status: 'pending' });
        case '/offline-fixture':
          return route.fulfill({ body: 'Test checkout', contentType: 'text/plain' });
        default:
          return route.abort();
      }
    });
    const alerts = [];
    page.on('dialog', async dialog => {
      alerts.push(dialog.message());
      await dialog.accept();
    });

    await page.goto('https://nabex.ru/tariffs.html');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      `Tariffs overflow at ${width}px`);
    await Promise.all([
      page.waitForURL(checkoutUrl),
      page.locator('[data-action="buy-pack"][data-tokens="5"]').click(),
    ]);
    assert.deepEqual(purchases.map(({ payment_account, tokens }) => [payment_account, tokens]), [['tbank', 5]]);

    await page.goto('https://nabex.ru/tariffs.html?tab=plans');
    await Promise.all([
      page.waitForURL(checkoutUrl),
      page.locator('[data-action="buy-plan"][data-plan-code="spark"]').click(),
    ]);
    assert.deepEqual(purchases.map(({ payment_account, plan_code }) => [payment_account, plan_code]),
      [['tbank', undefined], ['tbank', 'spark']]);

    tbankAvailable = false;
    await page.goto('https://nabex.ru/tariffs.html');
    const unavailable = page.waitForEvent('dialog');
    await page.locator('[data-action="buy-pack"][data-tokens="5"]').click();
    await unavailable;
    assert.equal(purchases.length, 2);
    assert.match(alerts.at(-1), /Т-Банк/);
    await page.close();
  }
  console.log('Tariff checkout passed at 320, 375, 390, 430 and 1440 px with simulated T-Bank responses.');
} finally {
  await browser.close();
}
