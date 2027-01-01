import assert from 'node:assert/strict';
import {once} from 'node:events';
import {readFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {createRequire} from 'node:module';

const {chromium} = createRequire(import.meta.url)('playwright');
const site = new URL('../production/timeweb/site/', import.meta.url);
// Exercise the card with the existing, redistributable playback fixture.
const clip = await readFile(new URL('./fixtures/ya-lechu/preview.mp4', import.meta.url));
const cover = await readFile(new URL('./fixtures/ya-lechu/cover.png', import.meta.url));
const slug = 'trend-1765ae45ab294a5ea0014bdbeb1ef6fc';
const preview = '/api/trends/media/69bf6ae8-a113-4c30-93e6-499c74dd832d';
const trend = {
  id: slug, slug, title: 'Встреча с собой', type: 'video', price_tokens: 10,
  preview_url: preview, cover_url: '/api/trends/media/cover',
  views_count: 4,
};

async function listen(handler) {
  const server = createServer(handler).listen(0, '127.0.0.1');
  await once(server, 'listening');
  return {server, origin: 'http://127.0.0.1:' + server.address().port};
}

const reads = {api: 0, storage: 0, partial: 0};
const writes = [];
let viewRequests = 0;
let quoteRequests = 0;
const storage = await listen((req, res) => {
  ++reads.storage;
  // The first redirected connection opens but never delivers any video bytes.
  if (new URL(req.url, 'http://localhost').searchParams.get('attempt') === '1') return;
  const range = /^bytes=(\d+)-(\d*)$/.exec(req.headers.range || '');
  res.setHeader('Content-Type', 'video/mp4');
  res.setHeader('Accept-Ranges', 'bytes');
  if (!range) return res.end(clip);
  const start = Number(range[1]);
  const end = range[2] ? Math.min(Number(range[2]), clip.length - 1) : clip.length - 1;
  assert.ok(start <= end);
  ++reads.partial;
  res.writeHead(206, {'Content-Range': `bytes ${start}-${end}/${clip.length}`,
    'Content-Length': end - start + 1});
  res.end(clip.subarray(start, end + 1));
});
const app = await listen(async (req, res) => {
  const path = new URL(req.url, 'http://localhost').pathname;
  const json = (data, status = 200) => {
    res.writeHead(status, {'Content-Type': 'application/json'});
    res.end(JSON.stringify(data));
  };
  if (path === '/api/trends/' + slug + '/view' && req.method === 'POST') {
    return json({recorded: ++viewRequests === 1});
  }
  if (path === '/api/trends/' + slug + '/quote' && req.method === 'POST') {
    if (++quoteRequests <= 2) return json({detail: 'Temporary pricing outage'}, 503);
    return json({total_tokens: 10});
  }
  if (req.method !== 'GET') {
    writes.push(path);
    return json({}, 405);
  }
  if (path === preview) {
    res.writeHead(307, {Location: storage.origin + '/preview.mp4?attempt=' + (++reads.api),
      'Cache-Control': 'no-store'});
    return res.end();
  }
  if (path === trend.cover_url) {
    res.writeHead(200, {'Content-Type': 'image/png'});
    return res.end(cover);
  }
  if (path === '/api/trends/' + slug) return json(trend);
  if (path === '/api/trends/config') return json({marketplace_enabled: true});
  if (path === '/api/workspace/me') return json({user: {id: 1}});
  const file = path === '/trend/' + slug ? 'trends.html' : path.slice(1);
  const mime = {'html': 'text/html', 'js': 'application/javascript', 'css': 'text/css'};
  if (/^trends[\w-]*\.(html|js|css)$/.test(file)) {
    res.writeHead(200, {'Content-Type': mime[file.split('.').at(-1)] + '; charset=utf-8'});
    return res.end(await readFile(new URL(file, site)));
  }
  return json({}, 404);
});

let browser;
try {
  browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});
  const page = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
  await page.route('**/*', route => [app.origin, storage.origin].includes(new URL(route.request().url()).origin)
    ? route.continue() : route.abort());
  await page.addInitScript(() => {
    Object.defineProperty(AbortSignal, 'timeout', {value: undefined});
    window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
    sessionStorage.setItem('nabex:workshopTelegramSession', 'test-workshop-session');
  });
  await page.goto(app.origin + '/trend/' + slug + '#tgWebAppPlatform=ios');
  await page.getByRole('heading', {name: trend.title, exact: true}).waitFor();
  const generate = page.getByRole('button', {name: /Создать за 10 токенов/});
  await generate.waitFor({timeout: 8000});
  await page.waitForFunction(() => !document.querySelector('#tw-generate')?.disabled, null, {timeout: 8000});
  await page.getByRole('img', {name: 'Просмотры: 5'}).waitFor({timeout: 8000});
  assert.equal(viewRequests, 1);
  assert.equal(quoteRequests, 3);
  assert.equal(await page.locator('video').count(), 0, 'no background preload on the detail page');
  assert.equal(reads.api, 0);
  await page.clock.install();
  const navigation = await page.evaluate(() => performance.timeOrigin);
  const firstRedirect = page.waitForResponse(response => response.url() === app.origin + preview && response.status() === 307);
  const firstStorageRequest = page.waitForRequest(request => request.url().startsWith(storage.origin));
  await page.getByRole('button', {name: 'Смотреть видео: ' + trend.title}).tap();
  await Promise.all([firstRedirect, firstStorageRequest]);
  await page.clock.fastForward(11000);
  const retry = page.getByRole('button', {name: 'Повторить загрузку', exact: true});
  await retry.waitFor();
  await retry.tap();
  await page.waitForFunction(() => {
    const video = document.querySelector('video');
    return video?.ended && !video.error && Number.isFinite(video.duration) && video.duration > 0
      && Math.abs(video.currentTime - video.duration) < 0.1;
  }, null, {timeout: 30000});
  const end = await page.locator('video').evaluate(video => ({duration: video.duration, time: video.currentTime}));
  assert.equal(await page.evaluate(() => performance.timeOrigin), navigation);
  assert.ok(reads.api >= 2 && reads.storage >= 2 && reads.partial >= 1, JSON.stringify(reads));
  assert.deepEqual(writes, []);
  console.log(`Old iOS WebView in Edge: one view, quote recovered after two 503s, MP4 reached ${end.time}/${end.duration}s after retry, no launch or wallet requests.`);
} finally {
  for (const server of [app.server, storage.server]) {
    server.close();
    server.closeAllConnections();
  }
  await browser?.close();
}
