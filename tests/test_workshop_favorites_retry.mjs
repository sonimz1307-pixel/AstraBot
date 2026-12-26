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
  let guest = false;
  let detailStatus = 200;
  const detailReads = [];
  let viewRequests = 0;

  await page.route('**/*', async route => {
    const request = route.request();
    const { origin: requestOrigin, pathname } = new URL(request.url());
    if (guest && requestOrigin === origin && pathname === `/api/trends/${trend.id}/view` && request.method() === 'POST') {
      viewRequests++;
      return route.fulfill({json: {recorded: false}});
    }
    if (requestOrigin !== origin || request.method() !== 'GET') {
      unexpected.push(request.method() + ' ' + request.url());
      return route.abort();
    }
    switch (pathname) {
      case '/trends':
      case '/trend/workshop-retry-fixture':
        return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
      case '/api/workspace/me':
        if (guest) return route.fulfill({status: 401, json: {detail: 'Test guest session'}});
        return route.fulfill({json: {user: {id: 'test-account'}}});
      case '/api/trends/config':
        return route.fulfill({json: {marketplace_enabled: true}});
      case '/api/trends':
        if (!unavailable) return route.fulfill({json: {items: [unavailableTrend, trend]}});
        failedReads++;
        return route.fulfill({status: 503, json: {detail: 'Test service outage'}});
      case '/api/trends/workshop-retry-fixture':
        if (guest) detailReads.push(detailStatus);
        return route.fulfill({status: detailStatus, json: detailStatus === 200 ? {
          ...trend, generation_paused: true,
        } : {detail: 'Test trend read failure'}});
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
  const readyRetry = retry.and(page.locator(':enabled'));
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

  guest = true;
  unavailable = true;
  failedReads = 0;
  await page.goto(origin + '/trends?type=video');
  await retry.waitFor();
  assert.equal(failedReads, 2);
  const catalogTimeOrigin = await page.evaluate(() => performance.timeOrigin);
  await retry.click();
  await readyRetry.waitFor();
  assert.equal(failedReads, 4);
  assert.equal(await retry.isEnabled(), true);
  unavailable = false;
  await retry.click();
  await availableLink.waitFor();
  assert.equal(await page.evaluate(() => performance.timeOrigin), catalogTimeOrigin);
  assert.equal(new URL(page.url()).searchParams.get('type'), 'video');
  assert.equal(viewRequests, 0);

  async function recoverCatalogAfter(change, expectedParams) {
    const readsBeforeChange = failedReads;
    unavailable = true;
    await change();
    await readyRetry.waitFor();
    assert.equal(failedReads, readsBeforeChange + 2);
    unavailable = false;
    const catalogResponse = page.waitForResponse(response =>
      new URL(response.url()).pathname === '/api/trends');
    await retry.click();
    const response = await catalogResponse;
    assert.equal(response.status(), 200);
    assert.deepEqual(Object.fromEntries(new URL(response.url()).searchParams), expectedParams);
    await availableLink.waitFor();
    assert.equal(await page.evaluate(() => performance.timeOrigin), catalogTimeOrigin);
  }

  const sort = page.getByRole('combobox', {name: 'Сортировка'});
  const search = page.getByRole('searchbox', {name: 'Поиск тренда'});
  const allTypes = page.getByRole('button', {name: 'Все', exact: true});
  const query = 'Когда перестарался';
  await recoverCatalogAfter(() => sort.selectOption('new'), {sort: 'new', type: 'video'});
  assert.equal(await sort.inputValue(), 'new');
  await recoverCatalogAfter(async () => {
    await search.fill(query);
    await search.press('Enter');
  }, {sort: 'new', type: 'video', q: query});
  assert.equal(await search.inputValue(), query);
  await recoverCatalogAfter(() => allTypes.click(), {sort: 'new', q: query});
  assert.equal(await allTypes.getAttribute('aria-pressed'), 'true');
  assert.equal(await sort.inputValue(), 'new');
  assert.equal(await search.inputValue(), query);
  assert.equal(viewRequests, 0);
  console.log('Workshop catalog controls: sorting, search and type recover after 503 with the selected parameters');

  detailStatus = 503;
  await availableLink.click();
  await retry.waitFor();
  assert.deepEqual(detailReads, [503, 503]);
  const detailTimeOrigin = await page.evaluate(() => performance.timeOrigin);
  await retry.click();
  await readyRetry.waitFor();
  assert.deepEqual(detailReads, [503, 503, 503, 503]);
  assert.equal(await retry.isEnabled(), true);
  assert.equal(viewRequests, 0);
  detailStatus = 200;
  const view = page.waitForResponse(response =>
    new URL(response.url()).pathname === `/api/trends/${trend.id}/view`);
  await retry.click();
  await page.getByRole('heading', {name: trend.title, exact: true}).waitFor();
  assert.equal((await view).status(), 200);
  assert.equal(viewRequests, 1);
  assert.equal(await page.evaluate(() => performance.timeOrigin), detailTimeOrigin);

  detailStatus = 404;
  await page.reload();
  await page.getByRole('heading', {name: 'Этот тренд недоступен', exact: true}).waitFor();
  assert.deepEqual(detailReads, [503, 503, 503, 503, 200, 404]);
  assert.equal(await retry.count(), 0);
  assert.equal(viewRequests, 1);
  assert.deepEqual(unexpected, []);
  console.log('Workshop guest catalog and detail: repeated 503, same-page recovery, terminal 404, no writes during outages');
} finally {
  await browser.close();
}
