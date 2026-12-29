import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:18432';
const site = new URL('../production/timeweb/site/', import.meta.url);
const media = new URL('./fixtures/ya-lechu/', import.meta.url);
const trend = {
  id: 'f0573486-483e-5a89-8d2e-9a98430de16f', slug: 'ya-lechu',
  title: 'Я лечу', type: 'video', price_tokens: 13, available: false,
  generation_allowed: false, generation_paused: false,
  cover_url: '/api/trends/media/cover', preview_url: '/api/trends/media/preview',
};
const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});
let releasePoster;
let releasePreview;
const posterGate = new Promise(resolve => { releasePoster = resolve; });
const previewGate = new Promise(resolve => { releasePreview = resolve; });
try {
  const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
  const unexpected = [];
  let catalogReads = 0;
  let detailReads = 0;
  let previewReads = 0;
  let holdDetailPoster = false;
  await page.route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const p = url.pathname;
    if (url.origin === origin && p === '/api/trends/' + trend.id + '/view' && req.method() === 'POST')
      return route.fulfill({json: {recorded: false}});
    if (url.origin !== origin || req.method() !== 'GET') {
      unexpected.push(req.method() + ' ' + p);
      return route.abort();
    }
    if (p === '/api/workspace/me') return route.fulfill({status: 401, json: {}});
    if (p === '/api/trends/config') return route.fulfill({json: {marketplace_enabled: true}});
    if (p === '/api/trends') {
      if (++catalogReads === 1) return route.fulfill({status: 503});
      return route.fulfill({json: {items: [trend]}});
    }
    if (p === '/api/trends/ya-lechu') {
      if (++detailReads === 1) return route.fulfill({status: 503});
      return route.fulfill({json: trend});
    }
    if (p === trend.cover_url && holdDetailPoster) await posterGate;
    if (p === trend.preview_url && ++previewReads === 1) {
      await previewGate;
      return route.abort();
    }
    if (p === trend.cover_url || p === trend.preview_url)
      return route.fulfill({path: fileURLToPath(new URL(p === trend.cover_url ? 'cover.png' : 'preview.mp4', media))});
    if (p === '/trends' || p === '/trend/ya-lechu') return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
    if (/^\/trends[\w-]*\.(js|css)$/.test(p)) return route.fulfill({path: fileURLToPath(new URL(p.slice(1), site))});
    return route.fulfill({status: 404, body: ''});
  });
  async function checkPlayback() {
    await page.waitForFunction(() => {
      const video = document.querySelector('video');
      return video && !video.error && video.currentTime > 0.5 && video.videoWidth === 720 && video.videoHeight === 1280;
    });
  }
  await page.goto(origin + '/trends');
  const card = page.locator('article').filter({has: page.getByRole('link', {name: trend.title, exact: true})});
  await card.getByText('13 ток.', {exact: true}).waitFor();
  await page.getByRole('link', {name: 'Войти', exact: true}).waitFor();
  const cover = card.getByRole('img', {name: trend.title, exact: true});
  await cover.scrollIntoViewIfNeeded();
  await cover.waitFor();
  await page.waitForFunction(img => img.complete && img.naturalWidth === 941, await cover.elementHandle());
  await page.clock.install();
  const navigationStart = await page.evaluate(() => performance.timeOrigin);
  const firstPreview = page.waitForRequest(request => new URL(request.url()).pathname === trend.preview_url);
  await card.getByRole('button', {name: 'Смотреть видео: Я лечу'}).tap();
  await firstPreview;
  const retryPreview = card.getByRole('button', {name: 'Повторить загрузку'});
  await page.clock.fastForward(11000);
  await retryPreview.waitFor({timeout: 2000});
  releasePreview();
  await retryPreview.tap();
  await checkPlayback();
  await page.waitForFunction(() => document.querySelector('video')?.ended);
  assert.equal(await page.evaluate(() => performance.timeOrigin), navigationStart);
  assert.ok(previewReads > 1);
  holdDetailPoster = true;
  await card.getByRole('link', {name: trend.title, exact: true}).tap();
  await page.getByRole('heading', {name: trend.title, exact: true}).waitFor();
  await page.getByRole('link', {name: 'Войти', exact: true}).waitFor();
  await page.getByText('Стоимость одного запуска — 13 токенов', {exact: true}).waitFor();
  await page.getByText('Запуск доступен только участникам пилота.', {exact: true}).waitFor();
  assert.equal(await page.locator('#tw-generate').count(), 0);
  await page.waitForFunction(() => document.querySelector('video')?.poster.includes('/api/trends/media/cover'));
  const player = page.locator('video');
  await player.waitFor();
  await player.evaluate(video => video.play());
  await checkPlayback();
  await page.waitForFunction(() => document.querySelector('video')?.ended);
  releasePoster();
  assert.equal(catalogReads, 2);
  assert.equal(detailReads, 2);
  assert.deepEqual(unexpected, []);
  console.log('Ya lechu: catalog and detail retry 503, stalled catalog MP4 plays to the end after retry, detail MP4 plays with a pending poster, launch stays closed.');
} finally {
  releasePoster();
  releasePreview();
  await browser.close();
}
