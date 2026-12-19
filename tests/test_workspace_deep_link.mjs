import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const allowedStudios = ['chat', 'video', 'image', 'voice', 'music', 'library', 'history', 'profile', 'partner'];
const browser = await chromium.launch({ headless: true });

try {
  for (const studio of allowedStudios) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(String(error?.message || error)));
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
      return route.abort();
    });

    await page.goto(new URL('/?studio=' + encodeURIComponent(studio) + '#workspace', baseUrl).toString(), { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.body.classList.contains('workspace-view'), null, { timeout: 15000 });
    await page.locator('#studioNav [data-action="switch-studio"]').first().waitFor({ timeout: 15000 });
    await page.waitForFunction((expected) => {
      const active = document.querySelector('#studioNav [data-action="switch-studio"].active');
      return active?.getAttribute('data-studio') === expected;
    }, studio, { timeout: 15000 });
    assert.deepEqual(pageErrors, [], studio + ' direct studio link must not produce uncaught browser errors');
    await context.close();
  }

  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await page.goto(new URL('/?studio=not-a-studio#workspace', baseUrl).toString(), { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.body.classList.contains('showcase-view') || document.body.classList.contains('workspace-view'), null, { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"]').first().waitFor({ timeout: 15000 });
  const active = await page.locator('#studioNav [data-action="switch-studio"].active').getAttribute('data-studio');
  assert.equal(active, 'chat', 'unknown studio query values must not select arbitrary or unexpected state');
  await context.close();

  console.log('Workspace direct-link regression passed for all allowlisted studios and an invalid query value.');
} finally {
  await browser.close();
}
