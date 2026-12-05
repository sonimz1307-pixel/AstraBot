import { chromium } from 'playwright';
import { mkdir } from 'node:fs/promises';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const viewports = [320, 375, 390, 430, 768, 1024];
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ deviceScaleFactor: 1 });

try {
  await mkdir('test-results/mobile', { recursive: true });
  for (const width of viewports) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
    await page.locator('body.showcase-view').waitFor({ state: 'visible' });
    await page.evaluate(() => document.fonts.ready);

    const metrics = await page.evaluate(() => ({
      viewport: window.innerWidth,
      document: document.documentElement.scrollWidth,
      body: document.body.scrollWidth,
      title: document.querySelector('.showcase-hero h1')?.getBoundingClientRect().toJSON() ?? null,
      primaryAction: document.querySelector('.showcase-hero__actions .btn')?.getBoundingClientRect().toJSON() ?? null,
    }));

    if (metrics.document > metrics.viewport + 1 || metrics.body > metrics.viewport + 1) {
      throw new Error(`Horizontal overflow at ${width}px: document=${metrics.document}, body=${metrics.body}`);
    }
    if (!metrics.title || metrics.title.width <= 0 || metrics.title.right > width + 1) {
      throw new Error(`Hero title is clipped or missing at ${width}px`);
    }
    if (!metrics.primaryAction || metrics.primaryAction.width <= 0 || metrics.primaryAction.right > width + 1) {
      throw new Error(`Primary action is clipped or missing at ${width}px`);
    }

    await page.screenshot({ path: `test-results/mobile/viewport-${width}.png`, fullPage: true });
    console.log(`Responsive visual smoke passed at ${width}px`);
  }
} finally {
  await browser.close();
}
