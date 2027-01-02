import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {runInNewContext} from 'node:vm';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = new URL(process.argv[2]).origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const {initData, otherSession, cookieName} = JSON.parse(readFileSync(0, 'utf8'));
const workspace = readFileSync(new URL('../production/timeweb/site/app.js', import.meta.url), 'utf8');
const logout = workspace.match(/^async function logoutWorkspace\(\) \{[\s\S]*?^\}/m)[0];
const sessionKey = 'nabex:workshopTelegramSession';
for (const storageBlocked of [false, true]) {
  const keys = new Set([sessionKey, 'unrelated-session']);
  const state = {authToken: '', me: {}, balanceHistory: {}, authUi: {}, siteBuilder: {}};
  let rendered = false;
  await runInNewContext(logout + '\nlogoutWorkspace()', {
    state,
    sessionStorage: {removeItem(key) {
      if (storageBlocked) throw new Error('Storage blocked');
      keys.delete(key);
    }},
    localStorage: {removeItem() {}},
    saveState() {}, resetPartnerSession() {}, setTimeout() {},
    render() { rendered = true; },
  });
  assert.equal(keys.has(sessionKey), storageBlocked);
  assert.equal(keys.has('unrelated-session'), true);
  assert.equal(state.me, null);
  assert.equal(rendered, true);
}
console.log('Workspace logout clears the Workshop fallback session and tolerates blocked sessionStorage.');

const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});

try {
  const switchPage = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
  const authPath = '/api/workspace/auth/telegram/webapp';
  const logoutPath = '/api/workspace/logout';
  const legalPath = '/api/workspace/legal/accept-current';
  const switchPosts = [];
  let failLogout = true;
  await switchPage.context().addCookies([{name: cookieName, value: otherSession, url: origin}]);
  await switchPage.addInitScript(({sessionKey, otherSession}) => {
    window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
    sessionStorage.setItem(sessionKey, otherSession);
    localStorage.setItem('astrabot:authToken', otherSession);
    localStorage.setItem('astrabot:me', 'old account');
    localStorage.setItem('astrabot:partnerState', 'old state');
  }, {sessionKey, otherSession});
  await switchPage.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (request.method() === 'POST') switchPosts.push(url.pathname);
    if (url.pathname === logoutPath && failLogout) {
      failLogout = false;
      return route.fulfill({status: 503, json: {detail: 'Выход временно недоступен'}});
    }
    if ([authPath, legalPath].includes(url.pathname)) {
      return route.continue({headers: {...request.headers(), 'X-Workshop-Test-Drop-Cookie': '1'}});
    }
    return route.continue();
  });
  const conflict = switchPage.waitForResponse(r => new URL(r.url()).pathname === authPath);
  const secondLaunch = new URLSearchParams({tgWebAppPlatform: 'ios', tgWebAppData: initData});
  await switchPage.goto(origin + '/trends#' + secondLaunch);
  assert.equal((await conflict).status(), 409);
  assert.deepEqual(switchPosts, [authPath], 'the old account must not be signed out automatically');
  await switchPage.getByRole('link', {name: 'Сменить аккаунт', exact: true}).waitFor();
  await switchPage.getByRole('link', {name: 'Мои тренды', exact: true}).tap();
  const switchButton = switchPage.getByRole('button', {name: 'Выйти и войти через Telegram'});
  await switchButton.waitFor({timeout: 6000});
  const unavailable = switchPage.waitForResponse(r => new URL(r.url()).pathname === logoutPath);
  await switchButton.tap();
  assert.equal((await unavailable).status(), 503);
  await switchButton.waitFor({state: 'visible'});
  assert.deepEqual(switchPosts, [authPath, logoutPath], 'a failed logout must not retry login');
  assert.equal((await switchPage.context().cookies(origin)).find(cookie => cookie.name === cookieName)?.value, otherSession);

  const switched = switchPage.waitForResponse(r => new URL(r.url()).pathname === authPath);
  const termsRequired = switchPage.waitForResponse(r => new URL(r.url()).pathname === '/api/creator/trends');
  await switchButton.tap();
  const exchange = await switched;
  assert.equal(exchange.status(), 200);
  const blocked = await termsRequired;
  assert.equal(blocked.status(), 428);
  assert.equal((await blocked.json()).detail.code, 'LEGAL_CONSENT_REQUIRED');
  await switchPage.getByRole('heading', {name: 'Примите условия Nabex'}).waitFor();
  const terms = switchPage.getByRole('checkbox', {name: 'Принимаю условия использования'});
  const personalData = switchPage.getByRole('checkbox', {name: 'Даю согласие на обработку персональных данных'});
  const continueButton = switchPage.getByRole('button', {name: 'Принять и продолжить'});
  assert.equal(await terms.isChecked(), false);
  assert.equal(await personalData.isChecked(), false);
  await terms.check();
  await continueButton.tap();
  assert.deepEqual(switchPosts, [authPath, logoutPath, logoutPath, authPath], 'both boxes are required');
  await personalData.check();
  const accepted = switchPage.waitForResponse(r => new URL(r.url()).pathname === legalPath);
  const loaded = switchPage.waitForResponse(r => new URL(r.url()).pathname === '/api/creator/trends');
  await continueButton.tap();
  const consent = await accepted;
  assert.equal(consent.status(), 200);
  assert.deepEqual(consent.request().postDataJSON(), {terms_accepted: true, personal_data_accepted: true});
  assert.equal(await consent.request().headerValue('authorization'), 'Bearer ' + (await exchange.json()).access_token);
  const drafts = await loaded;
  assert.equal(drafts.status(), 200);
  assert.equal(await drafts.request().headerValue('authorization'), 'Bearer ' + (await consent.json()).access_token);
  await switchPage.getByText('Черновик того же аккаунта', {exact: true}).first().waitFor();
  assert.deepEqual(switchPosts, [authPath, logoutPath, logoutPath, authPath, legalPath]);
  assert.equal(new URLSearchParams(new URL(switchPage.url()).hash.slice(1)).has('tgWebAppData'), false);
  assert.deepEqual(await switchPage.evaluate(({sessionKey, otherSession}) => ({
    newSession: Boolean(sessionStorage.getItem(sessionKey)) && sessionStorage.getItem(sessionKey) !== otherSession,
    oldWorkspaceStateCleared: ['astrabot:authToken', 'astrabot:me', 'astrabot:partnerState'].every(key => !localStorage.getItem(key)),
  }), {sessionKey, otherSession}), {newSession: true, oldWorkspaceStateCleared: true});
  await switchPage.close();
  console.log('Mobile Edge: Telegram account switch recovers after failed logout, then handles 428 with explicit consent and opens the second account’s trends without cookies.');

  for (const [platform, dropMode] of [
    ['android', 'never'], ['ios', 'never'], ['android', 'always'], ['ios', 'always'],
    ['android', 'after-login'], ['ios', 'after-login'],
  ]) {
    const launch = new URLSearchParams({tgWebAppPlatform: platform, tgWebAppData: initData});
    const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
    const posts = [];
    const sessionReads = [];
    let dropCookie = dropMode === 'always';
    let temporaryProfileFailures = 0;
    page.on('response', response => {
      if (new URL(response.url()).pathname === '/api/workspace/me') {
        sessionReads.push([response.status(), Boolean(response.request().headers().authorization)]);
      }
    });
    await page.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() === 'POST') posts.push(url.pathname);
      if (url.origin !== origin || !['GET', 'POST'].includes(request.method())) return route.abort();
      if (url.pathname === '/api/workspace/me' && request.headers().authorization && temporaryProfileFailures > 0) {
        temporaryProfileFailures--;
        return route.fulfill({status: 503, json: {detail: 'Временный сбой'}});
      }
      return route.continue({
        headers: {...request.headers(), 'X-Workshop-Test-Drop-Cookie': dropCookie ? '1' : '0'},
      });
    });
    const guest = page.waitForResponse(response => new URL(response.url()).pathname === '/api/workspace/me');
    await page.goto(origin + '/trends#' + launch);
    assert.equal((await guest).status(), 401);
    assert.deepEqual(posts, [], 'a normal browser must not exchange a copied Telegram launch URL');
    await page.addInitScript(platform => {
      if (platform === 'android') {
        window.TelegramWebviewProxy = {postEvent() {}};
      } else {
        window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
      }
    }, platform);
    sessionReads.length = 0;
    const recoverAfterTwoFailures = platform === 'ios' && dropMode === 'always';
    temporaryProfileFailures = recoverAfterTwoFailures ? 2 : 0;
    await page.reload();
    await page.getByRole('link', {name: 'Мой Nabex', exact: true}).waitFor();
    assert.equal(new URLSearchParams(new URL(page.url()).hash.slice(1)).has('tgWebAppData'), false);
    if (dropMode === 'after-login') dropCookie = true;
    await page.getByRole('link', {name: 'Мои тренды', exact: true}).tap();
    await page.getByText('Черновик того же аккаунта', {exact: true}).first().waitFor();
    assert.equal(await page.getByRole('heading', {name: 'Войдите, чтобы продолжить'}).count(), 0);
    assert.deepEqual(posts, ['/api/workspace/auth/telegram/webapp']);
    assert.deepEqual(sessionReads, recoverAfterTwoFailures
      ? [[503, true], [503, true], [200, true], [200, true]]
      : [[200, true], [200, true]]);
    console.log(`Mobile Edge (${platform}, cookie mode ${dropMode}): My Trends uses the same signed-in test account, with no repeat login.`);
    await page.close();
  }
} finally {
  await browser.close();
}
