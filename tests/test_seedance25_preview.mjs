import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { chromium } from 'playwright';

const previewUrl = 'http://127.0.0.1:4173/?seedance25_preview=1#workspace';

const appSource = readFileSync(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
assert.match(appSource, /form\.append\('max_tokens', String\(authorizedCost\.tokens\)\)/,
  'Seedance Workspace requests must send the cost authorization ceiling.');
assert.match(appSource, /Math\.ceil\(\(30 \+ outputSeconds\) \* omniRate\) \+ 1/,
  'Seedance 2.5 Omni video references must authorize the worst-case 30-second input.');
assert.match(appSource, /const outputSeconds = duration === -1 \? 30 :/,
  'Seedance 2.5 Video Editing must authorize an output as long as the 30-second source.');
const viewports = [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
  { width: 320, height: 740 },
];

const browser = await chromium.launch({ headless: true });
try {
  for (const viewport of viewports) {
    const page = await browser.newPage({ viewport });
    page.setDefaultTimeout(10000);
    const pageErrors = [];
    const telegramRequests = [];
    const apiRequests = [];

    page.on('pageerror', (error) => pageErrors.push(String(error)));
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (/telegram\.org$/i.test(url.hostname)) telegramRequests.push(url.href);
      if (url.pathname.startsWith('/api/')) apiRequests.push(request.method() + ' ' + url.pathname);
    });

    await page.addInitScript(() => localStorage.clear());
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
      return route.abort();
    });

    try {
      await page.goto(previewUrl, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(
        () => typeof state !== 'undefined'
          && state.video?.provider === 'seedance25'
          && !!document.querySelector('#video_prompt')
      );

      const snapshot = await page.evaluate(() => {
        const prompt = document.querySelector('#video_prompt');
        const runButton = document.querySelector('#videoRunPrimaryBtn');
        const registry = VIDEO_REGISTRY.seedance25;
        return {
          bodyClasses: Array.from(document.body.classList),
          view: state.view,
          studio: state.studio,
          provider: state.video.provider,
          model: state.video.model,
          mode: state.video.mode,
          runDisabled: !!runButton?.disabled,
          runButtonLabel: runButton?.textContent?.trim(),
          costHelper: document.querySelector('.studio-run-card .help-text')?.textContent?.trim(),
          promptMaxLength: prompt?.maxLength,
          promptCounter: prompt?.closest('.workspace-prompt-card')
            ?.querySelector('.workspace-prompt-counter')?.textContent?.trim(),
          modelIds: Array.from(document.querySelector('#video_model').options, (option) => option.value).sort(),
          modeIds: Object.keys(registry.models['seedance25-720p'].modes).sort(),
          telegramWidgetPresent: !!document.querySelector(
            'script[src*="oauth.telegram.org"], iframe[src*="oauth.telegram.org"]'
          ),
        };
      });

      assert.ok(snapshot.bodyClasses.includes('workspace-view'), 'Preview must open Workspace');
      assert.equal(snapshot.view, 'workspace');
      assert.equal(snapshot.studio, 'video');
      assert.equal(snapshot.provider, 'seedance25');
      assert.equal(snapshot.model, 'seedance25-720p');
      assert.equal(snapshot.mode, 'text_to_video');
      assert.equal(snapshot.runDisabled, true, 'Generation button must remain disabled');
      assert.equal(snapshot.runButtonLabel, '🔒 24 ток.', '720p tariff must be 4.5 tokens/sec plus one launch token for 5 seconds.');
      assert.match(snapshot.costHelper, /4\.5 ток\.\/сек \+ 1 токен за запуск/);
      assert.match(snapshot.costHelper, /Предпросмотр: генерации отключены/);
      assert.equal(snapshot.promptMaxLength, 20480);

      await page.locator('#video_model').evaluate((select) => {
        select.value = 'seedance25-480p';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await page.waitForFunction(() => state.video.model === 'seedance25-480p'
        && document.querySelector('#videoRunPrimaryBtn')?.textContent?.trim() === '🔒 11 ток.');
      assert.equal(await page.locator('#videoRunPrimaryBtn').evaluate((button) => button.disabled), true);
      await page.locator('#video_model').evaluate((select) => {
        select.value = 'seedance25-720p';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await page.waitForFunction(() => state.video.model === 'seedance25-720p');
      assert.equal(snapshot.promptCounter, '0 / 20 480 UTF-16');
      assert.deepEqual(snapshot.modelIds, ['seedance25-480p', 'seedance25-720p']);
      assert.deepEqual(snapshot.modeIds, ['omni_reference', 'text_to_video']);
      assert.equal(snapshot.telegramWidgetPresent, false, 'Preview must not inject the external Telegram widget');

      await page.locator('#video_prompt').evaluate((input) => {
        input.value = '😀';
        input.dispatchEvent(new Event('input', { bubbles: true }));
      });
      await page.waitForFunction(() =>
        document.querySelector('#video_prompt')
          ?.closest('.workspace-prompt-card')
          ?.querySelector('.workspace-prompt-counter')
          ?.textContent?.includes('2 / 20 480 UTF-16')
      );

      await page.locator('#video_mode').evaluate((select) => {
        select.value = 'omni_reference';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await page.waitForFunction(() =>
        state.video.mode === 'omni_reference'
          && !!document.querySelector('#video_referenceImages')
          && !!document.querySelector('#video_referenceVideos')
          && !!document.querySelector('#video_referenceAudios')
      );
      const omni = await page.evaluate(() => {
        const input = (id) => document.querySelector('#' + id);
        const label = (id) => input(id)?.closest('.input-group')?.querySelector('.upload-trigger-copy small')?.textContent?.trim();
        return {
          mode: state.video.mode,
          imageAccept: input('video_referenceImages')?.accept,
          videoAccept: input('video_referenceVideos')?.accept,
          audioAccept: input('video_referenceAudios')?.accept,
          imageLabel: label('video_referenceImages'),
          videoLabel: label('video_referenceVideos'),
          audioLabel: label('video_referenceAudios'),
          imageHint: input('video_referenceImages')?.closest('.input-group')?.querySelector('.help-text')?.textContent?.trim(),
          videoHint: input('video_referenceVideos')?.closest('.input-group')?.querySelector('.help-text')?.textContent?.trim(),
          audioHint: input('video_referenceAudios')?.closest('.input-group')?.querySelector('.help-text')?.textContent?.trim(),
          runDisabled: !!document.querySelector('#videoRunPrimaryBtn')?.disabled,
        };
      });
      assert.equal(omni.mode, 'omni_reference');
      assert.equal(omni.imageAccept, 'image/png,image/jpeg');
      assert.equal(omni.videoAccept, 'video/mp4');
      assert.equal(omni.audioAccept, '.mp3,.wav,audio/mpeg,audio/wav,audio/x-wav');
      assert.equal(omni.imageLabel, 'PNG / JPG');
      assert.equal(omni.videoLabel, 'MP4');
      assert.equal(omni.audioLabel, 'MP3 / WAV');
      assert.match(omni.imageHint, /30 изображений/);
      assert.match(omni.videoHint, /10 видео MP4.*30 сек/);
      assert.match(omni.audioHint, /10 MP3\/WAV.*30 сек/);
      assert.equal(omni.runDisabled, true, 'Omni Reference preview must keep generation locked');
      assert.match(
        await page.locator('.studio-run-card .help-text').textContent(),
        /4\.5 ток\.\/сек \+ 1 токен за запуск/,
      );

      await page.locator('#video_referenceImages').setInputFiles({
        name: 'reference.png', mimeType: 'image/png', buffer: Buffer.from('png-test')
      });
      await page.locator('#video_referenceVideos').setInputFiles({
        name: 'reference.mp4', mimeType: 'video/mp4', buffer: Buffer.from('mp4-test')
      });
      await page.waitForFunction(() =>
        document.querySelector('#videoRunPrimaryBtn')?.textContent?.trim() === '🔒 до 98 ток.'
        && document.querySelector('.studio-run-card .help-text')?.textContent?.includes('максимум до 98 ток. при входном видео до 30 сек')
      );
      await page.locator('#video_model').evaluate((select) => {
        select.value = 'seedance25-480p';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await page.waitForFunction(() => state.video.model === 'seedance25-480p');
      // Model switching resets the mode and transient uploads; restore Omni and re-add the video.
      await page.locator('#video_mode').evaluate((select) => {
        select.value = 'omni_reference';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await page.waitForFunction(() => state.video.mode === 'omni_reference'
        && !!document.querySelector('#video_referenceVideos'));
      await page.locator('#video_referenceVideos').setInputFiles({
        name: 'reference.mp4', mimeType: 'video/mp4', buffer: Buffer.from('mp4-test-480p')
      });
      await page.locator('#video_referenceImages').setInputFiles({
        name: 'reference.png', mimeType: 'image/png', buffer: Buffer.from('png-test')
      });
      await page.waitForFunction(() =>
        document.querySelector('#videoRunPrimaryBtn')?.textContent?.trim() === '🔒 до 45 ток.'
        && document.querySelector('.studio-run-card .help-text')?.textContent?.includes('максимум до 45 ток. при входном видео до 30 сек')
      );
      assert.equal(await page.locator('#videoRunPrimaryBtn').evaluate((button) => button.disabled), true);
      await page.locator('#video_referenceAudios').setInputFiles([
        { name: 'reference.mp3', mimeType: 'audio/mpeg', buffer: Buffer.from('mp3-test') },
        { name: 'reference.wav', mimeType: 'audio/wav', buffer: Buffer.from('wav-test') },
      ]);
      const selectedNames = await page.evaluate(() => {
        const name = (id) => document.querySelector('#' + id)
          ?.closest('.input-group')?.querySelector('.upload-file-name')?.textContent?.trim();
        return {
          image: name('video_referenceImages'),
          video: name('video_referenceVideos'),
          audio: Array.from(document.querySelector('#video_referenceAudios')?.closest('.input-group')?.querySelectorAll('.upload-file-name') || []).map((node) => node.textContent.trim()),
        };
      });
      assert.deepEqual(selectedNames, {
        image: 'reference.png', video: 'reference.mp4', audio: ['reference.mp3', 'reference.wav']
      });

      await page.locator('#video_referenceImages').setInputFiles({
        name: 'unsupported.webp', mimeType: 'image/webp', buffer: Buffer.from('webp-test')
      });
      await page.locator('#video_referenceVideos').setInputFiles({
        name: 'unsupported.mov', mimeType: 'video/quicktime', buffer: Buffer.from('mov-test')
      });
      await page.locator('#video_referenceAudios').setInputFiles({
        name: 'unsupported.ogg', mimeType: 'audio/ogg', buffer: Buffer.from('ogg-test')
      });
      const retainedNames = await page.evaluate(() => {
        const name = (id) => document.querySelector('#' + id)
          ?.closest('.input-group')?.querySelector('.upload-file-name')?.textContent?.trim();
        return {
          image: name('video_referenceImages'),
          video: name('video_referenceVideos'),
        };
      });
      assert.deepEqual(retainedNames, { image: 'reference.png', video: 'reference.mp4' });
      const manyImages = Array.from({ length: 35 }, (_, index) => ({
        name: `image-${index + 1}.png`, mimeType: 'image/png', buffer: Buffer.from('png-test')
      }));
      const manyVideos = Array.from({ length: 12 }, (_, index) => ({
        name: `video-${index + 1}.mp4`, mimeType: 'video/mp4', buffer: Buffer.from('mp4-test')
      }));
      const manyAudios = Array.from({ length: 12 }, (_, index) => ({
        name: `audio-${index + 1}.mp3`, mimeType: 'audio/mpeg', buffer: Buffer.from('mp3-test')
      }));
      await page.locator('#video_referenceImages').setInputFiles(manyImages);
      await page.locator('#video_referenceVideos').setInputFiles(manyVideos);
      await page.locator('#video_referenceAudios').setInputFiles(manyAudios);
      const fileCounts = await page.evaluate(() => {
        const count = (id) => document.querySelector('#' + id)
          ?.closest('.input-group')?.querySelectorAll('.upload-file-pill.has-file').length || 0;
        return {
          images: count('video_referenceImages'),
          videos: count('video_referenceVideos'),
          audios: count('video_referenceAudios'),
        };
      });
      assert.deepEqual(fileCounts, { images: 30, videos: 10, audios: 10 });

      const runDisabledAfterUpload = await page.locator('#videoRunPrimaryBtn').evaluate((button) => button.disabled);
      assert.equal(runDisabledAfterUpload, true);

      assert.deepEqual(telegramRequests, [], 'Preview must not request the external Telegram widget');
      assert.deepEqual(apiRequests, [], 'Preview must not call API endpoints or start a generation');
      assert.deepEqual(pageErrors, [], 'Preview must not produce browser JavaScript errors');

      const quotedModels = { 'seedance26-720p': 25, 'seedance26-1080p': 61, 'seedance26-4k': 98 };
      await page.evaluate((quotes) => {
        state.me = {
          ...state.me,
          seedance26_token_table: Object.fromEntries(
            Object.entries(quotes).map(([model, tokens]) => [model, { '5,0': tokens }]),
          ),
        };
        state.video.mode = 'text_to_video';
        state.video.duration = 5;
        render();
      }, quotedModels);
      const options = await page.locator('#video_model option').evaluateAll(
        (nodes) => nodes.map((node) => node.value),
      );
      assert.deepEqual(options.sort(), [...snapshot.modelIds, ...Object.keys(quotedModels)].sort());
      for (const [model, tokens] of Object.entries(quotedModels)) {
        await page.locator('#video_model').evaluate((select, nextModel) => {
          select.value = nextModel;
          select.dispatchEvent(new Event('change', { bubbles: true }));
        }, model);
        await page.waitForFunction((nextModel) => state.video.model === nextModel, model);
        const quote = await page.evaluate(() => getVideoRunCost());
        assert.equal(quote.known, true);
        assert.equal(quote.tokens, tokens);
        assert.equal(await page.locator('#videoRunPrimaryBtn').isDisabled(), false);
      }
      await page.evaluate(() => {
        state.video.duration = 10;
        render();
      });
      assert.equal(await page.locator('#videoRunPrimaryBtn').isDisabled(), true);
      assert.equal(await page.locator('#videoRunPrimaryBtn').textContent(), 'Тариф недоступен');
      const unavailable = await page.evaluate(() => mobilePrimaryRunMeta());
      assert.equal(unavailable.disabled, true);
      assert.equal(unavailable.label, 'Тариф недоступен');

      await page.evaluate(() => {
        state.video.duration = 5;
        state.video.mode = 'omni_reference';
        const quotes = state.me.seedance26_token_table[state.video.model];
        quotes['5,1'] = 110;
        quotes['5,2'] = 125;
        setFile('video.referenceVideos', [new File(['fixture'], 'reference.mp4', { type: 'video/mp4' })], true);
        render();
      });
      assert.equal(await page.locator('#videoRunPrimaryBtn').isDisabled(), false);
      assert.equal(await page.locator('#videoRunPrimaryBtn').textContent(), 'до 125 ток.');
      const referenceQuote = await page.evaluate(() => mobilePrimaryRunMeta());
      assert.equal(referenceQuote.disabled, false);
      assert.equal(referenceQuote.label, 'до 125 ток.');
      assert.deepEqual(apiRequests, [], 'Price display must work without submitting a generation');
      assert.deepEqual(pageErrors, [], 'Seedance 2.6 quotes must not cause browser errors');

      console.log(viewport.width + 'x' + viewport.height + ': Seedance 2.5 preview loaded, UTF-16 counter correct, generation locked, no Telegram/API requests.');
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
