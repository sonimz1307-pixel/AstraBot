import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baselineUrl = process.env.NABEX_BASELINE_URL || 'http://127.0.0.1:4172/';
const candidateUrl = process.env.NABEX_CANDIDATE_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });

async function measure(url, viewport, mobile) {
  const page = await browser.newPage({ viewport, isMobile: mobile, hasTouch: mobile });
  const errors = [];
  page.on('pageerror', (error) => errors.push(String(error?.message || error)));
  await page.route('**/*', (route) => {
    const target = new URL(route.request().url());
    if (target.hostname === '127.0.0.1' || target.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  const started = Date.now();
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  if (mobile) {
    await page.waitForFunction(() => document.body.classList.contains('workspace-view'), { timeout: 15000 });
    await page.waitForFunction(() => !!document.querySelector('#studioNav [data-action="switch-studio"]'), { timeout: 15000 });
  } else {
    await page.waitForTimeout(100);
    const card = page.locator('[data-action="open-workspace"]').first();
    await card.click();
    await page.waitForFunction(() => document.body.classList.contains('workspace-view'), { timeout: 15000 });
    await page.waitForFunction(() => !!document.querySelector('#studioNav [data-action="switch-studio"]'), { timeout: 15000 });
  }

  const result = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0];
    const paints = performance.getEntriesByType('paint');
    const resources = performance.getEntriesByType('resource');
    const local = resources.filter((entry) => {
      try { return new URL(entry.name).origin === location.origin; } catch { return false; }
    });
    return {
      fcpMs: Math.round(paints.find((entry) => entry.name === 'first-contentful-paint')?.startTime || 0),
      domContentLoadedMs: Math.round(nav?.domContentLoadedEventEnd || 0),
      loadEventMs: Math.round(nav?.loadEventEnd || 0),
      sameOriginTransferBytes: local.reduce((sum, entry) => sum + (entry.transferSize || 0), 0),
      jsTransferBytes: local.filter((entry) => /\.js(?:[?#]|$)/i.test(entry.name)).reduce((sum, entry) => sum + (entry.transferSize || 0), 0),
      cssTransferBytes: local.filter((entry) => /\.css(?:[?#]|$)/i.test(entry.name)).reduce((sum, entry) => sum + (entry.transferSize || 0), 0),
      resourceCount: resources.length,
      jsResourceCount: local.filter((entry) => /\.js(?:[?#]|$)/i.test(entry.name)).length,
      hiddenVideoSrcCount: Array.from(document.querySelectorAll('video')).filter((video) => !video.getAttribute('src') && !!video.getAttribute('data-showcase-src')).length,
    };
  });
  result.workspaceReadyMs = Date.now() - started;
  result.pageErrors = errors;
  await page.close();
  assert.deepEqual(errors, [], 'No uncaught browser errors during startup');
  return result;
}

try {
  const report = {};
  for (const [label, url] of [['main', baselineUrl], ['candidate', candidateUrl]]) {
    report[label] = {
      desktop: await measure(url, { width: 1440, height: 900 }, false),
      mobile: await measure(url, { width: 390, height: 844 }, true),
    };
  }
  console.log('NABEX MAIN VS CANDIDATE STARTUP COMPARISON ' + JSON.stringify(report));
  for (const mode of ['desktop', 'mobile']) {
    assert.ok(report.main[mode].fcpMs > 0 && report.candidate[mode].fcpMs > 0, mode + ' FCP must be available for both builds');
  }
} finally {
  await browser.close();
}
