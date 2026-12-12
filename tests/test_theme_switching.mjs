import { chromium } from 'playwright';
import assert from 'node:assert/strict';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
function relativeLuminance(color) {
  const channels = color.match(/[\d.]+/g)?.slice(0, 3).map(Number);
  assert.ok(channels?.length === 3, `Unable to parse RGB color: ${color}`);
  const linear = channels.map((value) => {
    const channel = value / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
}

function contrastRatio(foreground, background) {
  const values = [relativeLuminance(foreground), relativeLuminance(background)].sort((a, b) => b - a);
  return (values[0] + 0.05) / (values[1] + 0.05);
}

const browser = await chromium.launch({ headless: true });

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
    return route.abort();
  });

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  const toggle = page.locator('.site-topbar .theme-toggle').first();
  await toggle.waitFor({ state: 'visible' });

  const initialTheme = await page.locator('html').getAttribute('data-theme');
  assert.equal(initialTheme, 'dark', 'Dark theme must remain the default without a saved choice.');

  const initialThemeSurface = await page.locator('html').evaluate((element) => getComputedStyle(element).getPropertyValue('--bg').trim());
  await toggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light');
  assert.match(await toggle.getAttribute('aria-label'), /dark|тёмн/i);
  assert.match(await toggle.getAttribute('title'), /dark|тёмн/i);
  const lightThemeSurface = await page.locator('html').evaluate((element) => getComputedStyle(element).getPropertyValue('--bg').trim());
  assert.notEqual(lightThemeSurface, initialThemeSurface, 'Light theme must apply its own design token surface color.');
  const placeholderDiagnostics = await page.locator('input, textarea').evaluateAll((elements) => elements.slice(0, 10).map((element) => {
    const rect = element.getBoundingClientRect();
    return {
      tag: element.tagName,
      type: element.getAttribute('type'),
      id: element.id,
      className: element.className,
      placeholder: element.getAttribute('placeholder'),
      foreground: getComputedStyle(element, '::placeholder').color,
      opacity: getComputedStyle(element, '::placeholder').opacity,
      background: getComputedStyle(element).backgroundColor,
      visible: rect.width > 0 && rect.height > 0,
      parent: element.parentElement?.className || element.parentElement?.id || '',
    };
  }));
  console.log('Placeholder contrast diagnostics:', JSON.stringify(placeholderDiagnostics));
  const placeholderColors = await page.locator('input, textarea').first().evaluate((element) => ({
    foreground: getComputedStyle(element, '::placeholder').color,
    background: getComputedStyle(element).backgroundColor,
  }));
  assert.ok(contrastRatio(placeholderColors.foreground, placeholderColors.background) >= 4.5,
    'Light-theme input placeholder text must meet 4.5:1 contrast.');
  // The premium header animates foreground and surface colors for 180 ms.
  // Wait for that transition to settle before measuring the final contrast.
  await page.waitForTimeout(250);
  const toggleColors = await toggle.evaluate((element) => ({
    foreground: getComputedStyle(element).color,
    background: getComputedStyle(element).backgroundColor,
    theme: document.documentElement.dataset.theme,
    bodyClass: document.body.className,
  }));
  assert.ok(contrastRatio(toggleColors.foreground, toggleColors.background) >= 4.5,
    `Light-theme header toggle label must meet 4.5:1 contrast (theme: ${toggleColors.theme}; body: ${toggleColors.bodyClass}; foreground: ${toggleColors.foreground}; background: ${toggleColors.background}).`);

  const workspaceSurfaceStyles = await page.evaluate(() => {
    const classes = ['voice-result-card', 'video-editor-subcard', 'history-library-panel', 'chat-file-card', 'toggle-panel'];
    return classes.map((className) => {
      const element = document.createElement('div');
      element.className = className;
      document.body.appendChild(element);
      const style = getComputedStyle(element);
      const result = { className, background: style.backgroundColor, image: style.backgroundImage, border: style.borderTopColor };
      element.remove();
      return result;
    });
  });
  for (const surface of workspaceSurfaceStyles) {
    assert.ok(surface.background !== 'rgba(0, 0, 0, 0)' || surface.image !== 'none',
      `Light-theme workspace surface ${surface.className} must have a visible background or gradient.`);
    assert.notEqual(surface.border, 'rgba(0, 0, 0, 0)',
      `Light-theme workspace surface ${surface.className} must have a visible border.`);
  }

  const editorSurfaceStyles = await page.evaluate(() => {
    const classes = ['workspace-prompt-card', 'video-stage-clean', 'workspace-prompt-textarea'];
    return classes.map((className) => {
      const element = document.createElement(className === 'workspace-prompt-textarea' ? 'textarea' : 'div');
      element.className = className;
      document.body.appendChild(element);
      const style = getComputedStyle(element);
      const result = { className, background: style.backgroundColor, image: style.backgroundImage };
      element.remove();
      return result;
    });
  });
  const promptSurface = editorSurfaceStyles.find((surface) => surface.className === 'workspace-prompt-card');
  assert.ok(relativeLuminance(promptSurface.background) >= 0.85,
    'Light-theme prompt card must use a bright surface.');
  const videoSurface = editorSurfaceStyles.find((surface) => surface.className === 'video-stage-clean');
  assert.match(videoSurface.image, /255, 255, 255/,
    'Light-theme video stage must use a light gradient.');
  const promptInput = editorSurfaceStyles.find((surface) => surface.className === 'workspace-prompt-textarea');
  assert.ok(relativeLuminance(promptInput.background) >= 0.85,
    'Light-theme prompt input must use a bright surface.');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light',
    'Selected light theme must survive reload.');

  await page.locator('.site-topbar .theme-toggle').first().click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');

  await page.setViewportSize({ width: 390, height: 844 });
  const mobileToggle = page.locator('.site-topbar .theme-toggle').first();
  await mobileToggle.waitFor({ state: 'visible' });
  await mobileToggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'light');
  await mobileToggle.click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.equal(await page.evaluate(() => localStorage.getItem('nabex:interfaceTheme')), 'dark');

  console.log('Theme switching passed: desktop and mobile toggles, visible surface update, and local persistence.');
  await context.close();
} finally {
  await browser.close();
}
