import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = new URL(process.argv[2]).origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const initData = readFileSync(0, 'utf8');
const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});

try {
  for (const platform of ['android', 'ios']) {
    const launch = new URLSearchParams({tgWebAppPlatform: platform, tgWebAppData: initData});
    const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
    const posts = [];
    await page.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() === 'POST') posts.push(url.pathname);
      if (url.origin !== origin || !['GET', 'POST'].includes(request.method())) return route.abort();
      return route.continue();
    });
    await page.goto(origin + '/trends#' + launch);
    assert.deepEqual(posts, [], 'a normal browser must not exchange a copied Telegram launch URL');
    await page.addInitScript(platform => {
      if (platform === 'android') {
        window.TelegramWebviewProxy = {postEvent() {}};
      } else {
        window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
      }
    }, platform);
    await page.reload();
    await page.getByRole('link', {name: 'Мой Nabex', exact: true}).waitFor();
    assert.equal(new URLSearchParams(new URL(page.url()).hash.slice(1)).has('tgWebAppData'), false);
    await page.getByRole('link', {name: 'Мои тренды', exact: true}).tap();
    await page.getByText('Черновик того же аккаунта', {exact: true}).first().waitFor();
    assert.equal(await page.getByRole('heading', {name: 'Войдите, чтобы продолжить'}).count(), 0);
    assert.deepEqual(posts, ['/api/workspace/auth/telegram/webapp']);
    console.log(`Mobile Edge (${platform} bridge): My Trends uses the same signed-in test account, with no repeat login.`);
    await page.close();
  }
} finally {
  await browser.close();
}
