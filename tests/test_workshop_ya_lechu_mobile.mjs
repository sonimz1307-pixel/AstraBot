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
try {
  const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
  const unexpected = [];
  await page.route('**/*', route => {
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
    if (p === '/api/trends') return route.fulfill({json: {items: [trend]}});
    if (p === '/api/trends/ya-lechu') return route.fulfill({json: trend});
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
  await card.getByRole('button', {name: 'Смотреть видео: Я лечу'}).tap();
  await checkPlayback();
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
  assert.deepEqual(unexpected, []);
  console.log('Ya lechu: mobile guest price, cover, MP4 playback and closed launch passed.');
} finally {
  await browser.close();
}
