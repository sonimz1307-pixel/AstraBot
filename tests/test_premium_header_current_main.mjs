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
  for (const selector of [
    '.site-primary-nav a[href="#showcaseStudios"]',
    '.site-primary-nav a[href="/ai-video-generator/"]',
    '.site-primary-nav a[href="/blog/"]',
    '.site-primary-nav a[href="./tariffs.html"]',
    '[data-header-action="toggle-theme"]',
    '[data-header-action="set-language"][data-language="ru"]',
    '[data-header-action="set-language"][data-language="en"]',
    '.site-profile-button[data-action="open-workspace"][data-studio="profile"]',
    '.site-workspace-button[data-action="open-workspace"]'
  ]) {
    assert.equal(await header.locator(selector).count(), 1, `Missing header control: ${selector}`);
  }

  await page.screenshot({ path: 'test-results/premium-header-dark-1440.png' });

  await header.locator('[data-header-action="toggle-theme"]').click();
  // Let the header's 180 ms color transition finish before checking contrast or capturing.
  await page.waitForTimeout(250);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light');
  const lightTitleColor = await header.locator('.site-title').evaluate((node) => getComputedStyle(node).color);
  const lightNavContrast = await header.locator('.site-primary-nav a').first().evaluate((node) => {
    const channels = getComputedStyle(node).color.match(/[0-9.]+/g).slice(0, 3).map(Number);
    const background = [249, 242, 231]; // darkest cream stop in the premium header gradient
    const luminance = (rgb) => rgb.map((channel) => {
      const value = channel / 255;
      return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
    }).reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
    return (luminance(background) + 0.05) / (luminance(channels) + 0.05);
  });
  assert.equal(lightTitleColor, 'rgb(33, 24, 14)', 'Light theme must use dark, readable brand text.');
  assert.ok(lightNavContrast >= 7, `Light theme navigation contrast must be at least 7:1; got ${lightNavContrast.toFixed(2)}:1.`);
  const lightPageTokens = await page.evaluate(() => ({
    text: getComputedStyle(document.documentElement).getPropertyValue('--text').trim(),
    ink: getComputedStyle(document.documentElement).getPropertyValue('--theme-ink-rgb').trim(),
    bodyBackground: getComputedStyle(document.body).backgroundImage,
    heroBackground: getComputedStyle(document.querySelector('.showcase-hero')).backgroundImage
  }));
  assert.equal(lightPageTokens.text, '#2b2217', 'Global text token must switch to the light palette.');
  assert.equal(lightPageTokens.ink, '43, 34, 23', 'Dynamic neutral surfaces must use the light ink token.');
  assert.match(lightPageTokens.bodyBackground, /252, 250, 246/, 'The page background must switch, not just the header.');
  assert.match(lightPageTokens.heroBackground, /255, 254, 250/, 'The main landing hero must use the light surface.');

  const showcaseCardColors = await page.evaluate(() => {
    const title = document.querySelector('.showcase-card--history strong');
    const card = document.querySelector('.showcase-card--history');
    const trust = document.querySelector('.trust-strip span');
    const footerLink = document.querySelector('.site-footer-panel .site-footer-link');
    const footerHeading = document.querySelector('.site-footer-panel__group h3');
    return {
      cardText: getComputedStyle(card).color,
      cardTitle: getComputedStyle(title).color,
      trustText: getComputedStyle(trust).color,
      footerLinkText: getComputedStyle(footerLink).color,
      footerLinkBackground: getComputedStyle(footerLink).backgroundImage,
      footerHeading: getComputedStyle(footerHeading).color
    };
  });
  assert.equal(showcaseCardColors.cardText, 'rgb(247, 244, 239)', 'Dark showcase media cards must keep a light foreground in light theme.');
  assert.equal(showcaseCardColors.cardTitle, 'rgb(247, 244, 239)', 'Showcase card titles must remain readable over dark media surfaces.');
  assert.equal(showcaseCardColors.trustText, 'rgb(89, 75, 59)', 'Trust-strip labels must use a readable warm dark foreground.');
  assert.equal(showcaseCardColors.footerLinkText, 'rgb(43, 34, 23)', 'Footer link text must be dark on the light footer surface.');
  assert.match(showcaseCardColors.footerLinkBackground, /255, 254, 250/, 'Footer links must use the warm light surface, not legacy dark gradients.');
  assert.equal(showcaseCardColors.footerHeading, 'rgb(43, 34, 23)', 'Footer group headings must use the light-theme foreground.');

  await page.screenshot({ path: 'test-results/premium-header-light-1440.png' });

  await header.locator('[data-header-action="set-language"][data-language="en"]').click();
  const navLabels = await header.locator('.site-primary-nav a span[data-label-en]').allInnerTexts();
  assert.deepEqual(navLabels, ['Studios', 'AI Video', 'Blog', 'Pricing']);
  assert.equal(await header.locator('.workspace-button-label').innerText(), 'Open Workspace');
  assert.equal(await header.locator('[data-language="en"]').getAttribute('aria-pressed'), 'true');
  // Exercise the real V3 selector retained in the premium header, not a test double.
  assert.equal(await page.locator('select[data-nabex-language]').count(), 2, 'The hidden header compatibility selector and existing mobile-drawer selector must both remain.');
  assert.equal(await page.locator('header.site-topbar--premium select[data-nabex-language]').count(), 0, 'The premium header must not contain a duplicate language selector.');
  assert.equal(await page.locator('#mobileNavDrawer select[data-nabex-language]').count(), 1, 'The existing mobile-drawer language selector must remain.');
  assert.equal(await page.locator('#nabexLanguageCompat select[data-nabex-language]').count(), 1, 'A hidden V3 compatibility selector must remain outside the header.');
  assert.equal(await page.evaluate(() => typeof window.NabexLanguage), 'object', 'The current V3 language module must be loaded.');
  await header.locator('[data-language="ru"]').click();
  assert.equal(await page.locator('#nabexLanguageCompat select[data-nabex-language]').inputValue(), 'ru');
  assert.equal(await page.locator('html').getAttribute('lang'), 'ru');
  await page.locator('#nabexLanguageCompat select[data-nabex-language]').evaluate((select) => { select.value = 'en'; select.dispatchEvent(new Event('change', { bubbles: true })); });
  assert.equal(await page.locator('html').getAttribute('lang'), 'en', 'The real V3 selector must update the document language.');
  assert.equal(await header.locator('[data-language="en"]').getAttribute('aria-pressed'), 'true');
  await header.locator('[data-language="ru"]').click();
  await header.locator('[data-language="en"]').click();
  assert.equal(await page.locator('html').getAttribute('lang'), 'en');
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 15000 });
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light', 'Theme preference must persist after reload.');
  const persistedNavLabels = await page.locator('.site-primary-nav a span[data-label-en]').allInnerTexts();
  assert.deepEqual(persistedNavLabels, ['Studios', 'AI Video', 'Blog', 'Pricing'], 'Header language must persist after reload.');

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 1 });
  await mobile.addInitScript(() => sessionStorage.setItem('nabex:mobileSplashSeen', '1'));
  await mobile.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 15000 });
  const mobileHeader = mobile.locator('.site-topbar--premium');
  await mobileHeader.waitFor({ state: 'attached' });
  await mobile.waitForFunction(() => document.body.classList.contains('workspace-view') || document.body.classList.contains('showcase-view'));
  // Mobile NABEX intentionally opens the workspace by default. Switch to the
  // public showcase state to exercise the responsive header layout itself.
  await mobile.evaluate(() => {
    document.body.classList.remove('workspace-view');
    document.body.classList.add('showcase-view');
  });
  await mobileHeader.waitFor({ state: 'visible' });
  assert.equal(await mobileHeader.locator('.site-workspace-button').isVisible(), true);
  assert.equal(await mobileHeader.locator('.language-switcher--segmented').isVisible(), true);
  assert.equal(await mobileHeader.locator('.site-primary-nav').isVisible(), true);
  const mobileOverflow = await mobileHeader.evaluate((node) => node.scrollWidth > node.clientWidth + 2);
  assert.equal(mobileOverflow, false, 'Mobile premium header must not overflow horizontally.');
  await mobile.screenshot({ path: 'test-results/premium-header-mobile-390.png' });

  // The profile control lives in the public header. It must enter the
  // workspace as well as select the profile studio; switch-studio alone
  // changes the hidden workspace content while leaving the showcase visible.
  const profileButton = page.locator('.site-profile-button');
  assert.equal(await profileButton.getAttribute('data-action'), 'open-workspace');
  assert.equal(await profileButton.getAttribute('data-studio'), 'profile');
  await profileButton.click();
  await page.waitForFunction(() => document.body.classList.contains('workspace-view'));
  await page.waitForFunction(() => {
    const heading = document.querySelector('#workspaceBody .profile-card h4');
    return ['Вход и регистрация', 'Профиль', 'Sign in and registration', 'Profile'].includes((heading?.textContent || '').trim());
  }, { timeout: 15000 });
  const profileHeading = (await page.locator('#workspaceBody .profile-card h4').first().textContent()).trim();
  assert.ok(['Вход и регистрация', 'Профиль', 'Sign in and registration', 'Profile'].includes(profileHeading), `Unexpected profile screen: ${profileHeading}`);


  // Profile navigation above has already entered the workspace; continue
  // with the workspace theme controls without clicking the now-hidden public CTA.
  const workspaceThemeToggle = page.locator('.workspace-theme-toggle');
  assert.equal(await workspaceThemeToggle.isVisible(), true, 'Desktop workspace must keep a global theme control.');
  await workspaceThemeToggle.click();
  await page.waitForTimeout(220);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark', 'Workspace theme control must switch the entire app to dark.');
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--text').trim()), '#f5f0e8');
  await workspaceThemeToggle.click();
  await page.waitForTimeout(220);
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'light', 'Workspace theme control must switch the entire app to light.');
  const workspaceLight = await page.evaluate(() => ({
    bodyBackground: getComputedStyle(document.body).backgroundImage,
    shellBackground: getComputedStyle(document.querySelector('.workspace-shell')).backgroundImage,
    inputBackground: getComputedStyle(document.querySelector('.workspace-shell input, .workspace-shell textarea') || document.body).backgroundColor
  }));
  assert.match(workspaceLight.bodyBackground, /252, 250, 246/, 'Workspace background must follow the global light theme.');
  await page.screenshot({ path: 'test-results/premium-workspace-light-1440.png' });

  await mobile.locator('.site-workspace-button').click();
  await mobile.waitForFunction(() => document.body.classList.contains('workspace-view'));
  const mobileThemeToggle = mobile.locator('.mobile-theme-toggle');
  assert.equal(await mobileThemeToggle.isVisible(), true, 'Mobile workspace must keep a global theme control.');
  await mobileThemeToggle.click();
  await mobile.waitForTimeout(220);
  assert.equal(await mobile.locator('html').getAttribute('data-theme'), 'light', 'Mobile workspace control must switch the whole app to light.');
  const mobileTextToken = await mobile.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--text').trim());
  assert.equal(mobileTextToken, '#2b2217');
  await mobile.screenshot({ path: 'test-results/premium-workspace-mobile-light-390.png' });


  // Exercise the new dark modal, form, dropdown and mobile inspector surfaces.
  await page.evaluate(() => {
    document.documentElement.dataset.theme = 'dark';
    document.body.classList.add('workspace-view', 'mobile-sheet-open');
    const fixture = document.createElement('section');
    fixture.id = 'dark-theme-regression-fixture';
    fixture.innerHTML = `
      <div class="auth-modal-card">
        <h2 class="auth-modal-title">Sign in</h2>
        <p class="auth-modal-subtitle">Account access</p>
        <input aria-label="Email" placeholder="Email" />
      </div>
      <div class="modal-card"><h3>Settings</h3><p>Preferences</p><textarea placeholder="Prompt"></textarea></div>
      <div class="prompt-library-modal-card"><h3>Prompt library</h3></div>
      <div class="inspector">
        <div class="inspector-head"><h2>Settings</h2></div>
        <div class="ab-select__menu"><div role="option" aria-selected="true">Selected option</div></div>
        <select><option>Model</option></select>
      </div>
    `;
    document.body.appendChild(fixture);
  });
  const darkFixture = page.locator('#dark-theme-regression-fixture');
  const darkModal = darkFixture.locator('.auth-modal-card');
  const darkModalStyle = await darkModal.evaluate((node) => ({
    color: getComputedStyle(node).color,
    backgroundImage: getComputedStyle(node).backgroundImage,
    borderColor: getComputedStyle(node).borderTopColor
  }));
  assert.equal(darkModalStyle.color, 'rgb(245, 240, 232)', 'Dark dialog foreground must be warm white.');
  assert.match(darkModalStyle.backgroundImage, /29, 29, 32/, 'Dark dialog must use the graphite gradient surface.');
  assert.notEqual(darkModalStyle.borderColor, 'rgba(0, 0, 0, 0)', 'Dark dialog must have a visible border.');
  const darkInputStyle = await darkFixture.locator('.auth-modal-card input').evaluate((node) => ({
    color: getComputedStyle(node).color,
    background: getComputedStyle(node).backgroundColor
  }));
  assert.equal(darkInputStyle.color, 'rgb(245, 240, 232)');
  assert.equal(darkInputStyle.background, 'rgb(16, 16, 18)', 'Dark dialog fields must use the deep graphite surface.');
  const darkMenuStyle = await darkFixture.locator('.inspector .ab-select__menu').evaluate((node) => ({
    color: getComputedStyle(node).color,
    background: getComputedStyle(node).backgroundColor
  }));
  assert.equal(darkMenuStyle.color, 'rgb(245, 240, 232)');
  assert.equal(darkMenuStyle.background, 'rgb(25, 25, 28)', 'Dark dropdown must use the unified graphite surface.');
  const darkOptionStyle = await darkFixture.locator('.inspector [role="option"]').evaluate((node) => ({
    color: getComputedStyle(node).color,
    background: getComputedStyle(node).backgroundColor
  }));
  assert.equal(darkOptionStyle.color, 'rgb(255, 208, 138)', 'Selected dropdown option must use the NABEX amber text accent.');
  assert.equal(darkOptionStyle.background, 'rgba(255, 170, 43, 0.12)', 'Selected dropdown option must use a subtle amber surface.');
  await mobileThemeToggle.click();
  await mobile.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await mobile.locator('[data-action="mobile-open-settings"]').click();
  await mobile.waitForFunction(() => document.body.classList.contains('mobile-sheet-open'));
  const mobileInspectorStyle = await mobile.locator('.inspector').evaluate((node) => ({
    color: getComputedStyle(node).color,
    backgroundImage: getComputedStyle(node).backgroundImage
  }));
  assert.equal(mobileInspectorStyle.color, 'rgb(245, 240, 232)');
  assert.match(mobileInspectorStyle.backgroundImage, /27, 27, 30/, 'Mobile inspector sheet must use the dark graphite gradient.');
  await page.screenshot({ path: 'test-results/premium-dark-dialogs-1440.png' });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: 'test-results/premium-dark-dialogs-mobile-390.png' });
  await page.evaluate(() => document.getElementById('dark-theme-regression-fixture')?.remove());
  await page.evaluate(() => document.body.classList.remove('mobile-sheet-open'));
  await page.reload({ waitUntil: 'domcontentloaded', timeout: 15000 });

  console.log('Global premium theme browser checks passed.');
  await mobile.close();
} finally {
  await browser.close();
}
