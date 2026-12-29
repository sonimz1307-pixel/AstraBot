import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {existsSync, readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {basename, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const {chromium, devices} = createRequire(import.meta.url)('playwright');
const project = fileURLToPath(new URL('../', import.meta.url));
const build = join(project, 'production', 'timeweb', 'site');
const fixture = readFileSync(join(project, 'tests', 'fixtures', 'kling45-staging-result.mp4'));
const origin = 'https://nabex.ru';
const durations = [5, 10, 15];
const referenceSeconds = 7.625;
const models = {'seedance-kie': '720p', 'seedance-kie-fast': '480p'};
// Run the shared API and bot pricing entry points with default tariff settings.
const calculator = `
import json, os, sys, types

for key in ('USD_RUB', 'TOKEN_RUB', 'VIDEO_REF_METADATA_TOLERANCE_SEC'):
    os.environ.pop('SEEDANCE_KIE_' + key, None)

def unexpected_upload(*args, **kwargs):
    raise AssertionError('The pricing calculation must not upload anything')

kling_flow = types.ModuleType('kling_flow')
kling_flow.KlingFlowError = RuntimeError
kling_flow.upload_bytes_to_supabase = unexpected_upload
kling_flow.upload_file_to_supabase = unexpected_upload
sys.modules.update(httpx=types.ModuleType('httpx'), kling_flow=kling_flow)

namespace = {}
exec(compile(sys.stdin.buffer.read(), 'seedance_kie.py', 'exec'), namespace)
kind, models, durations, reference_seconds = json.loads(sys.argv[1])
prices = {}
for model in models:
    prices[model] = {}
    for duration in durations:
        if kind == 'api':
            price = namespace['seedance_kie_pricing_breakdown']
            prices[model][duration] = [price(model, duration, input_video_duration_sec=t)['tokens']
                                       for t in (reference_seconds, 0)]
        else:
            price = namespace['seedance_kie_tokens_for_duration']
            prices[model][duration] = [price(model, duration, input_video_duration_sec=t)
                                       for t in (reference_seconds, 0)]
print(json.dumps(prices))
`;

function calculatePrices(kind) {
  const source = readFileSync(join(project, 'seedance_kie.py'));
  const args = JSON.stringify([kind, Object.keys(models), durations, 2 * referenceSeconds]);
  return JSON.parse(execFileSync('python', ['-B', '-c', calculator, args], {input: source, encoding: 'utf8'}));
}

const expected = calculatePrices('api');
assert.deepEqual(calculatePrices('bot'), expected, 'API and bot prices differ');
assert.deepEqual(expected, {
  'seedance-kie': {5: [33, 13], 10: [41, 25], 15: [48, 34]},
  'seedance-kie-fast': {5: [16, 7], 10: [19, 13], 15: [23, 19]},
}, 'Default Seedance prices changed');

const browser = await chromium.launch({channel: 'msedge'});
try {
  const page = await browser.newPage({...devices['Pixel 7'], serviceWorkers: 'block'});
  page.setDefaultTimeout(9000);
  const served = new Set();
  const writeAttempts = [];
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method())) {
      writeAttempts.push(url.pathname);
      return route.abort();
    }
    if (url.origin !== origin || !['document', 'script', 'stylesheet'].includes(request.resourceType())) {
      return route.abort();
    }
    const filename = basename(url.pathname) || 'index.html';
    const asset = join(build, filename);
    if (!existsSync(asset)) return route.abort();
    served.add(filename);
    return route.fulfill({path: asset});
  });

  await page.goto(origin);
  await page.getByRole('button', {name: /Открыть Video Studio.*Seedance 2\.0/i}).first().tap();
  const openSettings = page.locator('.mobile-bottom-item[data-action="mobile-open-settings"]');
  const saveSettings = page.locator('[data-action="mobile-save-settings"]:visible').first();
  const priceLabel = page.locator('#mobileCreateLabel');
  const upload = page.locator('#video_referenceVideos');
  const remove = page.locator('[data-action="remove-upload-file"][data-upload-id="video_referenceVideos"]:visible');
  const files = ['ref-one.mp4', 'ref-two.mp4'].map(name => ({name, mimeType: 'video/mp4', buffer: fixture}));

  async function choose(id, value) {
    // A Workspace refresh can replace an open dropdown while the page is settling.
    const input = page.locator(`#${id}`);
    const dropdown = page.locator(`#${id} + .ab-select`);
    const option = dropdown.locator(`.ab-select-option[data-value="${value}"]`);
    for (let attempt = 0; attempt < 3; attempt += 1) {
      if (await input.inputValue() === value) return;
      if (!await option.isVisible()) await dropdown.locator('.ab-select-trigger').tap();
      try {
        await option.tap({timeout: 2000});
      } catch (error) {
        if (attempt === 2) throw error;
      }
    }
    assert.equal(await input.inputValue(), value);
  }

  async function checkPrice(resolution, duration, referenceCount, tokens) {
    const label = `${tokens} ток.`;
    await page.waitForFunction(text => document.querySelector('#mobileCreateLabel')?.textContent.trim() === text, label);
    assert.equal(await priceLabel.isVisible(), true);
    assert.equal((await priceLabel.innerText()).trim(), label);
    const actual = await page.evaluate(() => ({
      resolution: state.video.resolution,
      mode: state.video.mode,
      duration: Number(state.video.duration),
      references: (getFile('video.referenceVideos') || []).map(entry => entry.seedanceDurationSec),
    }));
    assert.deepEqual(actual, {resolution, mode: 'omni_reference', duration,
      references: Array(referenceCount).fill(referenceSeconds)});
  }

  await openSettings.tap();
  await choose('video_provider', 'seedance_kie');
  for (const [model, resolution] of Object.entries(models)) {
    await choose('video_model', model);
    await choose('video_mode', 'omni_reference');
    for (const duration of durations) {
      const [withReferences, base] = expected[model][duration];
      await choose('video_durationSeedance', String(duration));
      await saveSettings.tap();
      await upload.setInputFiles(files);
      await checkPrice(resolution, duration, 2, withReferences);
      await remove.last().tap();
      await remove.last().tap();
      await checkPrice(resolution, duration, 0, base);
      assert.equal(await remove.count(), 0);
      console.log(`${model}, ${duration}s: ${withReferences} -> ${base} tokens (API and bot match)`);
      await openSettings.tap();
    }
  }
  assert.equal(served.has('index.html') && served.has('app.js'), true);
  assert.deepEqual(writeAttempts.filter(url => /video|upload|bill/i.test(url)), []);
  console.log('Mobile Edge: six cases passed, no video, upload or billing requests.');
} finally {
  await browser.close();
}
