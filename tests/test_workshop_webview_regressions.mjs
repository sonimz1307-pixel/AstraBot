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

async function openStudio({telegram = false, unavailable = false} = {}) {
  const page = await browser.newPage(telegram
    ? {viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true}
    : {viewport: {width: 1280, height: 900}});
  if (telegram) await page.addInitScript(() => {
    window.TelegramWebviewProxy = {postEvent() {}};
    sessionStorage.setItem('nabex:workshopTelegramSession', 'test-workshop-session');
  });
  let reads = 0;
  const mediaReads = [];
  await page.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || request.method() !== 'GET') return route.abort();
    if (url.pathname === '/trends') return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
    if (/^\/trends[\w-]*\.(?:js|css)$/.test(url.pathname)) {
      return route.fulfill({path: fileURLToPath(new URL(url.pathname.slice(1), site))});
    }
    if (url.pathname === '/api/workspace/me') {
      if (unavailable && ++reads <= 2) return route.fulfill({status: 503, json: {detail: 'Временный сбой'}});
      if (telegram) assert.equal(request.headers().authorization, bearer);
      return route.fulfill({json: {user: {id: 1001, username: 'FixtureAuthor'}}});
    }
    if (url.pathname === '/api/trends/config') return route.fulfill({json: {marketplace_enabled: true, creation_enabled: true}});
    if (url.pathname === '/api/creator/trends') return route.fulfill({json: {items: [
      {id: 'hidden-example', title: 'Скрытый тренд', type: 'video', status: 'hidden', draft_status: 'published', current_version_id: 'live', cover_url: '/api/trends/assets/author-cover'},
      {id: 'published-example', title: 'Опубликованный тренд', type: 'video', status: 'published', draft_status: 'published'},
    ]}});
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
  return {page, mediaReads};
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
  const {page} = await openStudio({telegram, unavailable: true});
  try {
    assert.equal(await page.getByRole('dialog').isVisible(), false);
    const retry = page.getByRole('button', {name: 'Повторить проверку входа'});
    await retry.waitFor({timeout: 3500});
    await retry.click();
    await page.getByRole('heading', {name: 'Скрытый тренд'}).waitFor();
    assert.equal(await page.getByRole('dialog').isVisible(), false);
  } finally { await page.close(); }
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
    ['hidden publication and filter', officeStatus],
    ['browser login read failed twice', () => retrySession(false)],
    ['Telegram login read failed twice', () => retrySession(true)],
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
