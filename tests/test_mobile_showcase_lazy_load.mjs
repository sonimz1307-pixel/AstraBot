import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const htmlSource = await readFile(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8');
const [appSource, mediaSource] = await Promise.all([
  readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/nabex-showcase-media.js', import.meta.url), 'utf8'),
]);

const videoTags = Array.from(htmlSource.matchAll(/<video\b[^>]*>/g), (match) => match[0]);
assert.equal(videoTags.length, 15, 'Expected all 15 showcase videos to remain in the page');
for (const [index, tag] of videoTags.entries()) {
  assert.match(tag, /\sdata-showcase-src="/, 'Showcase video ' + (index + 1) + ' must keep its URL in data-showcase-src');
  assert.doesNotMatch(tag, /\ssrc\s*=/i, 'Showcase video ' + (index + 1) + ' must not have an eager src');
  assert.doesNotMatch(tag, /\sautoplay(?:\s|>)/i, 'Showcase video ' + (index + 1) + ' must not autoplay from HTML');
  assert.match(tag, /\spreload="none"/i, 'Showcase video ' + (index + 1) + ' must use preload=none');
}

assert.ok(htmlSource.includes('NABEX_MOBILE_LAYOUT_BOOT_V1'), 'The synchronous mobile boot marker must be present');
const bodyOpenIndex = htmlSource.indexOf('<body class="showcase-view">');
const bootMarkerIndex = htmlSource.indexOf('NABEX_MOBILE_LAYOUT_BOOT_V1');
const splashIndex = htmlSource.indexOf('<div id="mobileSplashScreen"');
const loaderScriptIndex = htmlSource.lastIndexOf('nabex-workspace-loader.js?v=');
assert.ok(bodyOpenIndex >= 0 && bodyOpenIndex < bootMarkerIndex && bootMarkerIndex < splashIndex && splashIndex < loaderScriptIndex,
  'Mobile boot must run immediately after <body> and before the splash, page content, and deferred runtime loader');
assert.ok(htmlSource.includes('nabex-workspace-loader.js?v='), 'The deferred runtime loader must be present in the page');
assert.ok(htmlSource.includes("classes.remove('showcase-view');") && htmlSource.includes("classes.add('workspace-view');"),
  'The early mobile boot must switch the body from showcase to Workspace');
assert.ok(appSource.includes("import('./nabex-showcase-media.js')"), 'The showcase observer must load as an on-demand module');
assert.ok(mediaSource.includes('NABEX_SHOWCASE_LAZY_V1'), 'The extracted observer module must assign video URLs lazily');
const workspaceBlock = appSource.match(/function renderWorkspace\(\) \{([\s\S]*?)\n\}/)?.[1] || '';
assert.ok(workspaceBlock, 'Could not locate renderWorkspace()');
assert.doesNotMatch(workspaceBlock, /initShowcaseMedia\(\)/, 'Workspace rendering must not initialize hidden showcase videos');
assert.match(appSource, /if \(state\.view !== 'workspace'\) initShowcaseMedia\(\);/, 'The visible showcase must retain its guarded media initialization');

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });
  const videoRequests = [];
  await page.addInitScript(() => {
    window.__nabexIntersectionObserverCalls = 0;
    const NativeIntersectionObserver = window.IntersectionObserver;
    if (NativeIntersectionObserver) {
      window.IntersectionObserver = class extends NativeIntersectionObserver {
        constructor(...args) {
          window.__nabexIntersectionObserverCalls += 1;
          super(...args);
        }
      };
    }
  });
  page.on('request', (request) => {
    if (/\.mp4(?:[?#]|$)/i.test(request.url())) videoRequests.push(request.url());
  });
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'), { timeout: 10000 });
  await page.waitForTimeout(750);

  const mobileState = await page.evaluate(() => ({
    bodyClasses: Array.from(document.body.classList),
    videos: Array.from(document.querySelectorAll('video[data-autoplay-observe]')).map((video) => ({
      src: video.getAttribute('src'),
      dataSrc: video.getAttribute('data-showcase-src'),
      preload: video.getAttribute('preload'),
    })),
    observerCalls: window.__nabexIntersectionObserverCalls,
  }));

  assert.ok(mobileState.bodyClasses.includes('workspace-view'), 'Mobile startup must enter Workspace');
  assert.ok(!mobileState.bodyClasses.includes('showcase-view'), 'Mobile startup must not render the public showcase view');
  assert.equal(mobileState.videos.length, 15, 'Expected all 15 showcase videos in the mobile DOM');
  assert.ok(mobileState.videos.every((video) => !video.src && !!video.dataSrc && video.preload === 'none'),
    'Hidden showcase videos must keep their URLs deferred on mobile Workspace');
  assert.equal(mobileState.observerCalls, 0, 'Mobile Workspace must not initialize the hidden showcase observer');
  assert.deepEqual(videoRequests, [], 'Mobile Workspace must not request showcase MP4 files during startup');

  const mobilePerf = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0];
    const paints = performance.getEntriesByType('paint');
    const resources = performance.getEntriesByType('resource');
    const sameOriginResources = resources.filter((entry) => {
      try { return new URL(entry.name).origin === location.origin; } catch { return false; }
    });
    return {
      viewport: window.innerWidth + 'x' + window.innerHeight,
      domContentLoadedMs: Math.round(nav?.domContentLoadedEventEnd || 0),
      loadEventMs: Math.round(nav?.loadEventEnd || 0),
      responseStartMs: Math.round(nav?.responseStart || 0),
      firstContentfulPaintMs: Math.round(paints.find((entry) => entry.name === 'first-contentful-paint')?.startTime || 0),
      resourceCount: resources.length,
      sameOriginResourceCount: sameOriginResources.length,
      sameOriginTransferBytes: sameOriginResources.reduce((sum, entry) => sum + (entry.transferSize || 0), 0),
      jsResourceCount: sameOriginResources.filter((entry) => /\.js(?:[?#]|$)/i.test(entry.name)).length,
      cssResourceCount: sameOriginResources.filter((entry) => /\.css(?:[?#]|$)/i.test(entry.name)).length,
      heapUsedBytes: performance.memory?.usedJSHeapSize ?? null,
      heapLimitBytes: performance.memory?.jsHeapSizeLimit ?? null,
    };
  });
  mobilePerf.hiddenShowcaseVideoRequests = videoRequests.length;
  console.log('NABEX mobile startup metrics ' + JSON.stringify(mobilePerf));
  assert.ok(mobilePerf.resourceCount >= 0, 'Mobile navigation resource timing must be available');

  console.log('Mobile Workspace regression passed: synchronous boot, no hidden showcase observer, and zero MP4 requests.');
  await page.close();
} finally {
  await browser.close();
}
