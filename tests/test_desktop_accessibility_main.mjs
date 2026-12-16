import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import axe from 'axe-core';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const htmlSource = await readFile(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8');
const appSource = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');

const staticFeaturedButtons = Array.from(
  htmlSource.matchAll(/<button\b(?=[^>]*class="[^"]*\bfeatured-card\b)[^>]*>/g),
  (match) => match[0]
);
assert.equal(staticFeaturedButtons.length, 3, 'Expected exactly three static featured model cards');
assert.deepEqual(
  staticFeaturedButtons.map((tag) => tag.match(/aria-label="([^"]+)"/)?.[1]),
  [
    'Открыть Video Studio — Seedance 2.0',
    'Открыть Image Studio — Nano Banana',
    'Открыть Video Studio — Kling 3.0',
  ],
  'Featured cards must be labelled in the source HTML before JavaScript runs'
);

assert.ok(appSource.includes('aria-labelledby="authModalTitle"'));
assert.ok(appSource.includes('id="authModalTitle"'));
assert.ok(appSource.includes('aria-labelledby="promptLibraryModalTitle"'));
assert.ok(appSource.includes('id="promptLibraryModalTitle"'));

const browser = await chromium.launch({ headless: true });

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.body.classList.contains('showcase-view'));

  await page.waitForFunction(() => {
    const cards = Array.from(document.querySelectorAll('.featured-card'));
    return cards.length === 3 && cards.every((button) => (button.getAttribute('aria-label') || '').trim());
  }, { timeout: 10000 });

  const featuredLabels = await page.locator('.featured-card').evaluateAll((buttons) =>
    buttons.map((button) => button.getAttribute('aria-label'))
  );
  assert.deepEqual(featuredLabels, [
    'Открыть Video Studio — Seedance 2.0',
    'Открыть Image Studio — Nano Banana',
    'Открыть Video Studio — Kling 3.0',
  ]);

  const unnamedVisibleButtons = await page.evaluate(() => {
    function hasAccessibleName(button) {
      if ((button.getAttribute('aria-label') || '').trim()) return true;
      const labelledBy = (button.getAttribute('aria-labelledby') || '')
        .trim()
        .split(/\s+/)
        .filter(Boolean)
        .map((id) => document.getElementById(id)?.textContent || '')
        .join(' ')
        .trim();
      if (labelledBy) return true;
      if ((button.getAttribute('title') || '').trim()) return true;
      const clone = button.cloneNode(true);
      clone.querySelectorAll('[aria-hidden="true"], svg, script, style').forEach((node) => node.remove());
      return (clone.innerText || clone.textContent || '').trim().length > 0;
    }

    return Array.from(document.querySelectorAll('button'))
      .filter((button) => {
        const style = window.getComputedStyle(button);
        return style.display !== 'none'
          && style.visibility !== 'hidden'
          && button.getClientRects().length > 0
          && !hasAccessibleName(button);
      })
      .map((button) => ({
        action: button.getAttribute('data-action') || '',
        id: button.id || '',
        className: typeof button.className === 'string' ? button.className : '',
      }));
  });
  assert.deepEqual(unnamedVisibleButtons, [], 'Every visible Desktop button must have an accessible name');

  await page.evaluate(() => {
    const frame = document.createElement('iframe');
    frame.id = 'nabex-a11y-main-generic-frame';
    document.body.appendChild(frame);

    const telegramFrame = document.createElement('iframe');
    telegramFrame.id = 'nabex-a11y-main-telegram-frame';
    telegramFrame.src = 'https://oauth.telegram.org/embed/test';
    document.body.appendChild(telegramFrame);

    const delayedFrame = document.createElement('iframe');
    delayedFrame.id = 'nabex-a11y-main-delayed-frame';
    document.body.appendChild(delayedFrame);
    delayedFrame.src = 'https://oauth.telegram.org/embed/delayed';

    const dialog = document.createElement('div');
    dialog.id = 'nabex-a11y-main-dialog';
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-labelledby', 'missing-dialog-heading');
    dialog.innerHTML = '<h2>Тестовое окно NABEX</h2>';
    document.body.appendChild(dialog);

    const alertDialog = document.createElement('div');
    alertDialog.id = 'nabex-a11y-main-alertdialog';
    alertDialog.setAttribute('role', 'alertdialog');
    alertDialog.setAttribute('aria-label', ' ');
    document.body.appendChild(alertDialog);

    const button = document.createElement('button');
    button.id = 'nabex-a11y-main-button';
    button.setAttribute('data-action', 'open-workspace');
    button.setAttribute('data-studio', 'video');
    button.setAttribute('aria-labelledby', 'missing-button-label');
    document.body.appendChild(button);
  });

  await page.waitForFunction(() => {
    const ids = [
      'nabex-a11y-main-generic-frame',
      'nabex-a11y-main-telegram-frame',
      'nabex-a11y-main-delayed-frame',
      'nabex-a11y-main-dialog',
      'nabex-a11y-main-alertdialog',
      'nabex-a11y-main-button',
    ];
    return ids.every((id) => {
      const element = document.getElementById(id);
      if (!element) return false;
      if (element.tagName === 'IFRAME') return !!(element.getAttribute('title') || '').trim();
      if (id === 'nabex-a11y-main-dialog') return !!(element.getAttribute('aria-labelledby') || '').trim();
      return !!(element.getAttribute('aria-label') || '').trim();
    });
  }, { timeout: 10000 });

  assert.equal(await page.locator('#nabex-a11y-main-generic-frame').getAttribute('title'), 'Встроенный компонент NABEX');
  assert.equal(await page.locator('#nabex-a11y-main-telegram-frame').getAttribute('title'), 'Виджет авторизации Telegram');
  assert.equal(await page.locator('#nabex-a11y-main-delayed-frame').getAttribute('title'), 'Виджет авторизации Telegram');
  assert.equal(await page.locator('#nabex-a11y-main-alertdialog').getAttribute('aria-label'), 'Диалог NABEX');
  assert.equal(await page.locator('#nabex-a11y-main-button').getAttribute('aria-label'), 'Открыть Video Studio');

  await page.evaluate(() => {
    if (typeof window.openAuthModal !== 'function') throw new Error('Auth modal entry point is unavailable');
    window.openAuthModal('login');
  });
  await page.waitForFunction(() => {
    const dialog = document.querySelector('#authModalRoot [role="dialog"]');
    const labelledBy = dialog?.getAttribute('aria-labelledby') || '';
    return !!labelledBy && !!document.getElementById(labelledBy)?.textContent.trim();
  }, { timeout: 10000 });

  await page.addScriptTag({ content: axe.source });
  const audit = await page.evaluate(async () => {
    const results = await window.axe.run(document, {
      runOnly: {
        type: 'rule',
        values: ['button-name', 'frame-title', 'aria-dialog-name'],
      },
    });
    return {
      violations: results.violations.map((violation) => ({
        id: violation.id,
        nodes: violation.nodes.map((node) => ({ target: node.target, summary: node.failureSummary })),
      })),
      passes: results.passes.map((rule) => rule.id),
    };
  });

  assert.deepEqual(audit.violations, [], 'The three PageSpeed accessibility rules must have zero violations');
  for (const rule of ['button-name', 'frame-title', 'aria-dialog-name']) {
    assert.ok(audit.passes.includes(rule), 'Expected rule to pass: ' + rule);
  }

  console.log('Main-branch desktop accessibility passed: button-name, frame-title and aria-dialog-name.');
  await page.close();
} finally {
  await browser.close();
}
