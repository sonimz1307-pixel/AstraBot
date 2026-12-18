import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const [indexSource, tariffsSource, appSource, languageSource, languageCss] = await Promise.all([
  readFile(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/tariffs.html', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/nabex-language-v3.js', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/nabex-language.css', import.meta.url), 'utf8'),
]);

const count = (source, expression) => Array.from(source.matchAll(expression)).length;
assert.ok(indexSource.includes('href="/blog/"'), 'The homepage must retain the Production Blog link');
assert.equal(count(indexSource, /<select\b[^>]*data-nabex-language/gi), 2, 'Homepage must expose RU/EN in the header and mobile drawer');
assert.equal(count(tariffsSource, /<select\b[^>]*data-nabex-language/gi), 1, 'Tariffs page must expose its RU/EN selector');
for (const source of [indexSource, tariffsSource]) {
  assert.ok(source.includes('./nabex-language.css?v=20261216-language-v3'), 'Page must load the versioned language stylesheet');
  assert.ok(source.includes('./nabex-language-v3.js?v=20261216-language-v3'), 'Page must load the versioned language script');
}
assert.ok(appSource.includes("select.matches('[data-nabex-language]')"), 'The native RU/EN selectors must be excluded from Workspace custom-select replacement');
assert.ok(languageSource.includes("const storageKey = 'nabex:interfaceLanguage'"));
assert.ok(languageSource.includes("const selector = 'select[data-nabex-language]'"));
assert.ok(languageSource.includes('window.NabexLanguage'));
assert.doesNotMatch(languageSource, /\b(fetch|XMLHttpRequest|WebSocket|EventSource|eval|Function)\b/,
  'The language asset must not make network requests or execute dynamic code');
assert.ok(languageCss.includes('.mobile-nav-drawer .nabex-language-switch'));
assert.match(languageCss, /@media \(max-width: 900px\)[\s\S]*\.site-topbar__actions[\s\S]*flex-wrap:\s*wrap/);

const browser = await chromium.launch({ headless: true });
const routeLocalOnly = async (page) => {
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
};

try {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await routeLocalOnly(desktop);
  await desktop.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await desktop.waitForFunction(() =>
    !!window.NabexLanguage && document.querySelectorAll('select[data-nabex-language]').length === 2
  );

  const homepageSelectors = desktop.locator('select[data-nabex-language]');
  assert.equal(await homepageSelectors.count(), 2, 'The hidden V3 compatibility selector and mobile drawer selector must both remain.');
  await desktop.locator('.site-topbar--premium [data-header-action="set-language"][data-language="en"]').click();
  await desktop.waitForFunction(() =>
    document.documentElement.lang === 'en'
    && document.querySelector('.site-topbar__actions a[href="/blog/"]')?.textContent.trim() === 'Blog'
  );
  assert.deepEqual(await homepageSelectors.evaluateAll((items) => items.map((item) => item.value)), ['en', 'en']);

  await desktop.reload({ waitUntil: 'domcontentloaded' });
  await desktop.waitForFunction(() => document.documentElement.lang === 'en');
  assert.deepEqual(await homepageSelectors.evaluateAll((items) => items.map((item) => item.value)), ['en', 'en']);
  await desktop.locator('.site-topbar--premium [data-header-action="set-language"][data-language="ru"]').click();
  await desktop.waitForFunction(() =>
    document.documentElement.lang === 'ru'
    && document.querySelector('.site-topbar__actions a[href="/blog/"]')?.textContent.trim() === 'Блог'
  );

  await desktop.goto(new URL('tariffs.html', baseUrl).toString(), { waitUntil: 'domcontentloaded' });
  await desktop.waitForFunction(() =>
    !!window.NabexLanguage && document.querySelectorAll('select[data-nabex-language]').length === 1
  );
  await desktop.locator('select[data-nabex-language]').selectOption('en');
  await desktop.waitForFunction(() =>
    document.documentElement.lang === 'en'
    && document.querySelector('h1')?.textContent.trim() === 'NABEX tokens and plans'
  );
  await desktop.close();

  const mobile = await browser.newPage({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });
  await mobile.addInitScript(() => {
    try { sessionStorage.setItem('nabex:mobileSplashSeen', '1'); } catch {}
  });
  await routeLocalOnly(mobile);
  await mobile.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() =>
    document.body.classList.contains('workspace-view') && !!window.NabexLanguage
  );
  await mobile.locator('[data-action="mobile-open-menu"]').click();
  await mobile.waitForFunction(() => document.body.classList.contains('mobile-nav-open'));
  const mobileSelector = mobile.locator('#mobileNavDrawer > .nabex-language-switch select[data-nabex-language]');
  assert.equal(await mobileSelector.count(), 1, 'The mobile drawer must expose exactly one visible language selector.');
  await mobileSelector.selectOption('en');
  await mobile.waitForFunction(() =>
    document.documentElement.lang === 'en'
    && Array.from(document.querySelectorAll('select[data-nabex-language]')).every((item) => item.value === 'en')
  );
  await mobile.close();

  console.log('RU/EN regression passed: homepage, mobile drawer, tariffs page, and saved language preference.');
} finally {
  await browser.close();
}
