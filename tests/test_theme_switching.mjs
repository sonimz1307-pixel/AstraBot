import { chromium } from 'playwright';
import assert from 'node:assert/strict';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  const toggle = page.locator('.site-topbar .theme-toggle').first();
  await toggle.waitFor({ state: 'visible' });

  const initialTheme = await page.locator('html').getAttribute('data-theme');
  assert.equal(initialTheme, 'dark', 'Dark theme must remain the default without a saved choice.');

  const initialBackground = await page.locator('body').evaluate((element) => getComputedStyle(element).backgroundColor);
  await toggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light');
  assert.match(await toggle.getAttribute('aria-label'), /dark|тёмн/i);
  const lightBackground = await page.locator('body').evaluate((element) => getComputedStyle(element).backgroundColor);
  assert.notEqual(lightBackground, initialBackground, 'Light theme must visibly change the page surface.');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light',
    'Selected light theme must survive reload.');

  await page.locator('.site-topbar .theme-toggle').first().click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  console.log('Theme switching passed: default, light/dark toggle, visible surface update, and local persistence.');
  await context.close();
} finally {
  await browser.close();
}
