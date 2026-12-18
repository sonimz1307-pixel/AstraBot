import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const requests = [];
  const pageErrors = [];
  page.on('request', (request) => requests.push(new URL(request.url()).pathname));
  page.on('pageerror', (error) => pageErrors.push(String(error?.message || error)));
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.locator('[data-action="open-workspace"][data-studio="chat"]').first().click();
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'));
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').waitFor();

  const chunkPattern = /nabex-site-creator-workspace\.mjs$/;
  assert.equal(requests.filter((path) => chunkPattern.test(path)).length, 0,
    'Site Creator chunk must not load during initial chat startup');

  const chunkRequest = page.waitForRequest((request) => chunkPattern.test(new URL(request.url()).pathname), { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="history"]').click();
  await chunkRequest;
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Site Creator'));
  assert.equal(requests.filter((path) => chunkPattern.test(path)).length, 1,
    'Site Creator chunk must load exactly once on first entry');
  assert.deepEqual(pageErrors, [], 'Lazy Site Creator rendering must not produce uncaught browser errors');

  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').click();
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="history"]').click();
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Site Creator'));
  assert.equal(requests.filter((path) => chunkPattern.test(path)).length, 1,
    'Returning to Site Creator must reuse the loaded module');
  assert.deepEqual(pageErrors, [], 'Returning to Site Creator must not produce uncaught browser errors');

  console.log('Workspace on-demand module regression passed: chat skips Site Creator chunk; first Site Creator entry loads once; revisit reuses cached module.');
  await page.close();
} finally {
  await browser.close();
}
