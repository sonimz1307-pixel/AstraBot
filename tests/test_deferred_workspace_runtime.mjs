import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });

try {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const desktopRequests = [];
  const pageErrors = [];
  desktop.on('request', (request) => desktopRequests.push(new URL(request.url()).pathname));
  desktop.on('pageerror', (error) => pageErrors.push(String(error?.message || error)));
  await desktop.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await desktop.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await desktop.waitForTimeout(150);
  assert.ok(!desktopRequests.some((path) => /\/(app|nabex-payments)\.js$/.test(path)),
    'Desktop showcase must not request the workspace runtime before user interaction');

  await desktop.locator('[data-action="open-workspace"][data-studio="video"]').first().click();
  await desktop.waitForFunction(() => document.body.classList.contains('workspace-view'), { timeout: 15000 });
  await desktop.waitForFunction(() => !!document.querySelector('#studioNav [data-action="switch-studio"]'), { timeout: 15000 });
  assert.ok(desktopRequests.some((path) => /\/nabex-payments\.js$/.test(path)), 'Payment helper must load on workspace entry');
  assert.ok(desktopRequests.some((path) => /\/app\.js$/.test(path)), 'Workspace runtime must load on workspace entry');
  const paymentIndex = desktopRequests.findIndex((path) => /\/nabex-payments\.js$/.test(path));
  const appIndex = desktopRequests.findIndex((path) => /\/app\.js$/.test(path));
  assert.ok(paymentIndex >= 0 && appIndex > paymentIndex, 'Payment helper must load before app.js');
  assert.deepEqual(pageErrors, [], 'Desktop deferred boot must not produce uncaught page errors');
  await desktop.close();

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const mobileRequests = [];
  mobile.on('request', (request) => mobileRequests.push(new URL(request.url()).pathname));
  await mobile.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await mobile.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.body.classList.contains('workspace-view'), { timeout: 15000 });
  await mobile.waitForFunction(() => !!document.querySelector('#studioNav [data-action="switch-studio"]'), { timeout: 15000 });
  assert.ok(mobileRequests.some((path) => /\/app\.js$/.test(path)),
    'Mobile direct Workspace startup must eagerly load the runtime');
  await mobile.close();

  console.log('Deferred Workspace runtime passed: desktop landing skips app/payment bundles; first workspace action loads them in order; mobile Workspace eagerly boots.');
} finally {
  await browser.close();
}
