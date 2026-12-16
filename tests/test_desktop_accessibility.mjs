import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import axe from 'axe-core';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const htmlSource = await readFile(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8');
const staticFeaturedButtons = Array.from(htmlSource.matchAll(/<button\b(?=[^>]*class="[^"]*\bfeatured-card\b)[^>]*>/g), (match) => match[0]);
assert.equal(staticFeaturedButtons.length, 3, 'Expected exactly three static featured model cards');
assert.deepEqual(staticFeaturedButtons.map((tag) => tag.match(/aria-label="([^"]+)"/)?.[1]), [
  'Открыть Video Studio — Seedance 2.0',
  'Открыть Image Studio — Nano Banana',
  'Открыть Video Studio — Kling 3.0',
], 'Featured cards must be labelled in the source HTML before JavaScript runs');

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
    return cards.length >= 3 && cards.every((button) => (button.getAttribute('aria-label') || '').trim());
  }, { timeout: 10000 });

  const featuredLabels = await page.locator('.featured-card').evaluateAll((buttons) =>
    buttons.map((button) => button.getAttribute('aria-label'))
  );
  assert.deepEqual(featuredLabels.slice(0, 3), [
    'Открыть Video Studio — Seedance 2.0',
    'Открыть Image Studio — Nano Banana',
    'Открыть Video Studio — Kling 3.0',
  ]);

  await page.locator('.language-option[data-language="en"]').click();
  const englishFeaturedLabels = await page.locator('.featured-card').evaluateAll((buttons) =>
    buttons.map((button) => button.getAttribute('aria-label'))
  );
  assert.deepEqual(englishFeaturedLabels.slice(0, 3), [
    'Open Video Studio — Seedance 2.0',
    'Open Image Studio — Nano Banana',
    'Open Video Studio — Kling 3.0',
  ]);
  await page.locator('.language-option[data-language="ru"]').click();

  const unnamedVisibleButtons = await page.evaluate(() => {
    function hasAccessibleName(button) {
      const ariaLabel = (button.getAttribute('aria-label') || '').trim();
      if (ariaLabel) return true;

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
        const visible = style.display !== 'none'
          && style.visibility !== 'hidden'
          && button.getClientRects().length > 0;
        return visible && !hasAccessibleName(button);
      })
      .map((button) => ({
        action: button.getAttribute('data-action') || '',
        id: button.id || '',
        className: typeof button.className === 'string' ? button.className : '',
        text: (button.innerText || button.textContent || '').trim(),
      }));
  });
  assert.deepEqual(unnamedVisibleButtons, [], 'Every visible Desktop button must have an accessible name');

  await page.evaluate(() => {
    const frame = document.createElement('iframe');
    frame.id = 'nabex-a11y-test-frame';
    document.body.appendChild(frame);

    const telegramFrame = document.createElement('iframe');
    telegramFrame.id = 'nabex-a11y-test-telegram-frame';
    telegramFrame.src = 'https://oauth.telegram.org/embed/test';
    document.body.appendChild(telegramFrame);

    const delayedFrame = document.createElement('iframe');
    delayedFrame.id = 'nabex-a11y-test-delayed-frame';
    document.body.appendChild(delayedFrame);
    delayedFrame.src = 'https://oauth.telegram.org/embed/delayed';

    const dialog = document.createElement('div');
    dialog.id = 'nabex-a11y-test-dialog';
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-labelledby', 'missing-dialog-heading');
    dialog.innerHTML = '<h2>Тестовое окно NABEX</h2>';
    document.body.appendChild(dialog);

    const alertDialog = document.createElement('div');
    alertDialog.id = 'nabex-a11y-test-alertdialog';
    alertDialog.setAttribute('role', 'alertdialog');
    alertDialog.setAttribute('aria-label', ' ');
    document.body.appendChild(alertDialog);

    const button = document.createElement('button');
    button.id = 'nabex-a11y-test-button';
    button.setAttribute('data-action', 'open-workspace');
    button.setAttribute('data-studio', 'video');
    button.setAttribute('aria-labelledby', 'missing-button-label');
    document.body.appendChild(button);
  });

  await page.waitForFunction(() => {
    const frame = document.getElementById('nabex-a11y-test-frame');
    const telegramFrame = document.getElementById('nabex-a11y-test-telegram-frame');
    const delayedFrame = document.getElementById('nabex-a11y-test-delayed-frame');
    const dialog = document.getElementById('nabex-a11y-test-dialog');
    const alertDialog = document.getElementById('nabex-a11y-test-alertdialog');
    const button = document.getElementById('nabex-a11y-test-button');
    return !!(frame?.getAttribute('title') || '').trim()
      && !!(telegramFrame?.getAttribute('title') || '').trim()
      && !!(delayedFrame?.getAttribute('title') || '').trim()
      && !!(dialog?.getAttribute('aria-labelledby') || '').trim()
      && !!(alertDialog?.getAttribute('aria-label') || '').trim()
      && !!(button?.getAttribute('aria-label') || '').trim();
  }, { timeout: 10000 });

  const dynamicLabels = await page.evaluate(() => ({
    frameTitle: document.getElementById('nabex-a11y-test-frame')?.getAttribute('title'),
    telegramFrameTitle: document.getElementById('nabex-a11y-test-telegram-frame')?.getAttribute('title'),
    delayedFrameTitle: document.getElementById('nabex-a11y-test-delayed-frame')?.getAttribute('title'),
    dialogLabelledBy: document.getElementById('nabex-a11y-test-dialog')?.getAttribute('aria-labelledby'),
    dialogHeadingId: document.querySelector('#nabex-a11y-test-dialog h2')?.id,
    alertDialogLabel: document.getElementById('nabex-a11y-test-alertdialog')?.getAttribute('aria-label'),
    buttonLabel: document.getElementById('nabex-a11y-test-button')?.getAttribute('aria-label'),
  }));

  assert.equal(dynamicLabels.frameTitle, 'Встроенный компонент NABEX');
  assert.equal(dynamicLabels.telegramFrameTitle, 'Виджет авторизации Telegram');
  assert.equal(dynamicLabels.delayedFrameTitle, 'Виджет авторизации Telegram');
  assert.equal(dynamicLabels.dialogLabelledBy, dynamicLabels.dialogHeadingId);
  assert.equal(dynamicLabels.alertDialogLabel, 'Диалог NABEX');
  assert.equal(dynamicLabels.buttonLabel, 'Открыть Video Studio');

  await page.evaluate(() => {
    if (typeof window.openAuthModal !== 'function') throw new Error('Auth modal entry point is unavailable');
    window.openAuthModal('login');
  });
  await page.waitForFunction(() => {
    const dialog = document.querySelector('#authModalRoot [role="dialog"]');
    const labelledBy = dialog?.getAttribute('aria-labelledby') || '';
    return !!labelledBy && !!document.getElementById(labelledBy)?.textContent.trim();
  }, { timeout: 10000 });
  const authDialogName = await page.locator('#authModalRoot [role="dialog"]').getAttribute('aria-labelledby');
  assert.equal(authDialogName, 'authModalTitle');

  await page.addScriptTag({ content: axe.source });
  const lighthouseEquivalentAudit = await page.evaluate(async () => {
    const results = await window.axe.run(document, {
      runOnly: {
        type: 'rule',
        values: ['button-name', 'frame-title', 'aria-dialog-name'],
      },
    });
    return {
      violations: results.violations.map((violation) => ({
        id: violation.id,
        impact: violation.impact,
        nodes: violation.nodes.map((node) => ({
          target: node.target,
          summary: node.failureSummary,
        })),
      })),
      passes: results.passes.map((rule) => rule.id),
    };
  });

  assert.deepEqual(
    lighthouseEquivalentAudit.violations,
    [],
    'PageSpeed-equivalent button-name, frame-title and aria-dialog-name rules must have zero violations'
  );
  assert.ok(lighthouseEquivalentAudit.passes.includes('button-name'));
  assert.ok(lighthouseEquivalentAudit.passes.includes('frame-title'));
  assert.ok(lighthouseEquivalentAudit.passes.includes('aria-dialog-name'));

  console.log('Desktop accessibility passed: PageSpeed-equivalent button-name, frame-title and aria-dialog-name audits.');
  await page.close();
} finally {
  await browser.close();
}
