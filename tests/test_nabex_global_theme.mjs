import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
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
    '[data-header-action="toggle-theme"], [data-action="toggle-theme"]',
    '[data-header-action="set-language"][data-language="ru"], [data-action="set-language"][data-language="ru"]',
    '[data-header-action="set-language"][data-language="en"], [data-action="set-language"][data-language="en"]',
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
    rootBackground: getComputedStyle(document.documentElement).backgroundImage,
    bodyBackground: getComputedStyle(document.body).backgroundImage,
    heroBackground: getComputedStyle(document.querySelector('.showcase-hero')).backgroundImage
  }));
  assert.equal(lightPage.text, '#2b2217');
  assert.equal(lightPage.ink, '43, 34, 23');
  assert.match(lightPage.rootBackground, /252, 250, 246/, 'The document canvas must use the light palette below the first viewport.');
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
  const lowerLanding = await page.evaluate(() => {
    const modelCard = document.querySelector('.model-feature-card');
    const studioCard = document.querySelector('.showcase-card:not(.media-surface)');
    const mediaCard = document.querySelector('.showcase-card.media-surface');
    const footerLink = document.querySelector('.site-footer-link');
    const socialLink = document.querySelector('.site-social-link');
    return {
      modelCardColor: modelCard ? getComputedStyle(modelCard).color : null,
      modelCardBackground: modelCard ? getComputedStyle(modelCard).backgroundImage : null,
      modelTitle: modelCard?.querySelector('strong') ? getComputedStyle(modelCard.querySelector('strong')).color : null,
      modelDescription: modelCard?.querySelector('.model-feature-card__description') ? getComputedStyle(modelCard.querySelector('.model-feature-card__description')).color : null,
      studioCardColor: studioCard ? getComputedStyle(studioCard).color : null,
      studioCardBackground: studioCard ? getComputedStyle(studioCard).backgroundImage : null,
      mediaCardBackground: mediaCard ? getComputedStyle(mediaCard).backgroundColor : null,
      footerLinkColor: footerLink ? getComputedStyle(footerLink).color : null,
      footerLinkBackground: footerLink ? getComputedStyle(footerLink).backgroundImage : null,
      socialLinkColor: socialLink ? getComputedStyle(socialLink).color : null,
      socialLinkBackground: socialLink ? getComputedStyle(socialLink).backgroundImage : null
    };
  });
  assert.equal(lowerLanding.modelCardColor, 'rgb(43, 34, 23)', 'Model cards must use graphite text in light mode.');
  assert.match(lowerLanding.modelCardBackground, /255, 254, 250/, 'Model cards must use a warm light surface.');
  assert.equal(lowerLanding.modelTitle, 'rgb(43, 34, 23)');
  assert.equal(lowerLanding.modelDescription, 'rgb(118, 107, 93)');
  assert.equal(lowerLanding.studioCardColor, 'rgb(43, 34, 23)', 'Non-media studio cards must use graphite text.');
  assert.match(lowerLanding.studioCardBackground, /255, 254, 250/, 'Non-media studio cards must use a warm light surface.');
  assert.match(lowerLanding.mediaCardBackground, /19, 28, 61/, 'Real media preview cards must retain their dark canvas.');
  assert.equal(lowerLanding.footerLinkColor, 'rgb(43, 34, 23)');
  assert.match(lowerLanding.footerLinkBackground, /255, 254, 250/, 'Footer links must use a warm light surface.');
  assert.equal(lowerLanding.socialLinkColor, 'rgb(43, 34, 23)');
  assert.match(lowerLanding.socialLinkBackground, /255, 254, 250/, 'Social links must use a warm light surface.');
  await page.screenshot({ path: 'test-results/nabex-header-light-1440.png' });
  await page.screenshot({ path: 'test-results/nabex-showcase-light-full.png', fullPage: true });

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
  const mobileAppbar = mobile.locator('.mobile-appbar');
  const mobileBottomBar = mobile.locator('.mobile-bottom-bar');
  const mobileLanguageSelect = mobile.locator('.mobile-appbar select.global-language-select');
  await mobileAppbar.waitFor({ state: 'visible' });
  await mobileBottomBar.waitFor({ state: 'visible' });
  await mobileLanguageSelect.waitFor({ state: 'visible' });
  assert.equal(await mobileAppbar.evaluate((node) => node.scrollWidth > node.clientWidth + 2), false, 'Mobile Workspace appbar must not overflow.');
  await mobileThemeToggle.click();
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const mobileSurfaces = await mobile.evaluate(() => {
    const appbar = document.querySelector('.mobile-appbar');
    const bottomBar = document.querySelector('.mobile-bottom-bar');
    const languageSelect = document.querySelector('.mobile-appbar select.global-language-select');
    const languageContainer = languageSelect?.closest('.language-switcher--mobile');
    return {
      appbar: appbar ? getComputedStyle(appbar).backgroundColor : null,
      bottomBar: bottomBar ? getComputedStyle(bottomBar).backgroundColor : null,
      languageBackground: languageSelect ? getComputedStyle(languageSelect).backgroundColor : null,
      languageText: languageSelect ? getComputedStyle(languageSelect).color : null,
      languagePickerVisible: !!languageSelect && !languageSelect.classList.contains('native-select-hidden'),
      languageContainerBackground: languageContainer ? getComputedStyle(languageContainer).backgroundColor : null
    };
  });
  assert.match(mobileSurfaces.appbar, /255, 253, 249/);
  assert.match(mobileSurfaces.bottomBar, /255, 253, 249/);
  assert.equal(mobileSurfaces.languageContainerBackground, 'rgb(255, 254, 250)', 'Mobile language selector container must provide the opaque light surface.');
  assert.equal(mobileSurfaces.languageText, 'rgb(43, 34, 23)', 'Mobile language selector text must use graphite in light mode.');
  assert.equal(mobileSurfaces.languagePickerVisible, true, 'Mobile language selector must remain a visible native control.');
  await mobile.screenshot({ path: 'test-results/nabex-workspace-mobile-light-390.png' });
  await mobile.reload({ waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'light', { timeout: 10000 });
  await mobileThemeToggle.click();
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await mobile.close();

  // Standalone pages must reuse the same saved theme preference as the main NABEX app.
  const standaloneContext = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
    storageState: await page.context().storageState()
  });
  const standalone = await standaloneContext.newPage();
  await standalone.goto(new URL('tariffs.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark' || document.documentElement.dataset.theme === 'light');
  assert.equal(await standalone.locator('html').getAttribute('data-theme'), 'light', 'Tariffs page must read the shared theme preference.');
  const tariffsToggle = standalone.locator('[data-theme-toggle]');
  await tariffsToggle.waitFor({ state: 'visible' });
  await tariffsToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await tariffsToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const tariffsLight = await standalone.evaluate(() => ({
    bodyBackground: getComputedStyle(document.body).backgroundImage,
    cardBackground: getComputedStyle(document.querySelector('.card')).backgroundImage,
    cardText: getComputedStyle(document.querySelector('.eyebrow')).color,
    toggleVisible: !!document.querySelector('[data-theme-toggle]')
  }));
  assert.match(tariffsLight.bodyBackground, /252, 250, 246/, 'Tariffs page background must switch to the warm light palette.');
  assert.match(tariffsLight.cardBackground, /255, 254, 250/, 'Tariff cards must switch to light surfaces.');
  assert.equal(tariffsLight.cardText, 'rgb(43, 34, 23)', 'Tariff card headings must use graphite text.');
  assert.equal(tariffsLight.toggleVisible, true);
  await standalone.screenshot({ path: 'test-results/nabex-tariffs-light-1440.png' });

  await standalone.goto(new URL('privacy.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const privacyLight = await standalone.evaluate(() => ({
    cardBackground: getComputedStyle(document.querySelector('.legal-card')).backgroundImage,
    heading: getComputedStyle(document.querySelector('.legal-card h1')).color,
    paragraph: getComputedStyle(document.querySelector('.legal-card section p')).color
  }));
  assert.match(privacyLight.cardBackground, /255, 254, 250/, 'Privacy document must use the shared light surface.');
  assert.equal(privacyLight.heading, 'rgb(43, 34, 23)');
  assert.equal(privacyLight.paragraph, 'rgb(81, 67, 50)');
  await standalone.screenshot({ path: 'test-results/nabex-privacy-light-1440.png' });

  await standalone.locator('[data-theme-toggle]').click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await standalone.goto(new URL('terms.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await standalone.locator('html').getAttribute('data-theme'), 'dark', 'Terms page must reuse the dark preference selected on the previous page.');
  await standalone.locator('[data-theme-toggle]').click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const termsLight = await standalone.evaluate(() => ({
    cardBackground: getComputedStyle(document.querySelector('.legal-card')).backgroundImage,
    heading: getComputedStyle(document.querySelector('.legal-card h1')).color
  }));
  assert.match(termsLight.cardBackground, /255, 254, 250/);
  assert.equal(termsLight.heading, 'rgb(43, 34, 23)');
  await standalone.screenshot({ path: 'test-results/nabex-terms-light-1440.png' });

  // Mobile layouts on the separate pages must retain the shared toggle and avoid horizontal overflow.
  await standalone.setViewportSize({ width: 390, height: 844 });
  await standalone.goto(new URL('tariffs.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const mobileTariffs = await standalone.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
    toggleVisible: !!document.querySelector('[data-theme-toggle]') && getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none',
    cardWidth: document.querySelector('.card')?.getBoundingClientRect().width || 0
  }));
  assert.equal(mobileTariffs.overflow, false, 'Tariffs page must not overflow horizontally on mobile.');
  assert.equal(mobileTariffs.toggleVisible, true, 'Tariffs theme control must remain visible on mobile.');
  assert.ok(mobileTariffs.cardWidth <= 390, 'Tariff cards must fit the mobile viewport.');
  await standalone.screenshot({ path: 'test-results/nabex-tariffs-mobile-light-390.png' });

  await standalone.goto(new URL('privacy.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const mobilePrivacy = await standalone.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
    toggleVisible: !!document.querySelector('[data-theme-toggle]') && getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none',
    cardWidth: document.querySelector('.legal-card')?.getBoundingClientRect().width || 0
  }));
  assert.equal(mobilePrivacy.overflow, false, 'Privacy page must not overflow horizontally on mobile.');
  assert.equal(mobilePrivacy.toggleVisible, true, 'Privacy theme control must remain visible on mobile.');
  assert.ok(mobilePrivacy.cardWidth <= 390, 'Privacy document card must fit the mobile viewport.');
  await standalone.screenshot({ path: 'test-results/nabex-privacy-mobile-light-390.png' });

  await standalone.goto(new URL('terms.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const mobileTerms = await standalone.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
    toggleVisible: !!document.querySelector('[data-theme-toggle]') && getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none',
    cardWidth: document.querySelector('.legal-card')?.getBoundingClientRect().width || 0
  }));
  assert.equal(mobileTerms.overflow, false, 'Terms page must not overflow horizontally on mobile.');
  assert.equal(mobileTerms.toggleVisible, true, 'Terms theme control must remain visible on mobile.');
  assert.ok(mobileTerms.cardWidth <= 390, 'Terms document card must fit the mobile viewport.');
  await standalone.screenshot({ path: 'test-results/nabex-terms-mobile-light-390.png' });
  // Kling 4.0 and Video Editor v2 are separate applications but share the same saved NABEX theme.
  const klingCss = await readFile(new URL('../web_workspace_frontend/kling4/style.css', import.meta.url), 'utf8');
  const editorCss = await readFile(new URL('../web_workspace_frontend/video_editor_v2/styles.css', import.meta.url), 'utf8');
  const sharedThemeScript = await readFile(new URL('../web_workspace_frontend/theme-preferences.js', import.meta.url), 'utf8');
  await standalone.setViewportSize({ width: 1440, height: 1000 });

  await standalone.route('**/api/kling4/ui/style.css*', route => route.fulfill({ status: 200, contentType: 'text/css', body: klingCss }));
  await standalone.route('**/api/kling4/ui/app.js*', route => route.fulfill({ status: 200, contentType: 'application/javascript', body: 'window.__kling4PreviewStub = true;' }));
  await standalone.route('**/api/kling4/ui/theme-preferences.js*', route => route.fulfill({ status: 200, contentType: 'application/javascript', body: sharedThemeScript }));
  await standalone.goto(new URL('kling4/index.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const klingToggle = standalone.locator('[data-theme-toggle]');
  await klingToggle.waitFor({ state: 'visible' });
  const klingLight = await standalone.evaluate(() => ({
    text: getComputedStyle(document.documentElement).getPropertyValue('--text').trim(),
    background: getComputedStyle(document.body).backgroundImage,
    card: getComputedStyle(document.querySelector('.card')).backgroundImage,
    field: getComputedStyle(document.querySelector('#prompt')).backgroundColor,
    toggle: getComputedStyle(document.querySelector('[data-theme-toggle]')).display
  }));
  assert.equal(klingLight.text, '#2b2217', 'Kling 4.0 must use the shared NABEX graphite text in light mode.');
  assert.match(klingLight.background, /239, 152, 39/, 'Kling 4.0 must use the shared warm light canvas.');
  assert.match(klingLight.card, /255, 255, 255/, 'Kling 4.0 parameter cards must use light surfaces.');
  assert.equal(klingLight.field, 'rgb(255, 254, 250)', 'Kling 4.0 form fields must remain readable in light mode.');
  assert.notEqual(klingLight.toggle, 'none');
  await standalone.screenshot({ path: 'test-results/nabex-kling4-light-1440.png', fullPage: true });
  await klingToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await standalone.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark', 'Kling 4.0 must persist the shared dark preference.');
  await klingToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');

  await standalone.setViewportSize({ width: 390, height: 844 });
  const mobileKling = await standalone.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
    toggleVisible: !!document.querySelector('[data-theme-toggle]') && getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none',
    cardWidth: document.querySelector('.card')?.getBoundingClientRect().width || 0
  }));
  assert.equal(mobileKling.overflow, false, 'Kling 4.0 must not overflow horizontally on mobile.');
  assert.equal(mobileKling.toggleVisible, true, 'Kling 4.0 theme control must remain visible on mobile.');
  assert.ok(mobileKling.cardWidth <= 390, 'Kling 4.0 cards must fit the mobile viewport.');
  await standalone.screenshot({ path: 'test-results/nabex-kling4-mobile-light-390.png', fullPage: true });

  await standalone.route('**/workspace/video-editor-v2/styles.css*', route => route.fulfill({ status: 200, contentType: 'text/css', body: editorCss }));
  await standalone.route('**/workspace/video-editor-v2/app.js*', route => route.fulfill({ status: 200, contentType: 'application/javascript', body: 'window.__videoEditorPreviewStub = true;' }));
  await standalone.route('**/workspace/video-editor-v2/theme-preferences.js*', route => route.fulfill({ status: 200, contentType: 'application/javascript', body: sharedThemeScript }));
  await standalone.setViewportSize({ width: 1440, height: 1000 });
  await standalone.goto(new URL('video_editor_v2/index.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const editorToggle = standalone.locator('[data-theme-toggle]');
  await editorToggle.waitFor({ state: 'visible' });
  const editorLight = await standalone.evaluate(() => ({
    text: getComputedStyle(document.documentElement).getPropertyValue('--text').trim(),
    panel: getComputedStyle(document.querySelector('.panel')).backgroundColor,
    timeline: getComputedStyle(document.querySelector('.timeline-stage-wrap')).backgroundImage,
    previewEmpty: getComputedStyle(document.querySelector('.preview-empty')).color,
    trackTitle: getComputedStyle(document.querySelector('.track-title')).color,
    toggle: getComputedStyle(document.querySelector('[data-theme-toggle]')).display
  }));
  assert.equal(editorLight.text, '#2b2217', 'Video Editor v2 must use the shared NABEX graphite text in light mode.');
  assert.match(editorLight.panel, /255, 253, 249/, 'Video Editor v2 panels must use the shared light surface.');
  assert.match(editorLight.timeline, /255, 254, 250/, 'Video Editor v2 timeline must use a light editing surface.');
  assert.equal(editorLight.previewEmpty, 'rgb(43, 34, 23)', 'The empty preview placeholder must remain readable on its light canvas.');
  assert.equal(editorLight.trackTitle, 'rgb(81, 67, 50)', 'Video Editor v2 track labels must remain readable in light mode.');
  assert.notEqual(editorLight.toggle, 'none');
  await standalone.screenshot({ path: 'test-results/nabex-video-editor-v2-light-1440.png', fullPage: true });
  await editorToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await standalone.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark', 'Video Editor v2 must persist the shared dark preference.');
  await editorToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');

  await standalone.setViewportSize({ width: 390, height: 844 });
  const mobileEditor = await standalone.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
    toggleVisible: !!document.querySelector('[data-theme-toggle]') && getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none',
    panelWidth: document.querySelector('.panel')?.getBoundingClientRect().width || 0
  }));
  assert.equal(mobileEditor.overflow, false, 'Video Editor v2 must not overflow horizontally on mobile.');
  assert.equal(mobileEditor.toggleVisible, true, 'Video Editor v2 theme control must remain visible on mobile.');
  assert.ok(mobileEditor.panelWidth <= 390, 'Video Editor v2 panels must fit the mobile viewport.');
  await standalone.screenshot({ path: 'test-results/nabex-video-editor-v2-mobile-light-390.png', fullPage: true });

  // A preference changed in one standalone app is read by the other on its next visit.
  await editorToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await standalone.goto(new URL('kling4/index.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await standalone.locator('html').getAttribute('data-theme'), 'dark', 'Kling 4.0 must reuse a theme selected in Video Editor v2.');

  // The ambassadors page must share NABEX theme/language preferences and link directly to the partner studio.
  await standalone.setViewportSize({ width: 1440, height: 1000 });
  await standalone.goto(new URL('ambassadors.html', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'dark' || document.documentElement.dataset.theme === 'light');
  assert.equal(await standalone.locator('html').getAttribute('data-theme'), 'dark', 'Ambassadors page must reuse the shared dark preference.');
  assert.equal(await standalone.locator('.ambassadors-hero h1').isVisible(), true);
  assert.equal(await standalone.locator('.ambassadors-reward-card').isVisible(), true);
  assert.match(await standalone.locator('.ambassadors-facts').innerText(), /In dashboard|В кабинете/);
  assert.match(await standalone.locator('.ambassadors-facts').innerText(), /1 000/);
  assert.match(await standalone.locator('.ambassadors-facts').innerText(), /3/);
  const partnerCta = standalone.locator('.ambassadors-hero-actions .ambassadors-primary');
  assert.equal(await partnerCta.getAttribute('href'), './index.html?studio=partner#workspace', 'Ambassadors CTA must deep-link to the partner workspace.');
  const languageToggle = standalone.locator('[data-language-toggle]');
  await languageToggle.waitFor({ state: 'visible' });
  assert.equal(await standalone.locator('html').getAttribute('data-language'), 'en', 'Ambassadors page must initially reuse the saved English preference.');
  await languageToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.language === 'ru');
  assert.match(await standalone.locator('.ambassadors-hero h1').innerText(), /Делитесь/);
  await languageToggle.click();
  await standalone.waitForFunction(() => document.documentElement.dataset.language === 'en');
  assert.match(await standalone.locator('.ambassadors-hero h1').innerText(), /Share what/);
  assert.match(await standalone.locator('.ambassadors-facts').innerText(), /Minimum payout amount/);
  assert.equal(await standalone.evaluate(() => localStorage.getItem('nabex:interfaceLanguage')), 'en');
  await standalone.locator('[data-theme-toggle]').click();
  await standalone.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  const ambassadorsLight = await standalone.evaluate(() => ({
    background: getComputedStyle(document.body).backgroundImage,
    heading: getComputedStyle(document.querySelector('.ambassadors-hero h1')).color,
    card: getComputedStyle(document.querySelector('.ambassadors-reward-card')).backgroundImage,
    toggleVisible: getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none'
  }));
  assert.match(ambassadorsLight.background, /252, 250, 246/, 'Ambassadors page must use the shared warm light background.');
  assert.equal(ambassadorsLight.heading, 'rgb(43, 34, 23)', 'Ambassadors hero heading must remain readable in light mode.');
  assert.match(ambassadorsLight.card, /255, 254, 250/, 'Ambassadors reward card must use a light surface.');
  assert.equal(ambassadorsLight.toggleVisible, true);
  await standalone.screenshot({ path: 'test-results/nabex-ambassadors-light-1440.png', fullPage: true });

  await standalone.setViewportSize({ width: 390, height: 844 });
  const mobileAmbassadors = await standalone.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
    toggleVisible: !!document.querySelector('[data-theme-toggle]') && getComputedStyle(document.querySelector('[data-theme-toggle]')).display !== 'none',
    heroWidth: document.querySelector('.ambassadors-hero')?.getBoundingClientRect().width || 0,
    ctaWidth: document.querySelector('.ambassadors-hero-actions .ambassadors-primary')?.getBoundingClientRect().width || 0
  }));
  assert.equal(mobileAmbassadors.overflow, false, 'Ambassadors page must not overflow horizontally on mobile.');
  assert.equal(mobileAmbassadors.toggleVisible, true, 'Ambassadors page theme control must remain visible on mobile.');
  assert.ok(mobileAmbassadors.heroWidth <= 390, 'Ambassadors hero must fit the mobile viewport.');
  assert.ok(mobileAmbassadors.ctaWidth <= 390, 'Ambassadors CTA must fit the mobile viewport.');
  const rewardLabel = standalone.locator('.reward-value-terms');
  const rewardLabelMetrics = await rewardLabel.evaluate(node => ({
    clientWidth: node.clientWidth,
    scrollWidth: node.scrollWidth,
    text: node.innerText
  }));
  assert.ok(rewardLabelMetrics.scrollWidth <= rewardLabelMetrics.clientWidth + 1, 'The partner reward label must fit on mobile.');
  const stepCards = standalone.locator('.step-card');
  assert.equal(await stepCards.count(), 3, 'All three partner onboarding steps must be present.');
  assert.deepEqual(
    (await stepCards.locator('h3').allInnerTexts()).map(value => value.trim()),
    ['Sign in to NABEX', 'Share your link', 'Track your results'],
    'All onboarding step headings must remain visible in English.'
  );
  for (let index = 0; index < 3; index += 1) {
    assert.equal(await stepCards.nth(index).isVisible(), true, 'Every onboarding card must remain visible on mobile.');
  }
  await standalone.screenshot({ path: 'test-results/nabex-ambassadors-mobile-light-390.png', fullPage: true });

  await standalone.setViewportSize({ width: 1440, height: 1000 });
  await standalone.route('https://nabex.ru/api/**', route => route.fulfill({ status: 401, contentType: 'application/json', body: '{"detail":"Not authenticated"}' }));
  await standalone.goto(new URL('index.html?studio=partner#workspace', baseUrl).toString(), { waitUntil: 'domcontentloaded', timeout: 15000 });
  await standalone.waitForFunction(() => document.body.classList.contains('workspace-view'));
  const partnerNavItem = standalone.locator('.studio-nav [data-action="switch-studio"][data-studio="partner"]');
  await partnerNavItem.waitFor({ state: 'visible' });
  assert.equal(await partnerNavItem.getAttribute('aria-current'), 'page', 'Partner deep link must select the Partners workspace section.');
  assert.match(await standalone.locator('.workspace-main').innerText(), /Партнёрская программа|Partner program/, 'Partner deep link must open the partner workspace, not a generic studio.');
  await standaloneContext.close();

  // Restore the Russian preference after the standalone-page coverage.
  try { await page.evaluate(() => localStorage.setItem('nabex:interfaceLanguage', 'ru')); } catch {}

  console.log('NABEX global premium theme checks passed.');
} finally {
  await browser.close();
}
