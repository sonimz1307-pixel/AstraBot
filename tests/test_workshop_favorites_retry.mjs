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
const nextPageTrend = {
  ...trend,
  id: 'next-page-fixture',
  slug: 'next-page-fixture',
  title: 'Когда перестарался с реализмом: продолжение',
};
const photoTrend = {
  ...trend,
  id: 'photo-fixture',
  slug: 'photo-fixture',
  title: 'Тестовая фотокарточка',
  type: 'photo',
};

const browser = await chromium.launch({
  ...(process.env.NABEX_TEST_BROWSER_CHANNEL && {channel: process.env.NABEX_TEST_BROWSER_CHANNEL}),
});
try {
  const page = await browser.newPage();
  const unexpected = [];
  let unavailable = true;
  let failedReads = 0;
  let paginatedCatalog = false;
  let pendingNextPage;
  let missingStatus = 404;
  const missingReads = [];
  let guest = false;
  let detailStatus = 200;
  const detailReads = [];
  let viewRequests = 0;
  let batchedFavorites = false;
  const favoritesReads = [];

  async function handleRequest(route) {
    const request = route.request();
    const { origin: requestOrigin, pathname, searchParams } = new URL(request.url());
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
      case '/api/trends/favorites/cards': {
        if (!batchedFavorites) return route.fulfill({status: 404, json: {}});
        const ids = searchParams.getAll('trend_id');
        const status = unavailable ? 503 : 200;
        favoritesReads.push({ids, status});
        if (unavailable) return route.fulfill({status, json: {}});
        return route.fulfill({json: ids.length ? {liked_ids: [trend.id]} : {items: [trend]}});
      }
      case '/api/trends':
        if (unavailable) {
          failedReads++;
          return route.fulfill({status: 503, json: {detail: 'Test service outage'}});
        }
        if (!paginatedCatalog) return route.fulfill({json: {items: [unavailableTrend, trend]}});
        if (searchParams.get('cursor') === '42') {
          if (pendingNextPage) await pendingNextPage;
          return route.fulfill({json: {items: [nextPageTrend]}});
        }
        if (searchParams.get('type') === 'photo') return route.fulfill({json: {items: [photoTrend]}});
        return route.fulfill({json: {items: [trend], next_cursor: 42}});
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
  }

  await page.route('**/*', handleRequest);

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

  batchedFavorites = true;
  await page.goto(origin + '/trends');
  await page.getByRole('button', {name: 'Нравится: ' + trend.title}).and(page.locator('[aria-pressed="true"]')).waitFor();
  assert.deepEqual(favoritesReads, [{ids: [unavailableTrend.id, trend.id], status: 200}]);
  assert.deepEqual(missingReads, [404, 410], 'the batched path must not read individual cards');

  favoritesReads.length = 0;
  unavailable = true;
  failedReads = 0;
  await page.goto(origin + '/trends?liked=1');
  await error.waitFor();
  unavailable = false;
  await retry.click();
  await availableLink.waitFor();
  assert.deepEqual(favoritesReads, [503, 503, 200].map(status => ({ids: [], status})));
  assert.equal(failedReads, 0, 'an unavailable favorites endpoint must not scan the catalog');
  assert.deepEqual(missingReads, [404, 410]);
  console.log('Workshop favorites: signed-in catalog likes are batched; saved cards recover without a catalog scan');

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

  await page.close();
  paginatedCatalog = true;
  const mobilePage = await browser.newPage({
    viewport: {width: 400, height: 850}, isMobile: true, hasTouch: true,
  });
  await mobilePage.route('**/*', handleRequest);
  const mobileSession = mobilePage.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/workspace/me');
  await mobilePage.goto(origin + '/trends?type=video&sort=new');
  assert.equal((await mobileSession).status(), 401);
  assert.equal(await mobilePage.evaluate(() => innerWidth), 400);
  assert.equal(await mobilePage.evaluate(() => matchMedia('(pointer: coarse)').matches), true);

  const mobileSearch = mobilePage.getByRole('searchbox', {name: 'Поиск тренда'});
  const mobileRetry = mobilePage.getByRole('button', {name: 'Повторить', exact: true});
  const mobileTimeOrigin = await mobilePage.evaluate(() => performance.timeOrigin);
  const mobileReads = [];
  mobilePage.on('response', response => {
    const url = new URL(response.url());
    if (url.pathname === '/api/trends' && url.searchParams.has('q')) {
      mobileReads.push({status: response.status(), params: Object.fromEntries(url.searchParams)});
    }
  });
  await mobileSearch.fill(query);
  unavailable = true;
  await mobileSearch.press('Enter');
  await mobileRetry.waitFor();
  const params = {sort: 'new', type: 'video', q: query};
  const failedRead = {status: 503, params};
  assert.deepEqual(mobileReads, [failedRead, failedRead]);

  unavailable = false;
  await mobileRetry.tap();
  await mobilePage.getByRole('link', {name: trend.title, exact: true}).waitFor();
  assert.deepEqual(mobileReads, [failedRead, failedRead, {status: 200, params}]);
  assert.equal(await mobileSearch.inputValue(), query);
  assert.equal(await mobilePage.getByRole('button', {name: 'Видео', exact: true}).getAttribute('aria-pressed'), 'true');
  assert.equal(await mobilePage.getByRole('combobox', {name: 'Сортировка'}).inputValue(), 'new');
  assert.equal(await mobilePage.evaluate(() => performance.timeOrigin), mobileTimeOrigin);
  assert.equal(viewRequests, 1);
  assert.deepEqual(unexpected, []);
  console.log('Workshop mobile guest catalog: two 503 responses, touch retry restores search, type and sort without reload or writes');

  const firstPageLink = mobilePage.getByRole('link', {name: trend.title, exact: true});
  const nextPageLink = mobilePage.getByRole('link', {name: nextPageTrend.title, exact: true});
  await firstPageLink.evaluate(link => { link.dataset.retained = 'true'; });
  const pageReadsStart = mobileReads.length;
  unavailable = true;
  await mobilePage.getByRole('button', {name: 'Показать ещё', exact: true}).tap();
  await mobileRetry.waitFor();
  const pageParams = {...params, cursor: '42'};
  const failedPageRead = {status: 503, params: pageParams};
  assert.deepEqual(mobileReads.slice(pageReadsStart), [failedPageRead, failedPageRead]);
  assert.equal(await firstPageLink.count(), 1);
  assert.equal(await nextPageLink.count(), 0);

  unavailable = false;
  await mobileRetry.tap();
  await nextPageLink.waitFor();
  assert.deepEqual(mobileReads.slice(pageReadsStart), [failedPageRead, failedPageRead, {status: 200, params: pageParams}]);
  assert.equal(await firstPageLink.count(), 1);
  assert.equal(await firstPageLink.getAttribute('data-retained'), 'true', 'pagination keeps the original card and media nodes');
  assert.equal(await nextPageLink.count(), 1);
  assert.equal(await mobileRetry.count(), 0);
  assert.equal(await mobilePage.evaluate(() => performance.timeOrigin), mobileTimeOrigin);
  assert.equal(viewRequests, 1);
  assert.deepEqual(unexpected, []);
  console.log('Workshop mobile catalog pagination: retry keeps existing cards and appends the same page once');

  await mobilePage.reload();
  await firstPageLink.waitFor();
  const pagination = Promise.withResolvers();
  pendingNextPage = pagination.promise;
  const isNextPage = url => new URL(url).searchParams.get('cursor') === '42';
  const staleRequest = mobilePage.waitForRequest(request => isNextPage(request.url()));
  const staleResponse = mobilePage.waitForResponse(response => isNextPage(response.url()));
  await mobilePage.getByRole('button', {name: 'Показать ещё', exact: true}).tap();
  await staleRequest;
  const photoFilter = mobilePage.getByRole('button', {name: 'Фото', exact: true});
  const photoLink = mobilePage.getByRole('link', {name: photoTrend.title, exact: true});
  try {
    await photoFilter.tap();
    await photoLink.waitFor();
  } finally {
    pagination.resolve();
  }
  await (await staleResponse).finished();
  await mobilePage.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await photoFilter.getAttribute('aria-pressed'), 'true');
  assert.equal(await photoLink.count(), 1);
  assert.equal(await nextPageLink.count(), 0);
  assert.deepEqual(unexpected, []);
  console.log('Workshop mobile catalog navigation: an older page response cannot change the newly selected filter');
} finally {
  await browser.close();
}
