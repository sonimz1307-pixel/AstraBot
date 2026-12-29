import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {runInNewContext} from 'node:vm';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = new URL(process.argv[2]).origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const initData = readFileSync(0, 'utf8');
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
