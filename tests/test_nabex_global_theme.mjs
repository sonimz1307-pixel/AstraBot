import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });

try {
  await page.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 15000 });
  const header = page.locator('.site-topbar--premium');
  await header.waitFor({ state: 'visible' });

  assert.equal(await header.count(), 1, 'There must be exactly one premium header.');
  assert.equal(await header.locator('.site-primary-nav a').count(), 5, 'Existing navigation links, including Trend Studio, must be preserved.');
  assert.equal(await page.locator('.showcase-hero h1').innerText(), 'Создавайте Image, Video, Music и Voice в одном месте', 'The approved work is header/theme only; landing content must remain unchanged.');
  for (const selector of [
    '.site-primary-nav a[href="#showcaseStudios"]',
    '.site-primary-nav a[href="/ai-video-generator/"]',
    '.site-primary-nav a[href="/blog/"]',
    '.site-primary-nav a[href="/trends"]',
    '.site-primary-nav a[href="./tariffs.html"]',
    '[data-action="toggle-theme"]',
    '[data-action="set-language"][data-language="ru"]',
    '[data-action="set-language"][data-language="en"]',
    '.site-profile-button[data-action="switch-studio"]',
    '.site-workspace-button[data-action="open-workspace"]'
  ]) {
    assert.equal(await header.locator(selector).count(), 1, `Missing header control: ${selector}`);
  }

  await page.screenshot({ path: 'test-results/nabex-header-dark-1440.png' });

  await header.locator('[data-action="toggle-theme"]').click();
  await page.waitForTimeout(250);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
  const lightPage = await page.evaluate(() => ({
    text: getComputedStyle(document.documentElement).getPropertyValue('--text').trim(),
    ink: getComputedStyle(document.documentElement).getPropertyValue('--theme-ink-rgb').trim(),
    bodyBackground: getComputedStyle(document.body).backgroundImage,
    heroBackground: getComputedStyle(document.querySelector('.showcase-hero')).backgroundImage
  }));
  assert.equal(lightPage.text, '#2b2217');
  assert.equal(lightPage.ink, '43, 34, 23');
  assert.match(lightPage.bodyBackground, /252, 250, 246/);
  assert.match(lightPage.heroBackground, /255, 254, 250/);
  const lightShowcase = await page.evaluate(() => ({
    heading: getComputedStyle(document.querySelector('.showcase-hero h1')).color,
    lead: getComputedStyle(document.querySelector('.showcase-hero__lead')).color,
    secondaryButton: getComputedStyle(document.querySelector('.showcase-hero__actions .btn.ghost')).color,
    trustStrip: getComputedStyle(document.querySelector('.trust-strip')).backgroundColor,
    useCase: getComputedStyle(document.querySelector('.use-case-card')).color
  }));
  assert.equal(lightShowcase.heading, 'rgb(43, 34, 23)', 'Light-theme hero heading must use dark readable text.');
  assert.equal(lightShowcase.lead, 'rgb(118, 107, 93)', 'Light-theme hero description must use warm muted text.');
  assert.equal(lightShowcase.secondaryButton, 'rgb(59, 45, 29)', 'Secondary hero action must remain readable in light mode.');
  assert.match(lightShowcase.trustStrip, /255, 253, 249/, 'Landing category strip must use a light surface.');
  assert.equal(lightShowcase.useCase, 'rgb(43, 34, 23)', 'Use-case cards must use dark readable text in light mode.');
  await page.screenshot({ path: 'test-results/nabex-header-light-1440.png' });

  await header.locator('[data-action="set-language"][data-language="en"]').click();
  const navLabels = await header.locator('.site-primary-nav a span[data-label-en]').allInnerTexts();
  assert.deepEqual(navLabels, ['Studios', 'AI Video', 'Blog', 'Trend Studio', 'Pricing']);
  assert.equal(await header.locator('[data-language="en"]').getAttribute('aria-pressed'), 'true');

  await page.reload({ waitUntil: 'domcontentloaded', timeout: 15000 });
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light', 'Theme preference must persist after reload.');
  assert.deepEqual(
    await page.locator('.site-primary-nav a span[data-label-en]').allInnerTexts(),
    ['Studios', 'AI Video', 'Blog', 'Trend Studio', 'Pricing'],
    'Language preference must persist after reload.'
  );

  await page.locator('.site-workspace-button').click();
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'));
  const workspaceThemeToggle = page.locator('.workspace-theme-toggle');
  assert.equal(await workspaceThemeToggle.isVisible(), true, 'Desktop Workspace must keep the global theme control.');
  await workspaceThemeToggle.click();
  await page.waitForTimeout(220);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark');
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--text').trim()), '#f7f4ef');
  await workspaceThemeToggle.click();
  await page.waitForTimeout(220);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
  const workspaceLight = await page.evaluate(() => ({
    shellBackground: getComputedStyle(document.querySelector('.workspace-shell')).backgroundColor,
    inputBackground: getComputedStyle(document.querySelector('.workspace-shell input, .workspace-shell textarea') || document.body).backgroundColor,
    text: getComputedStyle(document.body).getPropertyValue('--premium-text').trim(),
    accent: getComputedStyle(document.body).getPropertyValue('--premium-accent').trim()
  }));
  assert.match(workspaceLight.shellBackground, /255, 253, 249/);
  assert.equal(workspaceLight.inputBackground, 'rgb(255, 254, 250)');
  assert.equal(workspaceLight.text, '#2b2217', 'Workspace light theme must use the shared graphite text palette.');
  assert.equal(workspaceLight.accent, '#a65c0c', 'Workspace light theme must use the shared amber accent palette.');
  await page.screenshot({ path: 'test-results/nabex-workspace-light-1440.png' });

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 1 });
  await mobile.addInitScript(() => sessionStorage.setItem('nabex:mobileSplashSeen', '1'));
  await mobile.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 15000 });
  await mobile.waitForFunction(() => document.body.classList.contains('workspace-view'));
  const mobileThemeToggle = mobile.locator('.mobile-theme-toggle');
  await mobileThemeToggle.waitFor({ state: 'visible' });
  assert.equal(await mobile.locator('.mobile-appbar').evaluate((node) => node.scrollWidth > node.clientWidth + 2), false, 'Mobile Workspace appbar must not overflow.');
  await mobileThemeToggle.click();
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const mobileLanguageDebug = await mobile.evaluate(() => {
    const select = document.querySelector('.mobile-appbar .global-language-select');
    const trigger = document.querySelector('.mobile-appbar .ab-select-trigger');
    const container = select?.closest('.language-switcher--mobile');
    return {
      theme: document.documentElement.dataset.theme,
      bodyClass: document.body.className,
      selectClass: select?.className,
      triggerClass: trigger?.className,
      triggerMatches: trigger?.matches('html[data-theme="light"] body.workspace-view .ab-select-trigger'),
      triggerInlineStyle: trigger?.getAttribute('style'),
      triggerBackground: trigger ? getComputedStyle(trigger).backgroundColor : null,
      triggerBackgroundImage: trigger ? getComputedStyle(trigger).backgroundImage : null,
      triggerText: trigger ? getComputedStyle(trigger).color : null,
      containerBackground: getComputedStyle(container).backgroundColor,
      matchingRules: trigger ? [...document.styleSheets].flatMap(sheet => {
        try {
          return [...sheet.cssRules].filter(rule => rule.selectorText && trigger.matches(rule.selectorText) && rule.selectorText.includes('ab-select-trigger')).map(rule => ({ href: sheet.href, selector: rule.selectorText, style: rule.style.cssText }));
        } catch (_) { return []; }
      }) : [],
      themeStylesheet: [...document.styleSheets].map(sheet => sheet.href).filter(Boolean).find(url => url.includes('premium-theme.css')) || null
    };
  });
  console.log('Mobile language selector diagnostics:', JSON.stringify(mobileLanguageDebug));
  const mobileSurfaces = await mobile.evaluate(() => ({
    appbar: getComputedStyle(document.querySelector('.mobile-appbar')).backgroundColor,
    bottomBar: getComputedStyle(document.querySelector('.mobile-bottom-bar')).backgroundColor,
    languageBackground: getComputedStyle(document.querySelector('.mobile-appbar .ab-select-trigger')).backgroundColor,
    languageText: getComputedStyle(document.querySelector('.mobile-appbar .ab-select-trigger')).color
  }));
  assert.match(mobileSurfaces.appbar, /255, 253, 249/);
  assert.match(mobileSurfaces.bottomBar, /255, 253, 249/);
  assert.equal(mobileSurfaces.languageBackground, 'rgb(255, 254, 250)', 'Mobile language selector must not retain its dark background in light mode.');
  assert.equal(mobileSurfaces.languageText, 'rgb(43, 34, 23)', 'Mobile language selector text must use graphite in light mode.');
  await mobile.screenshot({ path: 'test-results/nabex-workspace-mobile-light-390.png' });
  await mobile.reload({ waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'light', { timeout: 10000 });
  await mobileThemeToggle.click();
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await mobile.close();
  console.log('NABEX global premium theme checks passed.');
} finally {
  await browser.close();
}
