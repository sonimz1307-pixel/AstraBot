import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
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
    'Открыть Image Studio — Nano Banana 2.6',
    'Открыть Video Studio — Kling 3.0',
  ]);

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
    const dialog = document.getElementById('nabex-a11y-test-dialog');
    const alertDialog = document.getElementById('nabex-a11y-test-alertdialog');
    const button = document.getElementById('nabex-a11y-test-button');
    return !!(frame?.getAttribute('title') || '').trim()
      && !!(dialog?.getAttribute('aria-labelledby') || '').trim()
      && !!(alertDialog?.getAttribute('aria-label') || '').trim()
      && !!(button?.getAttribute('aria-label') || '').trim();
  }, { timeout: 10000 });

  const dynamicLabels = await page.evaluate(() => ({
    frameTitle: document.getElementById('nabex-a11y-test-frame')?.getAttribute('title'),
    dialogLabelledBy: document.getElementById('nabex-a11y-test-dialog')?.getAttribute('aria-labelledby'),
    dialogHeadingId: document.querySelector('#nabex-a11y-test-dialog h2')?.id,
    alertDialogLabel: document.getElementById('nabex-a11y-test-alertdialog')?.getAttribute('aria-label'),
    buttonLabel: document.getElementById('nabex-a11y-test-button')?.getAttribute('aria-label'),
  }));

  assert.equal(dynamicLabels.frameTitle, 'Встроенный компонент NABEX');
  assert.equal(dynamicLabels.dialogLabelledBy, dynamicLabels.dialogHeadingId);
  assert.equal(dynamicLabels.alertDialogLabel, 'Диалог NABEX');
  assert.equal(dynamicLabels.buttonLabel, 'Открыть Video Studio');

  console.log('Desktop accessibility smoke passed: buttons, iframe/frame titles and dialog names.');
  await page.close();
} finally {
  await browser.close();
}
