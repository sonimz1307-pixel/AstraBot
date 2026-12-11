import { chromium } from 'playwright';
import { mkdir, writeFile } from 'node:fs/promises';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const studios = ['image', 'video', 'music', 'voice', 'profile', 'history', 'billing', 'partner'];
const browser = await chromium.launch({ headless: true });
const report = {
  generatedAt: new Date().toISOString(),
  baseUrl,
  language: 'en',
  studios: {},
};

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });
  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  const languageSwitcher = page.locator('.language-switcher--segmented:visible').first();
  const englishLanguageButton = languageSwitcher.locator('[data-action="set-language"][data-language="en"]');
  await englishLanguageButton.waitFor({ state: 'visible' });
  await englishLanguageButton.click();
  await page.waitForFunction(() => document.querySelector('.language-switcher--segmented [data-language="en"]')?.getAttribute('aria-pressed') === 'true');
  await page.waitForFunction(() => document.documentElement.lang === 'en'
    && localStorage.getItem('nabex:interfaceLanguage') === 'en');
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.lang === 'en'
    && localStorage.getItem('nabex:interfaceLanguage') === 'en');
  report.languagePersistenceAfterReload = true;
  await page.locator('[data-action="open-workspace"]').first().click();
  await page.locator('#studioNav').waitFor({ state: 'visible' });

  for (const studio of studios) {
    const navItem = page.locator(`#studioNav [data-action="switch-studio"][data-studio="${studio}"]`);
    if (await navItem.count() === 0 && studio === 'billing') {
      await page.evaluate(() => {
        const workspace = document.querySelector('#workspaceBody');
        if (typeof renderBillingWorkspace !== 'function' || !workspace) {
          throw new Error('Prepared Billing renderer is unavailable');
        }
        workspace.innerHTML = renderBillingWorkspace();
        if (typeof applyInterfaceTranslations === 'function') {
          applyInterfaceTranslations(workspace);
        }
      });
      await page.locator('#workspaceBody .billing-history-list').waitFor({ state: 'visible' });
      await page.locator('#workspaceBody .balance-history-filters [data-action="balance-history-filter"]').first().waitFor({ state: 'visible' });
      report.studios[studio] = { status: 'audited', untranslated: [], access: 'isolated-renderer' };
    } else if (await navItem.count() === 0) {
      report.studios[studio] = { status: 'not-present-in-primary-nav', untranslated: [] };
      continue;
    } else {
      await navItem.click();
    }
    await page.waitForTimeout(120);
    const untranslated = await page.evaluate(() => {
      const ignored = 'SCRIPT, STYLE, NOSCRIPT, TEXTAREA, INPUT, SELECT, OPTION';
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const matches = [];
      while (walker.nextNode()) {
        const node = walker.currentNode;
        const parent = node.parentElement;
        if (!parent || parent.closest(ignored) || parent.closest('[contenteditable="true"]')) continue;
        const style = getComputedStyle(parent);
        if (style.display === 'none' || style.visibility === 'hidden' || parent.getClientRects().length === 0) continue;
        const value = String(node.nodeValue || '').replace(/\s+/g, ' ').trim();
        if (!value || !/[А-Яа-яЁё]/.test(value)) continue;
        matches.push({
          text: value.slice(0, 180),
          tag: parent.tagName.toLowerCase(),
          id: parent.id || '',
          className: typeof parent.className === 'string' ? parent.className.slice(0, 100) : '',
        });
      }
      for (const element of document.body.querySelectorAll('[placeholder], [aria-label], [title]')) {
        if (element.closest(ignored)) continue;
        const style = getComputedStyle(element);
        if (style.display === 'none' || style.visibility === 'hidden' || element.getClientRects().length === 0) continue;
        for (const attribute of ['placeholder', 'aria-label', 'title']) {
          const value = String(element.getAttribute(attribute) || '').replace(/\s+/g, ' ').trim();
          if (!value || !/[А-Яа-яЁё]/.test(value)) continue;
          matches.push({
            text: value.slice(0, 180),
            attribute,
            tag: element.tagName.toLowerCase(),
            id: element.id || '',
            className: typeof element.className === 'string' ? element.className.slice(0, 100) : '',
          });
        }
      }
      return [...new Map(matches.map((item) => [JSON.stringify(item), item])).values()];
    });
    report.studios[studio] = { status: 'audited', untranslated };
    console.log(`Localization audit ${studio}: ${untranslated.length} visible Russian text node(s)`);
  }

  await mkdir('test-results/localization', { recursive: true });
  await writeFile('test-results/localization/english-localization-audit.json', JSON.stringify(report, null, 2));
  const untranslatedCount = Object.values(report.studios).reduce((total, studio) => total + (studio.untranslated || []).length, 0);
  if (untranslatedCount > 0) {
    throw new Error(`English localization audit found ${untranslatedCount} untranslated visible text node(s). See test-results/localization/english-localization-audit.json.`);
  }
  await context.close();
} finally {
  await browser.close();
}
