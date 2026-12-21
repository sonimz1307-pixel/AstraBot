import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true, args: ['--js-flags=--expose-gc'] });

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(String(error?.message || error)));
  // Keep the browser fully offline and inject one deterministic Voice module failure
  // through the same route handler, avoiding route-priority ambiguity.
  let voiceModuleRequests = 0;
  let failedVoiceModuleRequests = 0;
  // Chromium may internally retry a failed module fetch. Fail the first two
  // transport attempts so the application receives a deterministic rejected import;
  // the next request must come only after the user activates the retry control.
  const intentionalVoiceFailures = 2;
  await page.route('**/*', (route) => {
    const requestUrl = route.request().url();
    const url = new URL(requestUrl);
    if (url.pathname.endsWith('/nabex-voice-workspace.mjs')) {
      voiceModuleRequests += 1;
      if (failedVoiceModuleRequests < intentionalVoiceFailures) {
        failedVoiceModuleRequests += 1;
        return route.fulfill({
          status: 503,
          contentType: 'text/javascript',
          body: 'throw new Error("Intentional Voice module import failure for retry regression");',
        });
      }
    }
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.locator('[data-action="open-workspace"][data-studio="chat"]').first().click();
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'));
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="chat"]').waitFor();

  const voiceRequestObserved = page.waitForRequest(
    (request) => request.url().includes('nabex-voice-workspace.mjs'),
    { timeout: 10000 },
  );
  await page.locator('#studioNav [data-action="switch-studio"][data-studio="voice"]').click();
  const firstVoiceRequest = await voiceRequestObserved;
  console.log('Voice lazy-module request observed:', firstVoiceRequest.url());
  await page.waitForFunction(() => {
    const message = document.querySelector('#workspaceBody .voice-result-empty strong');
    return message?.textContent?.trim() === 'Voice Studio временно недоступна';
  }, { timeout: 10000 }).catch(async (error) => {
    const diagnostics = await page.locator('#workspaceBody').innerText().catch(() => '<workspaceBody missing>');
    throw new Error('Voice failure UI did not render. Requests=' + voiceModuleRequests +
      ', failed=' + failedVoiceModuleRequests + ', body=' + diagnostics + '; ' + error.message);
  });
  assert.equal(failedVoiceModuleRequests, intentionalVoiceFailures, 'The initial Voice import transport attempts must receive the intentional HTTP 503 responses');
  const requestsBeforeUserRetry = voiceModuleRequests;
  await page.locator('[data-action="switch-studio"][data-studio="voice"]').last().click();
  await page.locator('#voice_text').waitFor({ timeout: 10000 });
  assert.ok(voiceModuleRequests > requestsBeforeUserRetry, 'Retry button must issue a new Voice module request');
  assert.deepEqual(pageErrors, [], 'A handled lazy-module failure and retry must not produce uncaught browser errors');
  console.log('Workspace module UI retry passed: first Voice import failed, explicit retry loaded the module.');

  const studios = ['chat', 'image', 'video', 'voice', 'music', 'library', 'history', 'profile', 'partner'];
  const samples = new Map();

  async function visit(studio) {
    await page.locator('#studioNav [data-action="switch-studio"][data-studio="' + studio + '"]').click();
    await page.waitForFunction((key) => {
      const active = document.querySelector('#studioNav [data-action="switch-studio"].active');
      return active?.getAttribute('data-studio') === key;
    }, studio);
    await page.waitForTimeout(35);
    return page.evaluate(() => ({
      nodes: document.getElementsByTagName('*').length,
      workspaceNodes: document.getElementById('workspaceBody')?.getElementsByTagName('*').length || 0,
      heapBytes: performance.memory?.usedJSHeapSize ?? null,
      studio: document.querySelector('#studioNav [data-action="switch-studio"].active')?.getAttribute('data-studio') || '',
    }));
  }

  for (const studio of studios) {
    samples.set(studio, await visit(studio));
  }

  for (let cycle = 0; cycle < 10; cycle += 1) {
    for (const studio of studios) await visit(studio);
  }

  await page.evaluate(() => { if (typeof window.gc === 'function') window.gc(); });
  await page.waitForTimeout(100);
  const finalSamples = new Map();
  for (const studio of studios) finalSamples.set(studio, await visit(studio));

  const results = studios.map((studio) => {
    const first = samples.get(studio);
    const last = finalSamples.get(studio);
    return {
      studio,
      initialDomNodes: first.nodes,
      finalDomNodes: last.nodes,
      deltaDomNodes: last.nodes - first.nodes,
      initialWorkspaceNodes: first.workspaceNodes,
      finalWorkspaceNodes: last.workspaceNodes,
      finalHeapBytes: last.heapBytes,
    };
  });

  console.log('NABEX workspace switching and memory diagnostics ' + JSON.stringify({
    cycles: 10,
    studioCount: studios.length,
    visits: 12 * studios.length,
    results,
    pageErrors,
  }));

  assert.deepEqual(pageErrors, [], 'Studio switching must not produce uncaught browser errors');
  for (const result of results) {
    assert.ok(Math.abs(result.deltaDomNodes) <= 80,
      result.studio + ' DOM node count drifted after repeated studio switching');
  }
  console.log('Workspace memory regression passed: 108 studio visits, stable per-studio DOM size, no uncaught page errors.');
} finally {
  await browser.close();
}
