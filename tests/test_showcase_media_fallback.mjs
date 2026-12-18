import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const [indexSource, appSource, mediaSource, cssSource] = await Promise.all([
  readFile(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/nabex-showcase-media.js', import.meta.url), 'utf8'),
  readFile(new URL('../web_workspace_frontend/styles.css', import.meta.url), 'utf8'),
]);

const videoTags = Array.from(indexSource.matchAll(/<video\b[^>]*>/g), (match) => match[0]);
assert.equal(videoTags.length, 15, 'All 15 showcase videos must remain present');
assert.ok(videoTags.every((tag) => /\sdata-showcase-src=/.test(tag) && /\spreload="none"/i.test(tag)),
  'All showcase videos must retain lazy source URLs and preload=none');
assert.match(appSource, /import\('\.\/nabex-showcase-media\.js'\)/, 'Showcase media must be dynamically imported');
assert.ok(!appSource.includes('NABEX_SHOWCASE_FALLBACK_V1'), 'Showcase media implementation must not remain in the startup bundle');
assert.ok(mediaSource.includes('NABEX_SHOWCASE_FALLBACK_V1'), 'The media fallback state handler must live in the lazy module');
assert.match(mediaSource, /addEventListener\('loadeddata', markReady\)/);
assert.match(mediaSource, /addEventListener\('canplay', markReady\)/);
assert.match(mediaSource, /addEventListener\('error', markFailed\)/);
assert.match(cssSource, /\.showcase-video\s*\{[^}]*opacity:\s*0;[^}]*background:\s*transparent;/s);
assert.match(cssSource, /\.showcase-video\.showcase-video--ready\s*\{[^}]*opacity:\s*1;/s);
assert.ok(cssSource.includes('.hero-stack-card--video') && cssSource.includes('linear-gradient'),
  'Existing NABEX category gradients must remain as the no-video fallback');

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.body.classList.contains('showcase-view'), { timeout: 10000 });
  await page.waitForFunction(() => document.querySelector('.hero-stack-card--video video')?.dataset.showcaseFallbackBound === 'true', { timeout: 10000 });

  const states = await page.evaluate(() => {
    const video = document.querySelector('.hero-stack-card--video video');
    const card = video?.closest('.hero-stack-card--video');
    if (!video || !card) throw new Error('Hero VIDEO showcase card not found');
    video.style.transition = 'none';
    const opacity = () => getComputedStyle(video).opacity;
    const before = opacity();
    video.dispatchEvent(new Event('loadeddata'));
    const loaded = opacity();
    video.dispatchEvent(new Event('error'));
    const failed = opacity();
    return {
      before,
      loaded,
      failed,
      fallbackBackground: getComputedStyle(card).backgroundImage,
      fallbackBound: video.dataset.showcaseFallbackBound,
    };
  });

  assert.equal(states.fallbackBound, 'true', 'The visible showcase video must have fallback event handlers');
  assert.equal(states.before, '0', 'The video must remain hidden before its first frame');
  assert.equal(states.loaded, '1', 'A loaded video frame must reveal the video');
  assert.equal(states.failed, '0', 'A failed video must return to the visible card fallback');
  assert.ok(states.fallbackBackground.includes('linear-gradient'), 'The NABEX category gradient must remain visible behind failed media');

  const mobilePage = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const mobileModuleRequests = [];
  mobilePage.on('request', (request) => {
    if (request.url().endsWith('/nabex-showcase-media.js')) mobileModuleRequests.push(request.url());
  });
  await mobilePage.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await mobilePage.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await mobilePage.waitForFunction(() => document.body.classList.contains('workspace-view'), { timeout: 10000 });
  await mobilePage.waitForTimeout(300);
  assert.equal(mobileModuleRequests.length, 0, 'Mobile Workspace startup must not request the showcase media module');
  await mobilePage.close();

  console.log('Showcase media fallback passed: dynamic module loads on desktop showcase; mobile Workspace skips it; fallback remains intact.');
} finally {
  await browser.close();
}
