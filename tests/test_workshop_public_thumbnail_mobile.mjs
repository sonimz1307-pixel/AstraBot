import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:18433';
const site = new URL('../production/timeweb/site/', import.meta.url);
const cover = fileURLToPath(new URL('./fixtures/ya-lechu/cover.png', import.meta.url));
const thumbnailPath = '/api/trends/media/00000000-0000-4000-8000-000000000301';
const thumbnail = `${origin}${thumbnailPath}?workshop_surface=web&display=thumb`;
const card = {
  id: '00000000-0000-4000-8000-000000000201',
  title: 'Встреча с собой',
  type: 'video',
  status: 'published',
  available: true,
  cover_url: thumbnailPath,
};

const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});
try {
  const page = await browser.newPage({
    viewport: {width: 400, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block',
  });
  const statuses = [];
  const unexpected = [];
  let thumbnailRequests = 0;
  let catalogRequests = 0;
  let pageLoads = 0;
  let allowThumbnail = false;
  let catalogStarted;
  const firstCatalog = new Promise(resolve => { catalogStarted = resolve; });

  page.on('response', response => {
    if (response.url() === thumbnail) statuses.push(response.status());
  });
  await page.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || request.method() !== 'GET') {
      unexpected.push(`${request.method()} ${url.pathname}`);
      return route.abort();
    }
    if (url.pathname === thumbnailPath) {
      assert.equal(url.href, thumbnail);
      thumbnailRequests++;
      if (!allowThumbnail) {
        return route.fulfill({status: 503, json: {detail: 'Temporary thumbnail read failure'}});
      }
      return route.fulfill({path: cover});
    }
    if (url.pathname === '/api/workspace/me') return route.fulfill({status: 401, json: {detail: 'Guest'}});
    if (url.pathname === '/api/trends/config') return route.fulfill({json: {marketplace_enabled: true}});
    if (url.pathname === '/api/trends') {
      assert.equal(request.headers()['x-nabex-workshop-surface'], 'web');
      catalogRequests++;
      catalogStarted();
      return route.fulfill({json: {items: [card]}});
    }
    if (url.pathname === '/trends') {
      pageLoads++;
      return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
    }
    if (/^\/trends[\w-]*\.(js|css)$/.test(url.pathname)) {
      return route.fulfill({path: fileURLToPath(new URL(url.pathname.slice(1), site))});
    }
    return route.fulfill({status: 404, body: ''});
  });

  await page.route('**/trends.js?*', async route => {
    // The default catalog request must start independently of the main script.
    await firstCatalog;
    return route.fallback();
  });
  await page.goto(origin + '/trends');
  const tile = page.getByRole('article').filter({has: page.getByRole('heading', {name: card.title, exact: true})});
  const image = tile.getByRole('img', {name: card.title, exact: true});
  await image.scrollIntoViewIfNeeded();
  const retry = tile.getByRole('button', {name: 'Повторить загрузку', exact: true});
  await retry.waitFor();
  const timings = await page.evaluate(() => performance.getEntriesByName('nabex.workshop.catalog.first.web')
    .map(entry => entry.duration));
  assert.equal(timings.length, 1);
  assert.ok(timings[0] > 0);
  assert.deepEqual(statuses, [503, 503, 503]);

  allowThumbnail = true;
  await retry.tap();
  await retry.waitFor({state: 'hidden'});
  assert.ok(await image.evaluate(async element => {
    await element.decode();
    return element.naturalWidth > 0;
  }));
  assert.deepEqual(statuses, [503, 503, 503, 200]);
  assert.equal(thumbnailRequests, 4);
  assert.equal(catalogRequests, 1);
  assert.equal(pageLoads, 1);
  assert.deepEqual(unexpected, []);
  console.log('Mobile Edge: the public thumbnail recovered after 503 on tap without reloading or writes.');
} finally {
  await browser.close();
}
