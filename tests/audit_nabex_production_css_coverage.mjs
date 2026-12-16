import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { chromium } from 'playwright';
import postcss from 'postcss';
import { gzipSync } from 'node:zlib';

const baseUrl = process.env.NABEX_CSS_AUDIT_URL || 'https://nabex.ru';
const origin = new URL(baseUrl).origin;
const scenarios = [
  { name: 'desktop-showcase', path: '/', viewport: { width: 1440, height: 900 }, isMobile: false },
  { name: 'desktop-workspace', path: '/', viewport: { width: 1440, height: 900 }, isMobile: false, openWorkspace: true },
  { name: 'mobile-showcase', path: '/', viewport: { width: 390, height: 844 }, isMobile: true, isShowcase: true },
  { name: 'mobile-workspace', path: '/', viewport: { width: 390, height: 844 }, isMobile: true },
  { name: 'tariffs', path: '/tariffs.html', viewport: { width: 1440, height: 900 }, isMobile: false },
];

const browser = await chromium.launch({ headless: true });
const sheets = new Map();
const ruleCoverage = new Map();
const scenarioResults = [];

try {
  for (const scenario of scenarios) {
    const context = await browser.newContext({
      viewport: scenario.viewport,
      isMobile: scenario.isMobile,
      hasTouch: scenario.isMobile,
    });
    const page = await context.newPage();
    const cdp = await page.context().newCDPSession(page);
    const headers = new Map();
    let blockedRequests = 0;
    let pageErrors = 0;
    let controlInventory = [];
    let uiChecks = {};

    page.on('pageerror', () => { pageErrors += 1; });
    await page.route('**/*', async (route) => {
      const request = route.request();
      let url;
      try { url = new URL(request.url()); } catch {
        blockedRequests += 1;
        return route.abort();
      }
      const safeStaticGet = url.origin === origin
        && request.method() === 'GET'
        && !url.pathname.startsWith('/api/')
        && !url.pathname.startsWith('/auth/');
      if (safeStaticGet) return route.continue();
      blockedRequests += 1;
      return route.abort();
    });

    cdp.on('CSS.styleSheetAdded', ({ header }) => {
      headers.set(header.styleSheetId, header);
    });
    await cdp.send('DOM.enable');
    await cdp.send('CSS.enable');
    await cdp.send('CSS.startRuleUsageTracking');

    let scenarioError = null;
    let initialRuleUsage = [];
    try {
      const target = new URL(scenario.path, baseUrl).toString();
      await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 45000 });
      await page.waitForTimeout(1800);

      if (scenario.openWorkspace) {
        const cta = page.locator('button[data-action="open-workspace"]').first();
        if (await cta.count()) {
          await cta.click({ timeout: 7000 });
          await page.waitForTimeout(1800);
        }
      }

      if (scenario.name === 'mobile-workspace') {
        await page.waitForFunction(
          () => document.body.classList.contains('workspace-view'),
          { timeout: 12000 }
        );
        // Capture only first-viewport CSS before any scrolling or below-the-fold interaction.
        await page.waitForTimeout(1200);
        const initialStopped = await cdp.send('CSS.stopRuleUsageTracking');
        initialRuleUsage = initialStopped.ruleUsage || [];
        await cdp.send('CSS.startRuleUsageTracking');
      }

      // Exercise page content below the fold without submitting forms or invoking API actions.
      await page.evaluate(async () => {
        const step = Math.max(300, Math.floor(window.innerHeight * 0.8));
        for (let y = 0; y < document.documentElement.scrollHeight; y += step) {
          window.scrollTo(0, y);
          await new Promise((resolve) => requestAnimationFrame(resolve));
        }
        window.scrollTo(0, 0);
      });
      await page.waitForTimeout(700);
      controlInventory = await page.locator('button, [role="button"], a, input, select, textarea').evaluateAll((elements) =>
        elements.slice(0, 250).map((element) => {
          const style = getComputedStyle(element);
          const rect = element.getBoundingClientRect();
          return {
            tag: element.tagName.toLowerCase(),
            text: (element.innerText || element.value || '').trim().replace(/\\s+/g, ' ').slice(0, 100),
            ariaLabel: element.getAttribute('aria-label'),
            title: element.getAttribute('title'),
            id: element.id || null,
            className: typeof element.className === 'string' ? element.className.slice(0, 160) : null,
            type: element.getAttribute('type'),
            dataAction: element.getAttribute('data-action'),
            dataTheme: element.getAttribute('data-theme'),
            href: element.getAttribute('href'),
            visible: rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden',
          };
        })
      );

      if (scenario.name === 'desktop-showcase' || scenario.name === 'mobile-showcase') {
        const language = page.locator('select[aria-label*="Interface language"]').first();
        const languageCount = await language.count();
        let languageVisible = languageCount ? await language.isVisible().catch(() => false) : false;
        let mobileMenuOpened = false;
        if (scenario.name === 'mobile-showcase' && !languageVisible) {
          const menu = page.locator('button[data-action="mobile-open-menu"]').first();
          if (await menu.count() && await menu.isVisible().catch(() => false)) {
            await menu.click({ timeout: 3000 });
            await page.waitForTimeout(300);
            mobileMenuOpened = true;
            languageVisible = await language.isVisible().catch(() => false);
          }
        }
        const options = languageCount
          ? await language.locator('option').evaluateAll((items) => items.map((item) => ({
              value: item.value, label: item.label || item.textContent.trim(),
            })))
          : [];
        const languageContext = languageCount
          ? await language.evaluate((element) => {
              const chain = [];
              let node = element;
              for (let depth = 0; node && depth < 6; depth += 1, node = node.parentElement) {
                const style = getComputedStyle(node);
                const rect = node.getBoundingClientRect();
                chain.push({
                  tag: node.tagName.toLowerCase(),
                  id: node.id || null,
                  className: typeof node.className === 'string' ? node.className.slice(0, 160) : null,
                  display: style.display,
                  visibility: style.visibility,
                  opacity: style.opacity,
                  rect: { width: Math.round(rect.width), height: Math.round(rect.height) },
                });
              }
              return chain;
            })
          : [];
        const originalValue = languageCount && languageVisible ? await language.inputValue() : null;
        const initialHtmlLang = await page.locator('html').getAttribute('lang');
        let englishHtmlLang = null;
        let englishTextDetected = false;
        let restoredHtmlLang = null;
        if (languageVisible) {
          const englishOption = options.find((item) => /english/i.test(item.label) || /^en(?:[-_]|$)/i.test(item.value));
          if (englishOption) {
            await language.selectOption(englishOption.value);
            await page.waitForTimeout(350);
            englishHtmlLang = await page.locator('html').getAttribute('lang');
            const englishBodyText = await page.locator('body').innerText();
            englishTextDetected = /One system|AI Workspace|Create an account/i.test(englishBodyText);
            if (originalValue !== null) await language.selectOption(originalValue);
            await page.waitForTimeout(350);
            restoredHtmlLang = await page.locator('html').getAttribute('lang');
          }
        }
        uiChecks.language = {
          controlFound: languageCount > 0,
          visible: languageVisible,
          mobileMenuOpened,
          options,
          languageContext,
          initialHtmlLang,
          englishHtmlLang,
          englishTextDetected,
          restoredHtmlLang,
          restoredValue: languageCount && languageVisible ? await language.inputValue() : null,
        };
      }

      if (scenario.name === 'desktop-workspace' || scenario.name === 'mobile-workspace') {
        const profile = scenario.isMobile
          ? page.locator('button[data-action="switch-studio"]').filter({ hasText: /Профиль|Profile/i }).first()
          : page.locator('button.nav-item').filter({ hasText: /Профиль|Profile/i }).first();
        const profileCount = await profile.count();
        const profileVisible = profileCount ? await profile.isVisible().catch(() => false) : false;
        let profileOpened = false;
        let themeCandidates = [];
        let profileControls = [];
        let profileText = '';
        let themeBefore = null;
        let themeAfter = null;
        let themeRestored = null;
        if (profileVisible) {
          await profile.click({ timeout: 5000 });
          await page.waitForTimeout(450);
          profileOpened = true;
          profileText = (await page.locator('body').innerText()).slice(0, 5000);
          profileControls = await page.locator('button, [role="button"], select, input, label').evaluateAll((elements) =>
            elements.map((element) => {
              const style = getComputedStyle(element);
              const rect = element.getBoundingClientRect();
              return {
                tag: element.tagName.toLowerCase(),
                text: (element.innerText || element.value || '').trim().replace(/\\s+/g, ' ').slice(0, 100),
                ariaLabel: element.getAttribute('aria-label'),
                title: element.getAttribute('title'),
                id: element.id || null,
                className: typeof element.className === 'string' ? element.className.slice(0, 160) : null,
                dataAction: element.getAttribute('data-action'),
                visible: rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden',
              };
            }).filter((item) => item.visible).slice(0, 100)
          );
          themeBefore = await page.evaluate(() => ({
            htmlTheme: document.documentElement.getAttribute('data-theme'),
            bodyTheme: document.body.getAttribute('data-theme'),
            htmlClass: document.documentElement.className,
            bodyClass: document.body.className,
            storage: Object.keys(localStorage).filter((key) => /theme/i.test(key)).map((key) => [key, localStorage.getItem(key)]),
          }));
          themeCandidates = await page.locator('button, [role="button"], select, input, label').evaluateAll((elements) =>
            elements.map((element, index) => {
              const style = getComputedStyle(element);
              const rect = element.getBoundingClientRect();
              return {
                index,
                tag: element.tagName.toLowerCase(),
                text: (element.innerText || element.value || '').trim().replace(/\\s+/g, ' ').slice(0, 100),
                ariaLabel: element.getAttribute('aria-label'),
                title: element.getAttribute('title'),
                id: element.id || null,
                className: typeof element.className === 'string' ? element.className.slice(0, 160) : null,
                dataAction: element.getAttribute('data-action'),
                checked: 'checked' in element ? Boolean(element.checked) : null,
                value: 'value' in element ? element.value : null,
                visible: rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden',
              };
            }).filter((item) => /theme|тема|dark|light|светл|темн/i.test([
              item.text, item.ariaLabel, item.title, item.id, item.className, item.dataAction,
            ].join(' ')))
          );
          const candidate = themeCandidates.find((item) => item.visible);
          if (candidate) {
            const target = page.locator('button, [role="button"], select, input, label').nth(candidate.index);
            if (candidate.tag === 'select') {
              const choices = await target.locator('option').evaluateAll((items) => items.map((item) => ({
                value: item.value, label: item.label || item.textContent.trim(),
              })));
              const alternate = choices.find((item) => item.value !== candidate.value);
              if (alternate) {
                await target.selectOption(alternate.value);
                await page.waitForTimeout(300);
                themeAfter = await page.evaluate(() => ({
                  htmlTheme: document.documentElement.getAttribute('data-theme'),
                  bodyTheme: document.body.getAttribute('data-theme'),
                  htmlClass: document.documentElement.className,
                  bodyClass: document.body.className,
                  storage: Object.keys(localStorage).filter((key) => /theme/i.test(key)).map((key) => [key, localStorage.getItem(key)]),
                }));
                if (candidate.value !== null) await target.selectOption(candidate.value);
              }
            } else if (candidate.tag === 'button' || candidate.tag === 'input' || candidate.tag === 'label' || candidate.tag === 'div') {
              await target.click({ timeout: 3000 }).catch(() => {});
              await page.waitForTimeout(300);
              themeAfter = await page.evaluate(() => ({
                htmlTheme: document.documentElement.getAttribute('data-theme'),
                bodyTheme: document.body.getAttribute('data-theme'),
                htmlClass: document.documentElement.className,
                bodyClass: document.body.className,
                storage: Object.keys(localStorage).filter((key) => /theme/i.test(key)).map((key) => [key, localStorage.getItem(key)]),
              }));
              await target.click({ timeout: 3000 }).catch(() => {});
            }
            await page.waitForTimeout(300);
            themeRestored = await page.evaluate(() => ({
              htmlTheme: document.documentElement.getAttribute('data-theme'),
              bodyTheme: document.body.getAttribute('data-theme'),
              htmlClass: document.documentElement.className,
              bodyClass: document.body.className,
              storage: Object.keys(localStorage).filter((key) => /theme/i.test(key)).map((key) => [key, localStorage.getItem(key)]),
            }));
          }
        }
        uiChecks.profileTheme = {
          profileFound: profileCount > 0,
          profileVisible,
          profileOpened,
          profileText,
          profileControls,
          themeCandidates,
          themeBefore,
          themeAfter,
          themeRestored,
        };
      }
    } catch (error) {
      scenarioError = String(error?.message || error).slice(0, 500);
    }

    let ruleUsage = [];
    try {
      const stopped = await cdp.send('CSS.stopRuleUsageTracking');
      ruleUsage = stopped.ruleUsage || [];
    } catch (error) {
      scenarioError ||= 'CSS coverage failed: ' + String(error?.message || error).slice(0, 300);
    }

    const initialCssUsage = initialRuleUsage.filter((usage) => {
      const header = headers.get(usage.styleSheetId);
      return Boolean(header && (header.sourceURL || '').includes('/styles.css'));
    });
    const initialUsedStartOffsets = new Set(
      initialCssUsage.filter((usage) => usage.used).map((usage) => usage.startOffset)
    );

    const scenarioSheetStats = new Map();
    const sheetTextById = new Map();
    for (const usage of ruleUsage) {
      const header = headers.get(usage.styleSheetId);
      if (!header) continue;
      const sourceURL = header.sourceURL || '(inline stylesheet)';
      let sheetText = sheetTextById.get(usage.styleSheetId) || '';
      if (!sheetText) {
        try {
          const result = await cdp.send('CSS.getStyleSheetText', { styleSheetId: usage.styleSheetId });
          sheetText = result.text || '';
          sheetTextById.set(usage.styleSheetId, sheetText);
        } catch {
          // Keep rule usage even if Chrome cannot return the original source text.
        }
      }

      const sheetKey = sourceURL + '|' + (header.isInline ? 'inline' : 'external');
      const perScenario = scenarioSheetStats.get(sheetKey) || {
        sourceURL, ruleCount: 0, usedRules: 0, unusedRules: 0, observedRuleChars: 0, unusedRuleChars: 0, usedStartOffsets: new Set(),
      };
      const ruleChars = Math.max(0, usage.endOffset - usage.startOffset);
      perScenario.ruleCount += 1;
      perScenario.observedRuleChars += ruleChars;
      if (usage.used) {
        perScenario.usedRules += 1;
        perScenario.usedStartOffsets.add(usage.startOffset);
      }
      else {
        perScenario.unusedRules += 1;
        perScenario.unusedRuleChars += ruleChars;
      }
      scenarioSheetStats.set(sheetKey, perScenario);
      if (!sheets.has(sheetKey)) {
        sheets.set(sheetKey, {
          sourceURL,
          inline: Boolean(header.isInline),
          textLength: sheetText.length,
          text: sheetText,
          scenarios: new Set(),
        });
      }
      if (!sheets.get(sheetKey).text && sheetText) {
        sheets.get(sheetKey).text = sheetText;
        sheets.get(sheetKey).textLength = sheetText.length;
      }
      sheets.get(sheetKey).scenarios.add(scenario.name);

      const ruleKey = sheetKey + '|' + usage.startOffset + ':' + usage.endOffset;
      const current = ruleCoverage.get(ruleKey) || {
        sheetKey,
        startOffset: usage.startOffset,
        endOffset: usage.endOffset,
        used: false,
        scenarios: new Set(),
      };
      current.used ||= Boolean(usage.used);
      if (usage.used) current.scenarios.add(scenario.name);
      ruleCoverage.set(ruleKey, current);
    }

    scenarioResults.push({
      name: scenario.name,
      url: new URL(scenario.path, baseUrl).toString(),
      isMobile: scenario.isMobile,
      workspaceRequested: Boolean(scenario.openWorkspace || scenario.isMobile),
      ruleRecords: ruleUsage.length,
      initialCssRuleRecords: initialCssUsage.length,
      initialCssUsedRuleRecords: initialCssUsage.filter((usage) => usage.used).length,
      initialUsedStartOffsets: [...initialUsedStartOffsets],
      stylesheets: [...scenarioSheetStats.values()].map((item) => ({
        ...item,
        unusedRulePercent: item.ruleCount ? Number((item.unusedRules / item.ruleCount * 100).toFixed(1)) : null,
        usedStartOffsets: [...item.usedStartOffsets],
      })),
      blockedRequests,
      pageErrors,
      controls: controlInventory,
      uiChecks,
      error: scenarioError,
    });

    await cdp.detach();
    await context.close();
  }

  const probePage = await browser.newPage();
  const probeCdp = await probePage.context().newCDPSession(probePage);
  await probeCdp.send('DOM.enable');
  await probeCdp.send('CSS.enable');
  await probeCdp.send('CSS.startRuleUsageTracking');
  await probePage.setContent(
    '<style>.coverage-used { color: red; } .coverage-unused { color: blue; } @media (min-width: 9999px) { .coverage-inactive-media { color: green; } }</style><div class="coverage-used">probe</div>'
  );
  const probeResult = await probeCdp.send('CSS.stopRuleUsageTracking');
  const cssRuleUsageProbe = (probeResult.ruleUsage || []).map((item) => ({
    startOffset: item.startOffset,
    endOffset: item.endOffset,
    used: item.used,
  }));
  console.log('CSS_RULE_USAGE_PROBE ' + JSON.stringify(cssRuleUsageProbe));
  await probeCdp.detach();
  await probePage.close();

} finally {
  await browser.close();
}


function isInsideKeyframes(rule) {
  let parent = rule.parent;
  while (parent && parent.type !== 'root') {
    if (parent.type === 'atrule' && /keyframes$/i.test(parent.name)) return true;
    parent = parent.parent;
  }
  return false;
}

const mainSheetEntry = [...sheets.entries()].find(([key]) => key.includes('/styles.css'));
const mainCss = mainSheetEntry?.[1]?.text || '';
let cssRuleAnalysis = null;
let mobileCriticalCss = '';
let mobileStartupAnalysis = null;

if (mainCss) {
  const parsedRoot = postcss.parse(mainCss);
  const allRules = [];
  parsedRoot.walkRules((rule) => {
    if (isInsideKeyframes(rule)) return;
    const startOffset = rule.source?.start?.offset;
    const endOffset = rule.source?.end?.offset;
    if (Number.isInteger(startOffset) && Number.isInteger(endOffset)) {
      allRules.push({ startOffset, endOffset: endOffset + 1 });
    }
  });

  const fullGzipBytes = gzipSync(Buffer.from(mainCss)).length;
  const perScenarioAnalysis = scenarioResults.map((scenario) => {
    const cssStats = scenario.stylesheets.find((item) => item.sourceURL.includes('/styles.css'));
    if (!cssStats) {
      return {
        scenario: scenario.name,
        stylesheetLoaded: false,
        note: 'The page does not load /styles.css; its CSS is separate.',
      };
    }

    const usedOffsets = new Set(cssStats.usedStartOffsets || []);
    const unusedRules = allRules.filter((rule) => !usedOffsets.has(rule.startOffset));
    const usedOnlyRoot = parsedRoot.clone();

    usedOnlyRoot.walkRules((rule) => {
      if (isInsideKeyframes(rule)) return;
      const startOffset = rule.source?.start?.offset;
      if (!usedOffsets.has(startOffset)) rule.remove();
    });
    usedOnlyRoot.walkAtRules((atRule) => {
      if (!/^(media|supports|container|layer)$/i.test(atRule.name)) return;
      const hasMeaningfulContent = (atRule.nodes || []).some((node) =>
        node.type === 'rule' || node.type === 'atrule' || node.type === 'decl'
      );
      if (!hasMeaningfulContent) atRule.remove();
    });

    const usedOnlyCss = usedOnlyRoot.toString();
    const usedOnlyGzipBytes = gzipSync(Buffer.from(usedOnlyCss)).length;
    const unusedRuleChars = unusedRules.reduce(
      (sum, rule) => sum + Math.max(0, rule.endOffset - rule.startOffset), 0
    );
    return {
      scenario: scenario.name,
      stylesheetLoaded: true,
      cdpReportedUsedRules: cssStats.usedRules,
      totalStyleRules: allRules.length,
      usedStyleRules: allRules.length - unusedRules.length,
      unusedStyleRules: unusedRules.length,
      unusedRulePercent: allRules.length
        ? Number((unusedRules.length / allRules.length * 100).toFixed(1))
        : null,
      unusedRuleChars,
      fullGzipBytes,
      usedOnlyCssChars: usedOnlyCss.length,
      usedOnlyGzipBytes,
      estimatedGzipSavingsBytes: Math.max(0, fullGzipBytes - usedOnlyGzipBytes),
      usedRuleOffsetsMatched: allRules.length - unusedRules.length,
      offsetMatchDifference: Math.abs(cssStats.usedRules - (allRules.length - unusedRules.length)),
    };
  });

  const mobileInitial = scenarioResults.find((scenario) => scenario.name === 'mobile-workspace');
  const mobileInitialOffsets = new Set(mobileInitial?.initialUsedStartOffsets || []);
  assert.ok(mobileInitialOffsets.size > 0, 'No mobile first-viewport CSS rules were captured.');

  const initialRoot = parsedRoot.clone();
  initialRoot.walkRules((rule) => {
    if (isInsideKeyframes(rule)) return;
    const startOffset = rule.source?.start?.offset;
    if (!mobileInitialOffsets.has(startOffset)) rule.remove();
  });
  initialRoot.walkAtRules((atRule) => {
    if (!/^(media|supports|container|layer)$/i.test(atRule.name)) return;
    const hasMeaningfulContent = (atRule.nodes || []).some((node) =>
      node.type === 'rule' || node.type === 'atrule' || node.type === 'decl'
    );
    if (!hasMeaningfulContent) atRule.remove();
  });

  mobileCriticalCss = initialRoot.toString();
  const initialUsedStyleRules = allRules.filter((rule) => mobileInitialOffsets.has(rule.startOffset)).length;
  mobileStartupAnalysis = {
    scenario: 'mobile-workspace',
    cdpUsedRuleRecords: mobileInitial?.initialCssUsedRuleRecords || 0,
    matchedUniqueStyleRules: initialUsedStyleRules,
    totalStyleRules: allRules.length,
    criticalCssChars: mobileCriticalCss.length,
    criticalCssGzipBytes: gzipSync(Buffer.from(mobileCriticalCss)).length,
  };

  cssRuleAnalysis = {
    parser: 'PostCSS',
    mobileStartupCriticalCss: mobileStartupAnalysis,
    totalStyleRules: allRules.length,
    fullStylesheetChars: mainCss.length,
    fullGzipBytes,
    mobileCriticalCssChars: mobileCriticalCss.length,
    mobileCriticalCssGzipBytes: mobileCriticalCss ? gzipSync(Buffer.from(mobileCriticalCss)).length : null,
    scenarios: perScenarioAnalysis,
    note: 'Coverage ranges identify rules matched in each scenario. Unmatched rules are not automatically safe to delete; dynamic studios, dialogs, authenticated states, and animation/keyframe dependencies need separate verification.',
  };

}

const sheetReports = [...sheets.entries()].map(([key, sheet]) => {
  const rules = [...ruleCoverage.values()].filter((rule) => rule.sheetKey === key);
  const usedRules = rules.filter((rule) => rule.used);
  const unusedRules = rules.filter((rule) => !rule.used);
  const coveredChars = rules.reduce((sum, rule) => sum + Math.max(0, rule.endOffset - rule.startOffset), 0);
  const unusedChars = unusedRules.reduce((sum, rule) => sum + Math.max(0, rule.endOffset - rule.startOffset), 0);
  return {
    sourceURL: sheet.sourceURL,
    inline: sheet.inline,
    stylesheetChars: sheet.textLength,
    scenarios: [...sheet.scenarios].sort(),
    observedRuleCount: rules.length,
    usedRuleCount: usedRules.length,
    unusedRuleCount: unusedRules.length,
    unusedRulePercent: rules.length ? Number((unusedRules.length / rules.length * 100).toFixed(1)) : null,
    observedRuleChars: coveredChars,
    unusedRuleChars: unusedChars,
  };
}).sort((a, b) => {
  const aMain = /\/styles\.css(?:[?#]|$)/i.test(a.sourceURL) ? 0 : 1;
  const bMain = /\/styles\.css(?:[?#]|$)/i.test(b.sourceURL) ? 0 : 1;
  return aMain - bMain || a.sourceURL.localeCompare(b.sourceURL);
});

const mainStylesheet = sheetReports.find((sheet) => /\/styles\.css(?:[?#]|$)/i.test(sheet.sourceURL));

let criticalCssVerification = null;
if (mobileCriticalCss) {
  const verificationBrowser = await chromium.launch({ headless: true });
  const snapshots = {};
  try {
    for (const useCriticalCss of [false, true]) {
      const context = await verificationBrowser.newContext({
        viewport: { width: 390, height: 844 },
        isMobile: true,
        hasTouch: true,
        reducedMotion: 'reduce',
      });
      const page = await context.newPage();
      await page.route('**/*', async (route) => {
        const request = route.request();
        let url;
        try { url = new URL(request.url()); } catch { return route.abort(); }
        if (useCriticalCss && url.origin === origin && url.pathname === '/styles.css' && request.method() === 'GET') {
          return route.fulfill({
            status: 200,
            contentType: 'text/css; charset=utf-8',
            headers: { 'cache-control': 'no-store' },
            body: mobileCriticalCss,
          });
        }
        const safeStaticGet = url.origin === origin
          && request.method() === 'GET'
          && !url.pathname.startsWith('/api/')
          && !url.pathname.startsWith('/auth/');
        if (safeStaticGet) return route.continue();
        return route.abort();
      });

      await page.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 45000 });
      await page.waitForFunction(
        () => document.body.classList.contains('workspace-view'),
        null,
        { timeout: 15000 }
      );
      await page.waitForTimeout(1600);
      snapshots[useCriticalCss ? 'critical' : 'baseline'] = await page.evaluate(() => {
        const round = (value) => Math.round(value * 10) / 10;
        return [...document.querySelectorAll('body *')].map((element, index) => {
          const rect = element.getBoundingClientRect();
          const style = getComputedStyle(element);
          if (
            rect.width <= 0 || rect.height <= 0
            || rect.bottom <= 0 || rect.top >= innerHeight
            || rect.right <= 0 || rect.left >= innerWidth
            || style.display === 'none' || style.visibility === 'hidden'
          ) return null;
          const className = typeof element.className === 'string'
            ? element.className.trim().split(/\s+/).filter(Boolean).slice(0, 4).join('.')
            : '';
          return {
            key: element.tagName.toLowerCase() + '#' + element.id + '.' + className + '@' + index,
            rect: [round(rect.left), round(rect.top), round(rect.width), round(rect.height)],
            display: style.display,
            position: style.position,
            color: style.color,
            backgroundColor: style.backgroundColor,
            fontFamily: style.fontFamily,
            fontSize: style.fontSize,
            fontWeight: style.fontWeight,
            lineHeight: style.lineHeight,
            margin: style.margin,
            padding: style.padding,
            border: style.border,
            borderRadius: style.borderRadius,
            boxShadow: style.boxShadow,
            textAlign: style.textAlign,
          };
        }).filter(Boolean);
      });
      await context.close();
    }
  } finally {
    await verificationBrowser.close();
  }

  const baseline = snapshots.baseline || [];
  const critical = snapshots.critical || [];
  const baselineMap = new Map(baseline.map((item) => [item.key, JSON.stringify(item)]));
  const criticalMap = new Map(critical.map((item) => [item.key, JSON.stringify(item)]));
  const keys = new Set([...baselineMap.keys(), ...criticalMap.keys()]);
  const mismatches = [...keys].filter((key) => baselineMap.get(key) !== criticalMap.get(key));
  criticalCssVerification = {
    viewport: '390x844',
    baselineVisibleElements: baseline.length,
    criticalVisibleElements: critical.length,
    mismatchCount: mismatches.length,
    matches: mismatches.length === 0,
    firstMismatches: mismatches.slice(0, 5).map((key) => ({
      key,
      baseline: baselineMap.get(key) || null,
      critical: criticalMap.get(key) || null,
    })),
  };
}

if (mobileCriticalCss) {
  assert.equal(criticalCssVerification?.matches, true, 'Mobile first-viewport critical CSS changed visible element styles.');
}

const report = {
  generatedAt: new Date().toISOString(),
  baseUrl,
  safety: {
    readOnly: true,
    allowedRequests: 'same-origin GET static assets only',
    blockedRequests: 'all non-same-origin requests, API/auth paths, and all non-GET methods',
    noFormsSubmitted: true,
    noGenerationOrPaymentActions: true,
  },
  scenarios: scenarioResults,
  stylesheets: sheetReports,
  mainStylesheet,
  cssRuleAnalysis,
  criticalCssVerification,
  mainStylesheetSource: mainStylesheet ? sheets.get([...sheets.keys()].find((key) => key.includes('/styles.css')))?.text || null : null,
  note: 'Mobile startup critical CSS is generated from rule usage during initial page load through Workspace readiness, before scrolling. This includes startup splash and Workspace states; full-page coverage is measured separately, and unused rules are not safe to delete without dynamic-state verification.',
};

await mkdir('artifacts', { recursive: true });
if (mobileCriticalCss) await writeFile('artifacts/nabex-mobile-critical.css', mobileCriticalCss);
await writeFile('artifacts/nabex-production-css-coverage.json', JSON.stringify(report, null, 2));
console.log(JSON.stringify({
  mainStylesheet,
  cssRuleAnalysis,
  criticalCssVerification,
  scenarios: scenarioResults,
  stylesheetCount: sheetReports.length,
  reportPath: 'artifacts/nabex-production-css-coverage.json',
}, null, 2));

if (!mainStylesheet) {
  console.error('WARNING: Production /styles.css was not observed. Check the production HTML and asset path.');
}
