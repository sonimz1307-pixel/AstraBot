import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:8798';
const api = '/api/admin/trends';
const site = new URL('../production/timeweb/site/', import.meta.url);
const fixtures = new URL('./fixtures/ya-lechu/', import.meta.url);
const photoId = '11111111-1111-4111-8111-111111111111';
const videoId = '22222222-2222-4222-8222-222222222222';
const versionId = '33333333-3333-4333-8333-333333333333';

function submission(id, type, title, preview, cover = null) {
  return {
    trend: {
      id, type, title, status: 'moderation', review_pending: true,
      review_metadata: {author_preview_asset_id: preview, video_cover_asset_id: cover},
    },
    version: {id: versionId, status: 'moderation', version_number: 1},
    revision: 1,
  };
}

const photo = submission(photoId, 'photo', 'Заявка PNG', 'photo-preview');
const video = submission(videoId, 'video', 'Заявка MP4', 'video-preview', 'video-cover');
const submissions = new Map([[photoId, photo], [videoId, video]]);
const assets = new Map([
  ['photo-preview', ['cover.png', 'image/png']],
  ['video-cover', ['cover.png', 'image/png']],
  ['video-preview', ['preview.mp4', 'video/mp4']],
]);
const staticFiles = new Set(['/trends-admin.html', '/trends-admin.js', '/trends-media.js', '/trends.css', '/favicon.png']);
const decisions = [];
const unexpected = [];
const config = {marketplace_enabled: true, author_token_rewards_enabled: false, min_payout_kopecks: 100000, hold_seconds: 604800};
const configSaves = [];
const browser = await chromium.launch({channel: process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});
let releaseFirstQueue;
const holdFirstQueue = new Promise(resolve => { releaseFirstQueue = resolve; });
let firstQueue = true;

try {
  const page = await browser.newPage({serviceWorkers: 'block'});
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin === origin && request.method() === 'GET') {
      if (staticFiles.has(path)) {
        return route.fulfill({path: fileURLToPath(new URL(path.slice(1), site))});
      }
      if (path === '/api/admin-auth/me') return route.fulfill({json: {ok: true}});
      if (path === api + '/config') return route.fulfill({json: config});
      if (path === api) {
        if (firstQueue && url.searchParams.get('status') === 'moderation') {
          firstQueue = false;
          await holdFirstQueue;
        }
        const items = [...submissions.values()].map(({trend}) => trend)
          .filter(trend => trend.status === url.searchParams.get('status'));
        return route.fulfill({json: {items}});
      }
      const detail = submissions.get(path.slice(api.length + 1));
      if (path.startsWith(api + '/') && detail) return route.fulfill({json: detail});
      const asset = assets.get(path.slice((api + '/assets/').length));
      if (path.startsWith(api + '/assets/') && asset) {
        const [file, contentType] = asset;
        return route.fulfill({path: fileURLToPath(new URL(file, fixtures)), contentType});
      }
    }
    if (url.origin === origin && request.method() === 'PATCH' && path === api + '/config') {
      const update = request.postDataJSON();
      configSaves.push(update);
      Object.assign(config, update);
      return route.fulfill({json: config});
    }
    // Only this loopback stub receives decisions. No request can reach a real API.
    if (url.origin === origin && request.method() === 'POST' && path === api + '/' + videoId + '/moderate') {
      const decision = request.postDataJSON();
      decisions.push(decision);
      if (decision.action === 'approve' && video.trend.review_pending) {
        Object.assign(video.trend, {status: 'published', review_pending: false, current_version_id: versionId, video_cover_asset_id: 'video-cover'});
        Object.assign(video.version, {status: 'published', preview_asset_id: 'video-preview', launch_review_required: true});
        video.revision += 1;
        return route.fulfill({json: video});
      }
      if (decision.action === 'allow_launch' && video.version.launch_review_required) {
        video.version.launch_review_required = false;
        video.revision += 1;
        return route.fulfill({json: video});
      }
    }
    unexpected.push(request.method() + ' ' + path);
    return route.abort();
  });

  await page.goto(origin + '/trends-admin.html');
  const lateQueue = page.waitForResponse(response => new URL(response.url()).pathname === api);
  const settings = page.getByRole('button', {name: 'Настройки', exact: true});
  await settings.click();
  const settingsHeading = page.getByRole('heading', {name: 'Настройки мастерской'});
  await settingsHeading.waitFor();
  releaseFirstQueue();
  await (await lateQueue).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await settings.getAttribute('aria-pressed'), 'true');
  assert.equal(await settingsHeading.isVisible(), true);
  assert.equal(await page.getByRole('heading', {name: 'Модерация', exact: true}).count(), 0);
  await page.getByRole('button', {name: 'Модерация', exact: true}).click();
  const dialog = page.getByRole('dialog');
  const approve = dialog.getByRole('button', {name: 'Одобрить', exact: true});
  const allowLaunch = dialog.getByRole('button', {name: 'Разрешить запуск версии', exact: true});
  const openReview = async title => {
    await page.getByRole('row').filter({hasText: title}).getByRole('button', {name: 'Рассмотреть'}).click();
    await dialog.getByRole('heading', {name: title}).waitFor();
  };
  const checkImage = async (name, asset) => {
    const image = dialog.getByRole('img', {name, exact: true});
    await image.waitFor();
    assert.equal(await image.evaluate(img => new URL(img.src).pathname), api + '/assets/' + asset);
    await page.waitForFunction(img => img.complete && img.naturalWidth > 0, await image.elementHandle());
  };

  await openReview(photo.trend.title);
  await checkImage('Результат генерации', 'photo-preview');
  assert.ok(await approve.isEnabled());
  assert.equal(await allowLaunch.count(), 0);
  await dialog.getByRole('button', {name: 'Закрыть', exact: true}).click();

  await openReview(video.trend.title);
  await dialog.getByText('Загруженная обложка', {exact: true}).click();
  await checkImage('Обложка', 'video-cover');
  const player = dialog.locator('video');
  assert.equal(await player.evaluate(el => new URL(el.src).pathname), api + '/assets/video-preview');
  await player.evaluate(el => el.play());
  await page.waitForFunction(() => {
    const el = document.querySelector('#ta-dialog video');
    return el?.ended && el.duration > 0 && el.currentTime >= el.duration - 0.1;
  }, undefined, {timeout: 15000});

  assert.equal(await allowLaunch.count(), 0);
  await approve.click();
  await dialog.waitFor({state: 'hidden'});
  assert.deepEqual(decisions, [{action: 'approve', reason: '', revision: 1, version_id: versionId}]);
  await page.getByRole('button', {name: 'Опубликованные', exact: true}).click();
  await openReview(video.trend.title);
  assert.equal(await approve.count(), 0);
  assert.ok(await allowLaunch.isEnabled());
  await allowLaunch.click();
  await dialog.waitFor({state: 'hidden'});
  assert.deepEqual(decisions, [
    {action: 'approve', reason: '', revision: 1, version_id: versionId},
    {action: 'allow_launch', reason: '', revision: 2, version_id: versionId},
  ]);
  await openReview(video.trend.title);
  assert.equal(await allowLaunch.count(), 0);
  await dialog.getByRole('button', {name: 'Закрыть', exact: true}).click();
  await page.getByRole('button', {name: 'Настройки', exact: true}).click();
  const tokenRewards = page.getByRole('checkbox', {name: 'Авторам 10% токенами'});
  await tokenRewards.waitFor();
  assert.equal(await tokenRewards.isChecked(), false);
  await tokenRewards.check();
  const saved = page.waitForResponse(response => response.request().method() === 'PATCH' && new URL(response.url()).pathname === api + '/config');
  await page.getByRole('button', {name: 'Сохранить настройки'}).click();
  assert.equal((await saved).status(), 200);
  await page.getByText('Настройки сохранены.', {exact: true}).waitFor();
  assert.equal(configSaves.length, 1);
  assert.equal(configSaves[0].author_token_rewards_enabled, true);
  assert.equal(configSaves[0].rewards_enabled, false);
  assert.equal(configSaves[0].payouts_enabled, false);
  assert.deepEqual(unexpected, []);
  console.log('Workshop admin Edge: PNG and cover loaded, MP4 ended, approve and allow_launch checked separately on fixtures.');
  console.log('Workshop admin Edge: 10% token rewards can be enabled independently of cash rewards and payouts.');
} finally {
  await browser.close();
}
