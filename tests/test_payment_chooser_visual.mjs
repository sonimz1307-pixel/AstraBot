// Real Chromium coverage for the payment-method dialog at narrow mobile widths.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const browser = await chromium.launch({ headless: true });
const widths = [320, 375, 390, 430];

try {
  for (const width of widths) {
    const page = await browser.newPage({ viewport: { width, height: 760 } });
    await page.setContent(`
      <!doctype html>
      <html lang="ru">
        <head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
        <body>
          <button id="open-checkout" type="button">Пополнить баланс</button>
        </body>
      </html>
    `);
    await page.addScriptTag({ path: path.join(root, 'static/nabex-payments.js') });

    await page.locator('#open-checkout').focus();
    await page.evaluate(() => {
      window.checkoutResult = window.NabexPayments.choose(async () => ({
        status: 200,
        ok: true,
        json: async () => ({
          ok: true,
          default: 'legacy',
          methods: [
            { id: 'legacy', label: 'Карта / СБП' },
            { id: 'new', label: 'Карта / СБП — NABEX' },
          ],
        }),
      }));
    });

    const dialog = page.locator('dialog[aria-label="Способ оплаты"]');
    await dialog.waitFor({ state: 'visible' });
    const geometry = await dialog.evaluate(element => {
      const rect = element.getBoundingClientRect();
      return {
        left: rect.left,
        right: rect.right,
        width: rect.width,
        clientWidth: element.clientWidth,
        scrollWidth: element.scrollWidth,
        buttonCount: element.querySelectorAll('button').length,
      };
    });
    assert.ok(geometry.left >= 0, `dialog left edge clipped at ${width}px: ${JSON.stringify(geometry)}`);
    assert.ok(geometry.right <= width, `dialog right edge clipped at ${width}px: ${JSON.stringify(geometry)}`);
    assert.ok(geometry.width <= width - 39, `dialog exceeds mobile width at ${width}px`);
    assert.equal(geometry.buttonCount, 3);
    assert.ok(geometry.scrollWidth <= geometry.clientWidth, `dialog content overflows at ${width}px`);

    await dialog.locator('button').filter({ hasText: 'Карта / СБП — NABEX' }).click();
    assert.equal(await page.evaluate(() => window.checkoutResult), 'new');
    assert.equal(await dialog.count(), 0);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'open-checkout');

    // Escape must cancel without selecting a payment account.
    await page.evaluate(() => {
      window.checkoutResult = window.NabexPayments.choose(async () => ({
        status: 200,
        ok: true,
        json: async () => ({
          ok: true,
          default: 'legacy',
          methods: [{ id: 'legacy', label: 'Карта / СБП' }, { id: 'new', label: 'Карта / СБП — NABEX' }],
        }),
      }));
    });
    await dialog.waitFor({ state: 'visible' });
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(() => window.checkoutResult), null);
    assert.equal(await dialog.count(), 0);
    await page.close();

    // English UI must localize the dialog title, hint, method labels and cancel action.
    const englishPage = await browser.newPage({ viewport: { width, height: 760 } });
    await englishPage.setContent(`
      <!doctype html>
      <html lang="en">
        <head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
        <body><button id="open-checkout" type="button">Top up</button></body>
      </html>
    `);
    await englishPage.addScriptTag({ path: path.join(root, 'static/nabex-payments.js') });
    await englishPage.evaluate(() => {
      window.checkoutResult = window.NabexPayments.choose(async () => ({
        status: 200,
        ok: true,
        json: async () => ({
          ok: true,
          default: 'legacy',
          methods: [
            { id: 'legacy', label: 'Карта / СБП' },
            { id: 'new', label: 'Карта / СБП — NABEX' },
          ],
        }),
      }));
    });
    const englishDialog = englishPage.locator('dialog[aria-label="Payment method"]');
    await englishDialog.waitFor({ state: 'visible' });
    const englishText = await englishDialog.innerText();
    assert.match(englishText, /Payment method/);
    assert.match(englishText, /Choose how you want to continue to checkout/);
    assert.match(englishText, /Card \/ SBP/);
    assert.match(englishText, /Cancel/);
    assert.doesNotMatch(englishText, /[А-Яа-яЁё]/);
    await englishDialog.locator('button').filter({ hasText: 'Cancel' }).click();
    assert.equal(await englishPage.evaluate(() => window.checkoutResult), null);
    await englishPage.close();
  }

  console.log(`Payment chooser Chromium visual checks: ${widths.length} RU + EN viewport pairs passed`);
} finally {
  await browser.close();
}
