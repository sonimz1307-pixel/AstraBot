import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:18432';
const site = new URL('../production/timeweb/site/', import.meta.url);
const cover = fileURLToPath(new URL('./fixtures/ya-lechu/cover.png', import.meta.url));
const cards = ['Встреча с собой', 'Я лечу', 'Когда перестарался с реализмом'].map((title, index) => ({
  id: String(index + 1),
  title,
  type: 'video',
  status: 'published',
  cover_url: '/api/trends/assets/cover-' + (index + 1),
}));

const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});
try {
  const page = await browser.newPage({
    viewport: {width: 400, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block',
  });
  const sessionStatuses = [];
  const thumbnailStatuses = new Map();
  const unexpected = [];
  let studioRequests = 0;
  let pageLoads = 0;
  await page.route('**/*', route => {
    const request = route.request();
    const {origin: requestOrigin, pathname, search} = new URL(request.url());
    if (requestOrigin !== origin || request.method() !== 'GET') {
      unexpected.push(request.method() + ' ' + pathname);
      return route.abort();
    }
    if (pathname === '/api/workspace/me') {
      const status = sessionStatuses.length === 0 ? 503 : 200;
      sessionStatuses.push(status);
      return route.fulfill({status, json: status === 503 ? {detail: 'Temporary account read failure'} : {
        user: {id: 1001, username: 'FixtureAuthor'},
      }});
    }
    if (pathname === '/api/trends/config') {
      return route.fulfill({json: {marketplace_enabled: true, creation_enabled: true}});
    }
    if (pathname === '/api/creator/trends') {
      studioRequests++;
      assert.deepEqual(sessionStatuses, [503, 200]);
      return route.fulfill({json: {items: cards}});
    }
    const card = cards.find(item => item.cover_url === pathname);
    if (card) {
      assert.equal(search, '?display=thumb');
      const statuses = thumbnailStatuses.get(pathname) || [];
      const status = statusForThumbnail(card, statuses);
      statuses.push(status);
      thumbnailStatuses.set(pathname, statuses);
      if (status === 503) return route.fulfill({status, json: {detail: 'Temporary thumbnail read failure'}});
      return route.fulfill({path: cover});
    }
    if (pathname === '/trends') {
      pageLoads++;
      return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
    }
    if (/^\/trends[\w-]*\.(js|css)$/.test(pathname)) {
      return route.fulfill({path: fileURLToPath(new URL(pathname.slice(1), site))});
    }
    return route.fulfill({status: 404, body: ''});
  });

  function statusForThumbnail(card, statuses) {
    return card === cards[2] || statuses.length ? 200 : 503;
  }

  await page.goto(origin + '/trends?studio=1');
  await page.getByRole('link', {name: 'Мой Nabex', exact: true}).waitFor();
  await page.getByRole('heading', {name: 'Мои тренды', exact: true}).waitFor();
  assert.equal(await page.getByRole('dialog').isVisible(), false);

  for (const card of cards) {
    const tile = page.getByRole('article').filter({has: page.getByRole('heading', {name: card.title, exact: true})});
    const image = tile.getByRole('img', {name: card.title, exact: true});
    await image.scrollIntoViewIfNeeded();
    if (card !== cards[2]) {
      const retry = tile.getByRole('button', {name: 'Повторить загрузку'});
      await retry.waitFor();
      assert.deepEqual(thumbnailStatuses.get(card.cover_url), [503]);
      await retry.tap();
      await retry.waitFor({state: 'hidden'});
    }
    await image.waitFor({state: 'visible'});
    assert.ok(await image.evaluate(async element => {
      await element.decode();
      return element.naturalWidth > 0;
    }));
    assert.deepEqual(thumbnailStatuses.get(card.cover_url), card === cards[2] ? [200] : [503, 200]);
  }
  assert.equal(studioRequests, 1);
  assert.equal(pageLoads, 1);
  assert.deepEqual(unexpected, []);
  console.log('Mobile Edge: session recovered after 503; two author covers recovered on tap; no navigation or writes.');
} finally {
  await browser.close();
}
