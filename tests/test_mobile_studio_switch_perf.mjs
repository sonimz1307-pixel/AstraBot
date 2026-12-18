import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const studios = ['chat', 'image', 'video', 'voice', 'music', 'library', 'history', 'partner'];
const viewports = [
  { width: 390, height: 844 },
  { width: 320, height: 740 },
];

const browser = await chromium.launch({ headless: true });
try {
  for (const viewport of viewports) {
    const page = await browser.newPage({ viewport, isMobile: true, hasTouch: true });
    const pageErrors = [];
    const sameOriginRequests = [];
    const videoRequests = [];
    const switchMetrics = [];

    page.on('pageerror', (error) => pageErrors.push(String(error)));
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.origin === new URL(baseUrl).origin) {
        sameOriginRequests.push({ method: request.method(), pathname: url.pathname });
      }
      if (/\.mp4(?:[?#]|$)/i.test(url.pathname + url.search)) videoRequests.push(url.href);
    });
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
      return route.abort();
    });

    await page.addInitScript(() => {
      try { localStorage.clear(); } catch {}
      try { sessionStorage.clear(); } catch {}
    });

    try {
      await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => typeof state !== 'undefined'
        && document.body.classList.contains('workspace-view'), { timeout: 10000 });

      for (const studio of studios) {
        const menuToggle = page.locator('[data-action="mobile-open-menu"]:visible').first();
        await menuToggle.click();
        await page.waitForFunction(() => document.body.classList.contains('mobile-nav-open'), { timeout: 5000 });
        const button = page.locator('#mobileStudioMenu [data-action="switch-studio"][data-studio="' + studio + '"]');
        await button.waitFor({ state: 'visible', timeout: 10000 });
        await button.scrollIntoViewIfNeeded();
        const requestsBefore = sameOriginRequests.length;
        const videoBefore = videoRequests.length;
        const startedAt = await page.evaluate(() => performance.now());
        await button.click();
        await page.waitForFunction((expected) => state.studio === expected, studio, { timeout: 10000 });
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const elapsedMs = await page.evaluate((started) => Math.round(performance.now() - started), startedAt);
        const snapshot = await page.evaluate(() => ({
          studio: state.studio,
          horizontalOverflow: document.documentElement.scrollWidth > window.innerWidth,
          viewportWidth: window.innerWidth,
          bodyWidth: document.documentElement.scrollWidth,
          navItemCount: document.querySelectorAll('#mobileStudioMenu [data-studio]').length,
        }));
        assert.equal(snapshot.studio, studio, 'Expected studio to become active: ' + studio);
        assert.equal(snapshot.navItemCount, studios.length, 'All eight mobile studio navigation items must remain available');
        switchMetrics.push({
          studio,
          switchToPaintMs: elapsedMs,
          sameOriginRequestDelta: sameOriginRequests.length - requestsBefore,
          videoRequestDelta: videoRequests.length - videoBefore,
          horizontalOverflow: snapshot.horizontalOverflow,
        });
      }

      const finalMetrics = await page.evaluate(() => {
        const resources = performance.getEntriesByType('resource');
        const nav = performance.getEntriesByType('navigation')[0];
        return {
          viewport: window.innerWidth + 'x' + window.innerHeight,
          domContentLoadedMs: Math.round(nav?.domContentLoadedEventEnd || 0),
          firstContentfulPaintMs: Math.round(
            performance.getEntriesByType('paint').find((entry) => entry.name === 'first-contentful-paint')?.startTime || 0
          ),
          resourceCount: resources.length,
          jsResourceCount: resources.filter((entry) => /\.js(?:[?#]|$)/i.test(entry.name)).length,
          cssResourceCount: resources.filter((entry) => /\.css(?:[?#]|$)/i.test(entry.name)).length,
          heapUsedBytes: performance.memory?.usedJSHeapSize ?? null,
          horizontalOverflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });

      assert.deepEqual(videoRequests, [], 'Studio navigation must not eagerly fetch showcase MP4 files');
      assert.deepEqual(pageErrors, [], 'Studio navigation must not produce JavaScript errors');
      console.log('NABEX mobile studio navigation ' + JSON.stringify({
        ...finalMetrics,
        sameOriginRequestCount: sameOriginRequests.length,
        hiddenShowcaseVideoRequests: videoRequests.length,
        switchMetrics,
      }));
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
