import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { chromium } from 'playwright';

test('Telegram music WebApp sends the selected Suno version and omits it for Udio', async () => {
  const html = (await readFile(new URL('../webapp_music.html', import.meta.url), 'utf8'))
    .replace('<!--suno-expected-tokens-->', '7')
    .replace('<!--udio-expected-tokens-->', '0');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await page.addInitScript(() => {
      window.Telegram = {
        WebApp: {
          ready() {},
          expand() {},
          close() {},
          sendData(data) { window.musicPayload = JSON.parse(data); },
        },
      };
    });
    const url = 'https://telegram-webapp.test/music';
    await page.route('**/*', (route) => route.request().url() === url
      ? route.fulfill({ contentType: 'text/html; charset=utf-8', body: html })
      : route.abort());
    await page.goto(url);

    const model = page.getByLabel('Версия Suno');
    assert.equal(await model.inputValue(), 'V6');
    const save = page.getByRole('button', { name: /Сохранить и вернуться/ });
    for (const version of ['V6', 'V6_MINI', 'V6_WILD', 'V5', 'V4_5']) {
      await model.selectOption(version);
      await save.click();
      const payload = await page.evaluate(() => window.musicPayload);
      assert.equal(payload.suno_model, version);
      assert.equal(payload.provider, 'sunoapi');
      assert.equal(payload.expected_tokens, 7);
    }

    await page.getByRole('tab', { name: 'Udio' }).click();
    assert.equal(await model.isVisible(), false);
    await save.click();
    const udio = await page.evaluate(() => window.musicPayload);
    assert.equal(udio.provider, 'piapi');
    assert.equal(udio.expected_tokens, 0);
    assert.equal(Object.hasOwn(udio, 'suno_model'), false);
  } finally {
    await browser.close();
  }
});

test('menu preview keeps the version selector visible and hides the paid songwriter action', async () => {
  const html = (await readFile(new URL('../webapp_music.html', import.meta.url), 'utf8'))
    .replace('<body>', '<body data-telegram-menu-preview="1">');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const url = 'https://telegram-webapp.test/music';
    await page.route('**/*', (route) => route.request().url() === url
      ? route.fulfill({ contentType: 'text/html; charset=utf-8', body: html })
      : route.abort());
    await page.goto(url);
    await page.getByRole('tab', { name: /Текст/ }).click();
    assert.equal(await page.locator('#btnOpenSongwriterLyrics').isVisible(), false);
    assert.equal(await page.locator('#telegramPreviewNote').isVisible(), true);
    await page.getByLabel('Версия Suno').selectOption('V6_WILD');
    assert.equal(await page.getByLabel('Версия Suno').inputValue(), 'V6_WILD');
  } finally {
    await browser.close();
  }
});
