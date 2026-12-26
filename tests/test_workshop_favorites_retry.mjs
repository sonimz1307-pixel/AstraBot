import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const { chromium } = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:18432';
const site = new URL('../production/timeweb/site/', import.meta.url);
const trend = {
  id: 'workshop-retry-fixture',
  slug: 'workshop-retry-fixture',
  title: 'Когда перестарался с реализмом',
  type: 'video',
  liked: true,
  likes_count: 1,
};
const unavailableTrend = {
  ...trend,
  id: 'unavailable-trend-fixture',
  slug: 'unavailable-trend-fixture',
  title: 'Недоступный тренд',
};

const browser = await chromium.launch({
  ...(process.env.NABEX_TEST_BROWSER_CHANNEL && {channel: process.env.NABEX_TEST_BROWSER_CHANNEL}),
});
try {
  const page = await browser.newPage();
  const unexpected = [];
  let unavailable = true;
  let failedReads = 0;
  let missingStatus = 404;
  const missingReads = [];

  await page.route('**/*', async route => {
    const request = route.request();
    const { origin: requestOrigin, pathname } = new URL(request.url());
    if (requestOrigin !== origin || request.method() !== 'GET') {
      unexpected.push(request.method() + ' ' + request.url());
      return route.abort();
    }
    switch (pathname) {
      case '/trends':
        return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
      case '/api/workspace/me':
        return route.fulfill({json: {user: {id: 'test-account'}}});
      case '/api/trends/config':
        return route.fulfill({json: {marketplace_enabled: true}});
      case '/api/trends':
        if (!unavailable) return route.fulfill({json: {items: [unavailableTrend, trend]}});
        failedReads++;
        return route.fulfill({status: 503, json: {detail: 'Test service outage'}});
      case '/api/trends/workshop-retry-fixture':
        return route.fulfill({json: trend});
      case '/api/trends/unavailable-trend-fixture':
        missingReads.push(missingStatus);
        return route.fulfill({status: missingStatus, json: {detail: 'Test unavailable trend'}});
    }
    if (/^\/trends[\w-]*\.(css|js)$/.test(pathname)) {
      return route.fulfill({path: fileURLToPath(new URL(pathname.slice(1), site))});
    }
    return route.fulfill({status: 404, body: ''});
  });

  await page.goto(origin + '/trends?liked=1');
  const error = page.getByRole('heading', {name: 'Не удалось загрузить', exact: true});
  const retry = page.getByRole('button', {name: 'Повторить', exact: true});
  await error.waitFor();
  const timeOrigin = await page.evaluate(() => performance.timeOrigin);
  assert.equal(failedReads, 2);
  await retry.click();
  await error.waitFor();
  assert.equal(failedReads, 4);
  assert.equal(await retry.isEnabled(), true);

  unavailable = false;
  await retry.click();
  const availableLink = page.getByRole('link', {name: trend.title, exact: true});
  const unavailableLink = page.getByRole('link', {name: unavailableTrend.title, exact: true});
  await availableLink.waitFor();
  assert.equal(await page.evaluate(() => performance.timeOrigin), timeOrigin);
  assert.equal(await unavailableLink.count(), 0);
  assert.deepEqual(missingReads, [404]);

  missingStatus = 410;
  await page.reload();
  await availableLink.waitFor();
  assert.equal(await unavailableLink.count(), 0);
  assert.deepEqual(missingReads, [404, 410]);
  assert.deepEqual(unexpected, []);
  console.log('Workshop favorites: repeated 503, same-page recovery, 404/410 skipped, read-only requests');
} finally {
  await browser.close();
}
