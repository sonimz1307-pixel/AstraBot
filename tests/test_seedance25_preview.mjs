import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const previewUrl = 'http://127.0.0.1:4173/?seedance25_preview=1#workspace';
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
          promptMaxLength: prompt?.maxLength,
          promptCounter: prompt?.closest('.workspace-prompt-card')
            ?.querySelector('.workspace-prompt-counter')?.textContent?.trim(),
          modelIds: Object.keys(registry.models).sort(),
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
      assert.equal(snapshot.promptMaxLength, 20480);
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

      assert.deepEqual(telegramRequests, [], 'Preview must not request the external Telegram widget');
      assert.deepEqual(apiRequests, [], 'Preview must not call API endpoints or start a generation');
      assert.deepEqual(pageErrors, [], 'Preview must not produce browser JavaScript errors');

      console.log(viewport.width + 'x' + viewport.height + ': Seedance 2.5 preview loaded, UTF-16 counter correct, generation locked, no Telegram/API requests.');
    } finally {
      await page.close();
    }
  }
} finally {
  await browser.close();
}
