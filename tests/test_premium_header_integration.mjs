import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });

try {
  await page.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 15000 });
  const header = page.locator('.site-topbar--premium');
  await header.waitFor({ state: 'visible' });

  assert.equal(await header.count(), 1, 'There must be exactly one premium header.');
  for (const selector of [
    '.site-primary-nav a[href="#showcaseStudios"]',
    '.site-primary-nav a[href="/ai-video-generator/"]',
    '.site-primary-nav a[href="/blog/"]',
    '.site-primary-nav a[href="./tariffs.html"]',
    '[data-header-action="toggle-theme"]',
    '[data-header-action="set-language"][data-language="ru"]',
    '[data-header-action="set-language"][data-language="en"]',
    '.site-profile-button[data-action="switch-studio"]',
    '.site-workspace-button[data-action="open-workspace"]'
  ]) {
    assert.equal(await header.locator(selector).count(), 1, `Missing header control: ${selector}`);
  }

  await page.screenshot({ path: 'test-results/premium-header-dark-1440.png' });

  await header.locator('[data-header-action="toggle-theme"]').click();
  // Let the header's 180 ms color transition finish before checking contrast or capturing.
  await page.waitForTimeout(250);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
  const lightTitleColor = await header.locator('.site-title').evaluate((node) => getComputedStyle(node).color);
  const lightNavColor = await header.locator('.site-primary-nav a').first().evaluate((node) => getComputedStyle(node).color);
  assert.equal(lightTitleColor, 'rgb(33, 24, 14)', 'Light theme must use dark, readable brand text.');
  assert.equal(lightNavColor, 'rgb(64, 51, 34)', 'Light theme navigation must maintain strong text contrast.');
  await page.screenshot({ path: 'test-results/premium-header-light-1440.png' });

  await header.locator('[data-header-action="set-language"][data-language="en"]').click();
  const navLabels = await header.locator('.site-primary-nav a span[data-label-en]').allInnerTexts();
  assert.deepEqual(navLabels, ['Studios', 'AI Video', 'Blog', 'Pricing']);
  assert.equal(await header.locator('.workspace-button-label').innerText(), 'Open Workspace');
  assert.equal(await header.locator('[data-language="en"]').getAttribute('aria-pressed'), 'true');
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 15000 });
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light', 'Theme preference must persist after reload.');
  const persistedNavLabels = await page.locator('.site-primary-nav a span[data-label-en]').allInnerTexts();
  assert.deepEqual(persistedNavLabels, ['Studios', 'AI Video', 'Blog', 'Pricing'], 'Header language must persist after reload.');

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 1 });
  await mobile.addInitScript(() => sessionStorage.setItem('nabex:mobileSplashSeen', '1'));
  await mobile.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 15000 });
  const mobileHeader = mobile.locator('.site-topbar--premium');
  await mobileHeader.waitFor({ state: 'attached' });
  await mobile.waitForFunction(() => document.body.classList.contains('workspace-view') || document.body.classList.contains('showcase-view'));
  // Mobile NABEX intentionally opens the workspace by default. Switch to the
  // public showcase state to exercise the responsive header layout itself.
  await mobile.evaluate(() => {
    document.body.classList.remove('workspace-view');
    document.body.classList.add('showcase-view');
  });
  await mobileHeader.waitFor({ state: 'visible' });
  assert.equal(await mobileHeader.locator('.site-workspace-button').isVisible(), true);
  assert.equal(await mobileHeader.locator('.language-switcher--segmented').isVisible(), true);
  assert.equal(await mobileHeader.locator('.site-primary-nav').isVisible(), true);
  const mobileOverflow = await mobileHeader.evaluate((node) => node.scrollWidth > node.clientWidth + 2);
  assert.equal(mobileOverflow, false, 'Mobile premium header must not overflow horizontally.');
  await mobile.screenshot({ path: 'test-results/premium-header-mobile-390.png' });

  await page.locator('.site-workspace-button').click();
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'));
  console.log('Premium header integration browser checks passed.');
  await mobile.close();
} finally {
  await browser.close();
}
