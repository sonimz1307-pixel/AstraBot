import { mkdir, writeFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_ASSET_AUDIT_URL || 'https://nabex.ru';
const origin = new URL(baseUrl).origin;
const scenarios = [
  { name: 'mobile-home-workspace', path: '/', viewport: { width: 390, height: 844 }, isMobile: true },
  { name: 'mobile-tariffs', path: '/tariffs.html', viewport: { width: 390, height: 844 }, isMobile: true },
];
const report = {
  generatedAt: new Date().toISOString(),
  baseUrl,
  safety: {
    readOnly: true,
    allowedRequests: 'same-origin GET static assets only',
    blocked: 'all non-same-origin requests, API/auth paths, and non-GET methods',
    noFormsSubmitted: true,
    noGenerationOrPaymentActions: true,
  },
  scenarios: [],
};

const browser = await chromium.launch({ headless: true });
try {
  for (const scenario of scenarios) {
    const context = await browser.newContext({
      viewport: scenario.viewport,
      isMobile: scenario.isMobile,
      hasTouch: scenario.isMobile,
    });
    const page = await context.newPage();
    const resources = new Map();
    const pageErrors = [];
    let blockedRequests = 0;
    page.on('pageerror', (error) => pageErrors.push(error.message));
    page.on('request', (request) => {
      resources.set(request.url(), {
        url: request.url(),
        method: request.method(),
        resourceType: request.resourceType(),
        startedAt: Date.now(),
      });
    });
    page.on('requestfailed', (request) => {
      const item = resources.get(request.url());
      if (item) item.failure = request.failure()?.errorText || 'request failed';
    });
    page.on('response', async (response) => {
      const request = response.request();
      const item = resources.get(request.url()) || { url: request.url() };
      const headers = await response.allHeaders().catch(() => ({}));
      item.status = response.status();
      item.resourceType = request.resourceType();
      item.contentType = headers['content-type'] || null;
      item.contentLength = Number(headers['content-length']) || null;
      item.cacheControl = headers['cache-control'] || null;
      item.expires = headers.expires || null;
      item.etag = headers.etag || null;
      item.lastModified = headers['last-modified'] || null;
      item.contentEncoding = headers['content-encoding'] || null;
      resources.set(request.url(), item);
    });
    await page.route('**/*', async (route) => {
      const request = route.request();
      let url;
      try { url = new URL(request.url()); } catch {
        blockedRequests += 1;
        return route.abort();
      }
      const allowed = url.origin === origin
        && request.method() === 'GET'
        && !url.pathname.startsWith('/api/')
        && !url.pathname.startsWith('/auth/');
      if (allowed) return route.continue();
      blockedRequests += 1;
      return route.abort();
    });

    let navigationError = null;
    try {
      await page.goto(new URL(scenario.path, baseUrl).toString(), {
        waitUntil: 'domcontentloaded',
        timeout: 45000,
      });
      await page.waitForTimeout(3000);
    } catch (error) {
      navigationError = error.message;
    }

    const dom = await page.evaluate(() => {
      const visible = (el) => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      return {
        title: document.title,
        bodyClasses: Array.from(document.body.classList),
        htmlLang: document.documentElement.lang,
        images: Array.from(document.images).map((img) => {
          const r = img.getBoundingClientRect();
          return {
            src: img.currentSrc || img.src,
            alt: img.alt || null,
            widthAttr: img.getAttribute('width'),
            heightAttr: img.getAttribute('height'),
            naturalWidth: img.naturalWidth,
            naturalHeight: img.naturalHeight,
            loading: img.loading,
            decoding: img.decoding,
            fetchPriority: img.fetchPriority || img.getAttribute('fetchpriority'),
            visible: visible(img),
            inViewport: r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth,
            renderedWidth: Math.round(r.width),
            renderedHeight: Math.round(r.height),
          };
        }),
        lcp: (() => {
          const entries = performance.getEntriesByType('largest-contentful-paint');
          const e = entries.at(-1);
          if (!e) return null;
          return {
            startTime: Math.round(e.startTime),
            size: e.size,
            elementTag: e.element?.tagName?.toLowerCase() || null,
            elementId: e.element?.id || null,
            elementClass: typeof e.element?.className === 'string' ? e.element.className.slice(0, 160) : null,
            elementText: (e.element?.innerText || '').trim().slice(0, 160),
            url: e.url || null,
          };
        })(),
        resourceTimings: performance.getEntriesByType('resource').map((e) => ({
          name: e.name,
          initiatorType: e.initiatorType,
          duration: Math.round(e.duration),
          transferSize: e.transferSize || 0,
          encodedBodySize: e.encodedBodySize || 0,
          decodedBodySize: e.decodedBodySize || 0,
          responseStart: Math.round(e.responseStart),
          responseEnd: Math.round(e.responseEnd),
        })),
      };
    });

    report.scenarios.push({
      name: scenario.name,
      url: new URL(scenario.path, baseUrl).toString(),
      viewport: scenario.viewport,
      navigationError,
      blockedRequests,
      pageErrors,
      dom,
      responses: [...resources.values()].filter((r) => r.status).sort((a, b) => (b.contentLength || 0) - (a.contentLength || 0)),
    });
    await context.close();
  }
} finally {
  await browser.close();
}

await mkdir('artifacts', { recursive: true });
await writeFile('artifacts/nabex-mobile-assets.json', JSON.stringify(report, null, 2));
for (const scenario of report.scenarios) {
  console.log('\nSCENARIO', scenario.name, 'LCP', JSON.stringify(scenario.dom.lcp), 'blocked', scenario.blockedRequests, 'pageErrors', scenario.pageErrors.length);
  console.log('TOP RESOURCES', JSON.stringify(scenario.responses.slice(0, 12).map((r) => ({
    url: r.url, type: r.resourceType, status: r.status, bytes: r.contentLength,
    cache: r.cacheControl, encoding: r.contentEncoding,
  }))));
}
console.log('NABEX_MOBILE_ASSET_AUDIT=READ_ONLY_COMPLETE');
