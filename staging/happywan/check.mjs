import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';

const {chromium} = createRequire(import.meta.url)('playwright');
const origin = new URL(process.env.HW_TEST_ORIGIN).origin;
assert.match(origin, /^(https:\/\/nabex-happywan-isolated-9a5b5be(?:-[a-z0-9]+)?\.onrender\.com|http:\/\/127\.0\.0\.1:\d+)$/);
const token = (await readFile(process.env.HW_TEST_TOKEN_FILE, 'utf8')).trim();
const auth = {Authorization: 'Bearer ' + token};
const fixture = await readFile('tests/fixtures/happywan-confirmation.mp4');
const sum = buffer => createHash('sha256').update(buffer).digest('hex');
let browser;

async function getStatus() {
  const response = await fetch(origin + '/fixture/status', {headers:auth, signal:AbortSignal.timeout(10000)});
  assert.equal(response.status, 200, 'Could not read the isolated test ledger');
  return response.json();
}

async function openStudio(variant) {
  const page = await browser.newPage({viewport:{width:1500,height:1000}, serviceWorkers:'block'});
  const session = await page.request.get(origin + '/api/workspace/me', {headers:auth});
  assert.equal(session.status(), 200, await session.text());
  const profile = (await session.json()).user;
  assert.equal(profile.happywan_workspace_text_to_video_enabled, true);
  page.setDefaultTimeout(20000);
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    return url.origin === origin
      ? route.continue({headers:{...route.request().headers(),authorization:auth.Authorization}})
      : route.abort();
  });
  await page.addInitScript(({token,user}) => {
    localStorage.setItem('astrabot:authToken',token);
    localStorage.setItem('astrabot:me',JSON.stringify(user));
    localStorage.setItem('astrabot:videoState',JSON.stringify({provider:'happywan',model:'happywan-standard',mode:'text_to_video',duration:'5',resolution:'720P',aspectRatio:'16:9',enableAudio:false}));
  }, {token,user:profile});
  await page.goto(origin + `/${variant}/#workspace`, {waitUntil:'domcontentloaded'});
  await page.waitForFunction(() => typeof state !== 'undefined' && typeof render === 'function');
  await page.waitForLoadState('networkidle');
  await page.evaluate(({token,user}) => {
    state.authToken = token;
    state.me = user;
    state.view = 'workspace';
    state.studio = 'video';
    Object.assign(state.video, {provider:'happywan',model:'happywan-standard',mode:'text_to_video',duration:'5',resolution:'720P',aspectRatio:'16:9',enableAudio:false});
    render();
  }, {token,user:profile});
  await page.locator('#videoRunPrimaryBtn').waitFor();
  return page;
}

async function verifyBuild(build) {
  const enabled = await openStudio(build);
  await enabled.waitForFunction(() => state.me?.happywan_workspace_text_to_video_enabled === true);
  const runButton = enabled.locator('#videoRunPrimaryBtn');
  assert.equal(await enabled.locator('#video_provider option[value=happywan]').textContent(), 'HappyWan');
  const modes = enabled.locator('#video_mode');
  async function choose(id, value) {
    const dropdown = enabled.locator(`#${id} + .ab-select`);
    await dropdown.locator('.ab-select-trigger').click();
    await dropdown.locator(`.ab-select-option[data-value="${value}"]`).click();
  }
  await choose('video_mode', 'text_to_video');
  assert.doesNotMatch(await modes.locator('option[value=text_to_video]').textContent(), /Preview/);
  assert.match((await runButton.textContent()).trim(), /10 токенов$/);
  assert.equal(await runButton.isEnabled(),true);
  await choose('video_resolutionHappyWan', '1080P');
  assert.match((await runButton.textContent()).trim(), /20 токенов$/);
  await choose('video_durationHappyWan', '10');
  assert.match((await runButton.textContent()).trim(), /40 токенов$/);
  await choose('video_resolutionHappyWan', '480P');
  assert.match((await runButton.textContent()).trim(), /10 токенов$/);
  await choose('video_resolutionHappyWan', '720P');
  await choose('video_durationHappyWan', '5');
  await enabled.locator('#video_prompt').fill('Isolated staging test. Return the synthetic MP4 fixture.');

  const before = await getStatus();
  assert.ok(before.balance >= 10);
  let first;
  let replay;
  let key;
  let requests = 0;
  await enabled.route('**/api/workspace/video/run', async route => {
    requests++;
    const payload = route.request().postData();
    const found = /name="client_request_id"\r\n\r\n([^\r\n]+)/.exec(payload)?.[1];
    assert.ok(found, 'Missing client request key');
    assert.match(payload, /name="max_tokens"\r\n\r\n10\r\n/);
    const reply = await route.fetch({headers:{...route.request().headers(),authorization:auth.Authorization}});
    const value = await reply.json();
    assert.equal(reply.status(), 200, JSON.stringify(value));
    if (requests === 1) {
      key = found;
      first = value;
      await route.abort('failed');
    } else {
      assert.equal(found,key);
      replay = value;
      await route.fulfill({response:reply});
    }
  });
  await runButton.click();
  await enabled.waitForFunction(() => state.video.lastStatus === 'error' && !state.video.isGenerating);
  assert.equal(first.cost_tokens,10);
  await runButton.click();
  await enabled.waitForFunction(() => state.video.lastStatus === 'completed' && !!state.video.outputUrl, null, {timeout:40000});
  assert.equal(requests,2);
  assert.equal(replay.generation_id,first.generation_id);
  assert.equal(replay.idempotent_replay,true);
  assert.equal(replay.cost_tokens,0);
  const download = await enabled.request.get(origin + `/api/workspace/history/${first.generation_id}/download`, {headers:auth});
  assert.equal(download.status(),200);
  assert.match(download.headers()['content-disposition'],/attachment; filename="nabex-[^" ]+\.mp4"/);
  assert.equal(download.headers()['content-type'],'video/mp4');
  assert.equal(sum(await download.body()),sum(fixture));
  const denied = await fetch(origin + `/api/workspace/history/${first.generation_id}/download`);
  assert.equal(denied.status,401);
  const videoUrl = await enabled.evaluate(() => state.video.outputUrl);
  assert.equal(new URL(videoUrl).origin,origin);
  assert.equal(sum(await (await enabled.request.get(videoUrl, {headers:auth})).body()),sum(fixture));
  const stats = await getStatus();
  assert.equal(stats.generations, before.generations + 1);
  assert.equal(stats.create, before.create + 1);
  assert.equal(stats.archive, before.archive + 1);
  assert.equal(stats.queue, 0);
  assert.equal(stats.balance, before.balance - 10);
  assert.equal(stats.rows.length, before.rows.length + 1);
  const oldIds = new Set(before.rows.map(row => row.id));
  const newRows = stats.rows.filter(row => !oldIds.has(row.id));
  assert.equal(newRows.length, 1);
  assert.equal(newRows[0].delta_tokens, -10);
  assert.equal(newRows[0].reason, 'happywan_video');
  console.log(JSON.stringify({
    build, priceBeforeRun: 10, resolution: '720P', durationSeconds: 5,
    generationId: first.generation_id, replaySameGeneration: true,
    fakeKieSubmissions: stats.create - before.create,
    mp4Files: stats.archive - before.archive, mp4Bytes: fixture.length,
    debits: newRows.length, debitTokens: -newRows[0].delta_tokens,
    balanceBefore: before.balance, balanceAfter: stats.balance,
  }));
  await enabled.close();
}

try {
  const health = await fetch(origin + '/healthz', {signal:AbortSignal.timeout(20000)});
  assert.equal(health.status, 200);
  const info = await health.json();
  assert.equal(info.sourceCommit, '9a5b5be97120808c55ae2b5a4e23751f0d59b85d');
  assert.equal(info.provider, 'mock');
  assert.equal(info.ledger, 'disposable');
  const unauthenticated = await fetch(origin + '/fixture/status', {signal:AbortSignal.timeout(10000)});
  assert.equal(unauthenticated.status, 401);
  const executablePath = process.env.HW_TEST_BROWSER_EXECUTABLE;
  const browserOptions = executablePath ? {executablePath} : process.platform === 'win32' ? {channel:'msedge'} : {};
  browser = await chromium.launch({...browserOptions, headless:true, args:['--mute-audio']});
  for (const build of ['timeweb', 'workspace']) await verifyBuild(build);
} catch (error) {
  console.error(String(error.stack ?? error).replaceAll(token, '[redacted]'));
  process.exitCode = 1;
} finally {
  if (browser) await browser.close();
}
