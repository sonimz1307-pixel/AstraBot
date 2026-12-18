import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const requests = [];
  const pageErrors = [];
  page.on('request', (request) => requests.push(new URL(request.url()).pathname));
  page.on('pageerror', (error) => pageErrors.push(String(error?.message || error)));
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.locator('[data-action="open-workspace"][data-studio="chat"]').first().click();
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'));
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').waitFor();

  const chunkPattern = /nabex-site-creator-workspace\.mjs$/;
  const profileChunkPattern = /nabex-profile-workspace\.mjs$/;
  const promptLibraryChunkPattern = /nabex-prompt-library-workspace\.mjs$/;
  const musicChunkPattern = /nabex-music-workspace\.mjs$/;
  const voiceChunkPattern = /nabex-voice-workspace\.mjs$/;
  assert.equal(requests.filter((path) => chunkPattern.test(path)).length, 0,
    'Site Creator chunk must not load during initial chat startup');
  assert.equal(requests.filter((path) => profileChunkPattern.test(path)).length, 0,
    'Profile chunk must not load during initial chat startup');

  assert.equal(requests.filter((path) => promptLibraryChunkPattern.test(path)).length, 0,
    'Prompt Library chunk must not load during initial chat startup');
  assert.equal(requests.filter((path) => musicChunkPattern.test(path)).length, 0,
    'Music chunk must not load during initial chat startup');
  assert.equal(requests.filter((path) => voiceChunkPattern.test(path)).length, 0,
    'Voice chunk must not load during initial chat startup');

  const promptLibraryChunkRequest = page.waitForRequest((request) => promptLibraryChunkPattern.test(new URL(request.url()).pathname), { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="library"]').click();
  await promptLibraryChunkRequest;
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Категории'));
  assert.equal(requests.filter((path) => promptLibraryChunkPattern.test(path)).length, 1,
    'Prompt Library chunk must load exactly once on first entry');
  assert.deepEqual(pageErrors, [], 'Lazy Prompt Library rendering must not produce uncaught browser errors');

  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').click();
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="library"]').click();
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Категории'));
  assert.equal(requests.filter((path) => promptLibraryChunkPattern.test(path)).length, 1,
    'Returning to Prompt Library must reuse the loaded module');

  const profileChunkRequest = page.waitForRequest((request) => profileChunkPattern.test(new URL(request.url()).pathname), { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="profile"]').click();
  await profileChunkRequest;
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Вход и регистрация'));
  assert.equal(requests.filter((path) => profileChunkPattern.test(path)).length, 1,
    'Profile chunk must load exactly once on first entry');
  assert.deepEqual(pageErrors, [], 'Lazy Profile rendering must not produce uncaught browser errors');

  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').click();
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="profile"]').click();
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Вход и регистрация'));
  assert.equal(requests.filter((path) => profileChunkPattern.test(path)).length, 1,
    'Returning to Profile must reuse the loaded module');

  const chunkRequest = page.waitForRequest((request) => chunkPattern.test(new URL(request.url()).pathname), { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="history"]').click();
  await chunkRequest;
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Site Creator'));
  assert.equal(requests.filter((path) => chunkPattern.test(path)).length, 1,
    'Site Creator chunk must load exactly once on first entry');
  assert.deepEqual(pageErrors, [], 'Lazy Site Creator rendering must not produce uncaught browser errors');

  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').click();
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="history"]').click();
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Site Creator'));
  assert.equal(requests.filter((path) => chunkPattern.test(path)).length, 1,
    'Returning to Site Creator must reuse the loaded module');
  assert.deepEqual(pageErrors, [], 'Returning to Site Creator must not produce uncaught browser errors');

  const voiceChunkRequest = page.waitForRequest((request) => voiceChunkPattern.test(new URL(request.url()).pathname), { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="voice"]').click();
  await voiceChunkRequest;
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Текст для озвучки'));
  assert.equal(requests.filter((path) => voiceChunkPattern.test(path)).length, 1,
    'Voice chunk must load exactly once on first entry');
  assert.deepEqual(pageErrors, [], 'Lazy Voice rendering must not produce uncaught browser errors');

  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').click();
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="voice"]').click();
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Текст для озвучки'));
  assert.equal(requests.filter((path) => voiceChunkPattern.test(path)).length, 1,
    'Returning to Voice must reuse the loaded module');
  assert.deepEqual(pageErrors, [], 'Returning to Voice must not produce uncaught browser errors');

  const musicChunkRequest = page.waitForRequest((request) => musicChunkPattern.test(new URL(request.url()).pathname), { timeout: 15000 });
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="music"]').click();
  await musicChunkRequest;
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Создание песни'));
  assert.equal(requests.filter((path) => musicChunkPattern.test(path)).length, 1,
    'Music chunk must load exactly once on first entry');
  assert.deepEqual(pageErrors, [], 'Lazy Music rendering must not produce uncaught browser errors');

  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').click();
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="music"]').click();
  await page.waitForFunction(() => document.querySelector('#workspaceBody')?.textContent.includes('Создание песни'));
  assert.equal(requests.filter((path) => musicChunkPattern.test(path)).length, 1,
    'Returning to Music must reuse the loaded module');
  assert.deepEqual(pageErrors, [], 'Returning to Music must not produce uncaught browser errors');

  console.log('Workspace on-demand module regression passed: chat skips Profile, Prompt Library, Site Creator, Voice and Music chunks; each loads once on first entry and is reused on revisit.');
  await page.close();
} finally {
  await browser.close();
}
