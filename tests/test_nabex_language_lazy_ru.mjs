import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => {
    const original = Document.prototype.createTreeWalker;
    window.__nabexTreeWalkerCalls = 0;
    Document.prototype.createTreeWalker = function (...args) {
      window.__nabexTreeWalkerCalls += 1;
      return original.apply(this, args);
    };
  });
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await page.goto(baseUrl, { waitUntil: 'load' });
  await page.waitForFunction(() => !!window.NabexLanguage);
  assert.equal(await page.evaluate(() => document.documentElement.lang), 'ru');
  assert.equal(await page.evaluate(() => window.__nabexTreeWalkerCalls), 0,
    'Russian startup must not traverse the DOM for translation');
  await page.locator('.site-topbar--premium [data-header-action="set-language"][data-language="en"]').click();
  await page.waitForFunction(() => document.documentElement.lang === 'en');
  const englishWalks = await page.evaluate(() => window.__nabexTreeWalkerCalls);
  assert.ok(englishWalks >= 1, 'Switching to English must translate the current DOM');
  assert.equal(await page.evaluate(() => window.NabexLanguage.text('Настройки')), 'Settings');
  await page.locator('.site-topbar--premium [data-header-action="set-language"][data-language="ru"]').click();
  await page.waitForFunction(() => document.documentElement.lang === 'ru');
  const restoredWalks = await page.evaluate(() => window.__nabexTreeWalkerCalls);
  assert.ok(restoredWalks > englishWalks, 'Switching back to Russian must restore translated nodes');
  assert.equal(await page.evaluate(() => window.NabexLanguage.text('Настройки')), 'Настройки');
  console.log('Lazy RU language startup passed: no initial DOM walk; EN translation and RU restoration remain functional.');
  await page.close();
} finally { await browser.close(); }
