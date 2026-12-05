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

  const initialThemeSurface = await page.locator('html').evaluate((element) => getComputedStyle(element).getPropertyValue('--bg').trim());
  await toggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light');
  assert.match(await toggle.getAttribute('aria-label'), /dark|тёмн/i);
  assert.match(await toggle.getAttribute('title'), /dark|тёмн/i);
  const lightThemeSurface = await page.locator('html').evaluate((element) => getComputedStyle(element).getPropertyValue('--bg').trim());
  assert.notEqual(lightThemeSurface, initialThemeSurface, 'Light theme must apply its own design token surface color.');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light',
    'Selected light theme must survive reload.');

  await page.locator('.site-topbar .theme-toggle').first().click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');

  await page.setViewportSize({ width: 390, height: 844 });
  const mobileToggle = page.locator('.site-topbar .theme-toggle').first();
  await mobileToggle.waitFor({ state: 'visible' });
  await mobileToggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light');
  await mobileToggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark');

  console.log('Theme switching passed: desktop and mobile toggles, visible surface update, and local persistence.');
  await context.close();
} finally {
  await browser.close();
}
