import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:18437';
const site = new URL('../production/timeweb/site/', import.meta.url);
const cover = fileURLToPath(new URL('./fixtures/ya-lechu/cover.png', import.meta.url));
const clip = fileURLToPath(new URL('./fixtures/ya-lechu/preview.mp4', import.meta.url));
const bearer = 'Bearer test-workshop-session';
const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});

async function openStudio({telegram = false, sessionFailures = 0, configFailures = 0, studioAborts = 0, tokenRewards, configGate} = {}) {
  const page = await browser.newPage(telegram
    ? {viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true}
    : {viewport: {width: 1280, height: 900}});
  if (telegram) await page.addInitScript(() => {
    window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
    Object.defineProperty(AbortSignal, 'timeout', {value: undefined});
    sessionStorage.setItem('nabex:workshopTelegramSession', 'test-workshop-session');
  });
  if (studioAborts) await page.addInitScript(count => {
    const fetch = window.fetch.bind(window);
    window.studioAttempts = 0;
    window.fetch = (path, options) => {
      if (path === '/api/creator/trends' && ++window.studioAttempts <= count) {
        return Promise.reject(new DOMException('Fetch is aborted', 'AbortError'));
      }
      return fetch(path, options);
    };
  }, studioAborts);
  const sessionReads = [];
  const configReads = [];
  const mediaReads = [];
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || request.method() !== 'GET') return route.abort();
    if (url.pathname === '/trends') return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
    if (/^\/trends[\w-]*\.(?:js|css)$/.test(url.pathname)) {
      return route.fulfill({path: fileURLToPath(new URL(url.pathname.slice(1), site))});
    }
    if (url.pathname === '/api/workspace/me') {
      if (telegram) assert.equal(request.headers().authorization, bearer);
      const status = sessionReads.length < sessionFailures ? 503 : 200;
      sessionReads.push(status);
      if (status === 503) return route.fulfill({status, json: {detail: 'Временный сбой'}});
      return route.fulfill({json: {user: {id: 1001, username: 'FixtureAuthor'}}});
    }
    if (url.pathname === '/api/trends/config') {
      await configGate;
      const status = configReads.length < configFailures ? 503 : 200;
      configReads.push(status);
      return route.fulfill({status, json: status === 200
        ? {marketplace_enabled: true, creation_enabled: true, author_token_rewards_enabled: tokenRewards !== undefined}
        : {detail: 'Временный сбой'}});
    }
    if (url.pathname === '/api/creator/trends') {
      assert.equal(url.search, '');
      return route.fulfill({json: {items: [
      {id: 'hidden-example', title: 'Скрытый тренд', type: 'video', status: 'hidden', draft_status: 'published', current_version_id: 'live', cover_url: '/api/trends/assets/author-cover'},
      {id: 'published-example', title: 'Опубликованный тренд', type: 'video', status: 'published', draft_status: 'published'},
      ]}});
    }
    if (url.pathname === '/api/creator/token-rewards') {
      if (telegram) assert.equal(request.headers().authorization, bearer);
      return route.fulfill({json: {token_rewards: tokenRewards}});
    }
    if (url.pathname === '/api/trends/assets/author-cover') {
      const header = request.headers().authorization;
      mediaReads.push(header);
      if (telegram && header !== bearer) return route.fulfill({status: 401, json: {detail: 'Необходим вход'}});
      if (telegram && mediaReads.length === 1) return route.fulfill({status: 503, json: {detail: 'Временный сбой'}});
      assert.equal(url.searchParams.get('display'), 'thumb');
      return route.fulfill({path: cover});
    }
    return route.fulfill({status: 404, body: ''});
  });
  await page.goto(origin + '/trends?studio=1');
  return {page, mediaReads, sessionReads, configReads};
}

async function creatorTokenIncome() {
  for (const [tokenRewards, expected] of [
    [{credited_tokens: 3, pending_tenths: 2}, ['3', '0,2 ток.']],
    [{credited_tokens: 0, pending_tenths: 0}, ['0', '0 ток.']],
    [null, ['—', '—']],
  ]) {
    const {page} = await openStudio({telegram: true, tokenRewards});
    try {
      await page.getByText('Зачислено токенов', {exact: true}).waitFor();
      const summary = page.locator('.tw-metric');
      assert.equal(await summary.filter({hasText: 'Зачислено токенов'}).locator('strong').textContent(), expected[0]);
      assert.equal(await summary.filter({hasText: 'Накоплено долями'}).locator('strong').textContent(), expected[1]);
      assert.equal(await page.getByText('Доход', {exact: true}).count(), 0);
      assert.equal(await page.getByRole('article').getByText(/^Доход:/).filter({visible: true}).count(), 0);
      assert.equal(await page.getByText('Не удалось загрузить начисления.', {exact: false}).isVisible(), tokenRewards === null);
    } finally { await page.close(); }
  }
}

async function officeStatus() {
  const {page, mediaReads} = await openStudio();
  try {
    const hidden = page.getByRole('article').filter({hasText: 'Скрытый тренд'});
    await hidden.getByRole('heading').waitFor();
    assert.equal(await hidden.locator('.tw-card-body .tw-badge').textContent(), 'Скрыт');
    await hidden.getByRole('img', {name: 'Скрытый тренд'}).evaluate(image => image.decode());
    assert.deepEqual(mediaReads, [undefined]);
    await page.getByLabel('Статус тренда').selectOption('hidden');
    assert.deepEqual(await page.getByRole('article').getByRole('heading').allTextContents(), ['Скрытый тренд']);
    await page.getByLabel('Статус тренда').selectOption('published');
    assert.deepEqual(await page.getByRole('article').getByRole('heading').allTextContents(), ['Опубликованный тренд']);
  } finally { await page.close(); }
}

async function retrySession(telegram) {
  const {page, sessionReads} = await openStudio({telegram, sessionFailures: 3});
  try {
    const startedAt = await page.evaluate(() => performance.timeOrigin);
    assert.equal(await page.getByRole('dialog').isVisible(), false);
    const retry = page.getByRole('button', {name: 'Повторить проверку входа'});
    await retry.waitFor({timeout: 8000});
    assert.deepEqual(sessionReads, [503, 503, 503]);
    await retry.click();
    await page.getByRole('heading', {name: 'Скрытый тренд'}).waitFor();
    assert.equal(await page.getByRole('dialog').isVisible(), false);
    assert.equal(await page.evaluate(() => performance.timeOrigin), startedAt);
    assert.deepEqual(sessionReads, [503, 503, 503, 200]);
  } finally { await page.close(); }
}

async function studioWithoutConfig(telegram) {
  let releaseConfig;
  const configGate = new Promise(resolve => { releaseConfig = resolve; });
  const {page, configReads, sessionReads} = await openStudio({telegram, configFailures: 3, configGate});
  try {
    const startedAt = await page.evaluate(() => performance.timeOrigin);
    await page.getByRole('heading', {name: 'Скрытый тренд'}).waitFor({timeout: 4000});
    const filter = page.getByLabel('Статус тренда');
    await filter.selectOption('hidden');
    assert.deepEqual(configReads, []);
    assert.equal(await page.getByRole('link', {name: '+ Создать тренд'}).isVisible(), false);
    releaseConfig();
    await page.waitForEvent('response', {predicate: response =>
      new URL(response.url()).pathname === '/api/trends/config' && configReads.length === 3,
    });
    await page.getByRole('button', {name: 'Обновить статусы'}).click();
    await page.getByRole('link', {name: '+ Создать тренд'}).waitFor();
    assert.equal(await filter.inputValue(), 'hidden');
    assert.equal(await page.evaluate(() => performance.timeOrigin), startedAt);
    assert.deepEqual(configReads, [503, 503, 503, 200]);
    assert.deepEqual(sessionReads, [200]);
  } finally { releaseConfig(); await page.close(); }
}

async function retryAbortedStudio() {
  const {page, sessionReads} = await openStudio({telegram: true, studioAborts: 3});
  try {
    const startedAt = await page.evaluate(() => performance.timeOrigin);
    await page.getByText('Загрузка прервалась. Попробуйте ещё раз.', {exact: true}).waitFor({timeout: 8000});
    assert.equal(await page.evaluate(() => window.studioAttempts), 3);
    await page.getByRole('button', {name: 'Повторить', exact: true}).click();
    await page.getByRole('heading', {name: 'Скрытый тренд'}).waitFor();
    assert.equal(await page.evaluate(() => performance.timeOrigin), startedAt);
    assert.equal(await page.evaluate(() => window.studioAttempts), 4);
    assert.deepEqual(sessionReads, [200]);
  } finally { await page.close(); }
}

async function telegramCatalogDuringSignIn() {
  const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
  const publicThumbnail = '/api/trends/media/00000000-0000-4000-8000-000000000301';
  let releaseCatalog;
  const catalogWait = new Promise(resolve => { releaseCatalog = resolve; });
  const creatorReads = [];
  try {
    await page.addInitScript(() => {
      delete URLSearchParams.prototype.size;
      window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
      window.Telegram = {WebApp: {}};
    });
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/trends') return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
      if (/^\/trends[\w-]*\.(?:js|css)$/.test(url.pathname)) {
        return route.fulfill({path: fileURLToPath(new URL(url.pathname.slice(1), site))});
      }
      if (url.pathname === '/api/workspace/auth/telegram/webapp') {
        assert.equal(request.method(), 'POST');
        return route.fulfill({json: {access_token: 'test-workshop-session'}});
      }
      if (url.pathname === '/api/workspace/me') {
        assert.equal(request.headers().authorization, bearer);
        return route.fulfill({json: {user: {id: 1001, username: 'FixtureAuthor'}}});
      }
      if (url.pathname === '/api/trends/config') return route.fulfill({json: {marketplace_enabled: true}});
      if (url.pathname === '/api/trends') {
        assert.equal(request.headers()['x-nabex-workshop-surface'], 'telegram');
        await catalogWait;
        return route.fulfill({json: {items: [{
          id: 'public-example', title: 'Тренд в каталоге', type: 'photo', preview_url: publicThumbnail,
        }]}});
      }
      if (url.pathname === publicThumbnail) {
        assert.equal(url.searchParams.get('workshop_surface'), 'telegram');
        assert.equal(url.searchParams.get('display'), 'thumb');
        return route.fulfill({path: cover});
      }
      if (url.pathname === '/api/creator/trends') {
        creatorReads.push(request.headers().authorization);
        return route.fulfill({json: {items: [{id: 'draft-example', title: 'Черновик автора', type: 'video', status: 'draft'}]}});
      }
      return route.fulfill({status: 404, body: ''});
    });
    const catalogRequest = page.waitForRequest(request => new URL(request.url()).pathname === '/api/trends');
    await page.goto(origin + '/trends?sort=new#tgWebAppPlatform=ios&tgWebAppData=fixture');
    await catalogRequest;
    await page.waitForFunction(() => !location.hash.includes('tgWebAppData'));
    const thumbnailRequest = page.waitForRequest(request => new URL(request.url()).pathname === publicThumbnail);
    releaseCatalog();
    await page.getByRole('heading', {name: 'Тренд в каталоге'}).waitFor({timeout: 6000});
    await thumbnailRequest;
    const timings = await page.evaluate(() => performance.getEntriesByName('nabex.workshop.catalog.first.telegram')
      .map(entry => entry.duration));
    assert.equal(timings.length, 1);
    assert.ok(timings[0] > 0);
    assert.equal(new URL(page.url()).searchParams.get('sort'), 'new');
    assert.equal(await page.evaluate(() => new URLSearchParams('type=photo').size), undefined);

    const filters = [
      ['Фото', {type: 'photo'}],
      ['Для двоих', {type: 'photo', collection: 'for-two'}],
      ['Портреты', {type: 'photo', collection: 'portraits'}],
      ['Зима', {type: 'photo', collection: 'winter'}],
      ['Можно запустить', {type: 'photo', collection: 'winter', launchable: '1'}],
      ['Все', {}],
    ];
    for (const [name, expected] of filters) {
      const nextCatalogRequest = page.waitForRequest(request => new URL(request.url()).pathname === '/api/trends');
      await page.getByRole('button', {name, exact: true}).tap();
      const request = await nextCatalogRequest;
      const url = new URL(request.url());
      assert.deepEqual(Object.fromEntries(url.searchParams), {sort: 'new', ...expected}, name);
      await page.locator('#tw-app[aria-busy="false"]').waitFor({timeout: 6000});
    }

    await page.getByRole('link', {name: 'Мои тренды'}).click();
    await page.getByRole('heading', {name: 'Черновик автора'}).waitFor({timeout: 6000});
    assert.deepEqual(creatorReads, [bearer]);
  } finally {
    releaseCatalog();
    await page.close();
  }
}

async function telegramThumbnail() {
  const {page, mediaReads} = await openStudio({telegram: true});
  try {
    const hidden = page.getByRole('article').filter({hasText: 'Скрытый тренд'});
    await hidden.getByRole('button', {name: 'Повторить загрузку'}).click();
    const image = hidden.getByRole('img', {name: 'Скрытый тренд'});
    await page.waitForFunction(() => [...document.images].some(image => image.alt === 'Скрытый тренд' && image.naturalWidth > 0));
    await image.evaluate(element => element.decode());
    assert.deepEqual(mediaReads, [bearer, bearer]);
    assert.match(await image.getAttribute('src'), /^blob:/);
  } finally { await page.close(); }
}

async function telegramPrivateVideo() {
  const page = await browser.newPage();
  const requests = [];
  try {
    await page.route(origin + '/protected-preview', route => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: '<main></main><script src="/trends-media.js"></script>',
    }));
    await page.route(origin + '/trends-media.js', route => route.fulfill({
      path: fileURLToPath(new URL('trends-media.js', site)),
    }));
    await page.route(origin + '/api/trends/assets/preview', route => {
      requests.push(route.request().headers().authorization);
      return route.fulfill({path: clip, contentType: 'video/mp4'});
    });
    await page.goto(origin + '/protected-preview');
    await page.evaluate(() => {
      window.NabexTrendMedia.setPrivateAssetSession(() => 'test-workshop-session');
      document.querySelector('main').innerHTML = window.NabexTrendMedia.video('/api/trends/assets/preview');
    });
    await page.waitForFunction(() => document.querySelector('video').readyState >= 2);
    const source = await page.locator('video').evaluate(async video => {
      video.muted = true;
      video.playbackRate = 4;
      const ended = new Promise(resolve => video.addEventListener('ended', resolve, {once: true}));
      await video.play();
      await ended;
      const source = video.src;
      video.closest('.tw-media').remove();
      return source;
    });
    assert.match(source, /^blob:/);
    assert.deepEqual(requests, [bearer]);
    assert.equal(await page.evaluate(url => fetch(url).then(() => true, () => false), source), false);
  } finally { await page.close(); }
}

async function telegramBackLink() {
  const page = await browser.newPage();
  try {
    await page.addInitScript(() => {
      window.Telegram = {WebApp: {BackButton: {onClick() {}, show() {}, hide() {}}}};
      sessionStorage.setItem('nabex-workshop-catalog-return', JSON.stringify({
        catalogUrl: '/trends?type=video&sort=new', detailPath: '/trend/example', scrollY: 260,
      }));
    });
    await page.route(origin + '/trend/example', route => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: '<main id="tw-app"><a class="tw-trend-back" href="/trends">Все тренды</a></main><script defer src="/trends-telegram-nav.js"></script>',
    }));
    await page.route(origin + '/trends-telegram-nav.js', route => route.fulfill({
      path: fileURLToPath(new URL('trends-telegram-nav.js', site)),
    }));
    await page.goto(origin + '/trend/example#tgWebAppPlatform=android');
    const previous = `${origin}/trends?type=video&sort=new&tg_catalog_return=1`;
    const back = page.getByRole('link', {name: 'Все тренды'});
    assert.equal(await back.getAttribute('href'), previous);
    await page.locator('#tw-app').evaluate(app => {
      app.innerHTML = '<a class="tw-trend-back" href="/trends">Все тренды</a><h1>Карточка загружена</h1>';
    });
    assert.equal(await back.getAttribute('href'), previous);
  } finally { await page.close(); }
}

try {
  const scenarios = [
    ['creator token income and fractional remainder', creatorTokenIncome],
    ['hidden publication and filter', officeStatus],
    ['browser login retries in place after three failed reads', () => retrySession(false)],
    ['iOS Telegram retries in place without a native timeout helper', () => retrySession(true)],
    ['website author cards do not wait for settings', () => studioWithoutConfig(false)],
    ['iOS Telegram author cards do not wait for settings or require a new login', () => studioWithoutConfig(true)],
    ['iOS Telegram retries aborted author-list reads without signing in again', retryAbortedStudio],
    ['Telegram sign-in and catalog filters work without URLSearchParams.size', telegramCatalogDuringSignIn],
    ['Telegram thumbnail retry without cookies', telegramThumbnail],
    ['Telegram private MP4 and blob cleanup', telegramPrivateVideo],
    ['Telegram back link after a new render', telegramBackLink],
  ];
  const failures = [];
  for (const [name, scenario] of scenarios) {
    try {
      await scenario();
      console.log(`PASS: ${name}`);
    } catch (error) {
      failures.push(error);
      console.error(`FAIL: ${name}\n${error.message}`);
    }
  }
  assert.equal(failures.length, 0, 'Workshop web and Telegram regressions');
} finally {
  await browser.close();
}
