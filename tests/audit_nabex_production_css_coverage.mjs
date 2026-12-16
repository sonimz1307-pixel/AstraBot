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
    let initialVisibleCssUsage = { elementCount: 0, matchedRuleRecords: 0, totalStyleRules: 0, criticalCss: '' };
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

      if (scenario.isMobile) {
        await page.waitForFunction(
          () => document.body.classList.contains('workspace-view'),
          { timeout: 12000 }
        );
        // Capture only first-viewport CSS before any scrolling or below-the-fold interaction.
        await page.waitForTimeout(1200);
        const initialStopped = await cdp.send('CSS.stopRuleUsageTracking');
        initialRuleUsage = initialStopped.ruleUsage || [];

        // CSS coverage counts rules used anywhere in the DOM. Build a true first-viewport
        // subset from CSSOM by matching rules against visible elements and their ancestors.
        initialVisibleCssUsage = await page.evaluate(() => {
          const sheet = [...document.styleSheets].find((item) => {
            try { return item.href && new URL(item.href).pathname.endsWith('/styles.css'); }
            catch { return false; }
          });
          if (!sheet) throw new Error('Production /styles.css was not found in document.styleSheets.');

          const visibleElements = [...document.querySelectorAll('body *')].filter((element) => {
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            return rect.width > 0 && rect.height > 0
              && rect.bottom > 0 && rect.top < innerHeight
              && rect.right > 0 && rect.left < innerWidth
              && style.display !== 'none' && style.visibility !== 'hidden';
          });

          const relevantNodes = new Set([document.documentElement, document.body]);
          for (const element of visibleElements) {
            for (let current = element; current; current = current.parentElement) relevantNodes.add(current);
          }

          let totalStyleRules = 0;
          let matchedRuleRecords = 0;
          const matchesVisibleNode = (selectorText) => {
            const variants = [selectorText];
            const withoutPseudoElements = selectorText
              .replace(/::[a-zA-Z-]+(?:\([^)]*\\))?/g, '')
              .replace(/:(before|after|first-line|first-letter)\b/g, '');
            if (withoutPseudoElements !== selectorText) variants.push(withoutPseudoElements);

            let tested = false;
            for (const node of relevantNodes) {
              for (const selector of variants) {
                try {
                  const matched = node.matches(selector);
                  tested = true;
                  if (matched) return true;
                } catch {
                  // Unsupported pseudo syntax is handled conservatively below.
                }
              }
            }
            return !tested;
          };

          const serializeRules = (rules) => {
            let output = '';
            for (const rule of rules) {
              if (rule.type === 1) { // CSSStyleRule
                totalStyleRules += 1;
                if (matchesVisibleNode(rule.selectorText)) {
                  matchedRuleRecords += 1;
                  output += rule.cssText + '\n';
                }
                continue;
              }

              if (rule.type === 4) { // CSSMediaRule
                if (!matchMedia(rule.conditionText).matches) continue;
                const inner = serializeRules(rule.cssRules);
                if (inner) output += `@media ${rule.conditionText} {\n${inner}\n}\n`;
                continue;
              }

              if (rule.type === 12) { // CSSSupportsRule
                let supported = true;
                try { supported = CSS.supports(rule.conditionText); } catch {}
                if (!supported) continue;
                const inner = serializeRules(rule.cssRules);
                if (inner) output += `@supports ${rule.conditionText} {\n${inner}\n}\n`;
                continue;
              }

              if (rule.type === 7 || rule.type === 5 || rule.type === 2 || rule.type === 10 || rule.type === 3) {
                // Preserve keyframes, font faces, charset/namespace declarations and imports.
                output += rule.cssText + '\n';
                continue;
              }

              if (rule.cssRules) {
                const inner = serializeRules(rule.cssRules);
                if (inner) {
                  const brace = rule.cssText.indexOf('{');
                  const header = brace >= 0 ? rule.cssText.slice(0, brace).trim() : rule.cssText;
                  output += `${header} {\n${inner}\n}\n`;
                }
                continue;
              }

              output += rule.cssText + '\n';
            }
            return output;
          };

          return {
            elementCount: visibleElements.length,
            matchedRuleRecords,
            totalStyleRules,
            criticalCss: serializeRules(sheet.cssRules),
          };
        });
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
      initialVisibleElementCount: initialVisibleCssUsage.elementCount,
      initialVisibleCssMatchedRuleRecords: initialVisibleCssUsage.matchedRuleRecords,
      initialVisibleCssTotalStyleRules: initialVisibleCssUsage.totalStyleRules,
      initialVisibleCriticalCss: initialVisibleCssUsage.criticalCss,
      stylesheets: [...scenarioSheetStats.values()].map((item) => ({
        ...item,
        unusedRulePercent: item.ruleCount ? Number((item.unusedRules / item.ruleCount * 100).toFixed(1)) : null,
        usedStartOffsets: [...item.usedStartOffsets],
      })),
      blockedRequests,
      pageErrors,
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
let initialViewportAnalysis = null;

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
  mobileCriticalCss = mobileInitial?.initialVisibleCriticalCss || '';
  initialViewportAnalysis = {
    scenario: 'mobile-workspace',
    visibleElementCount: mobileInitial?.initialVisibleElementCount || 0,
    matchedStyleRuleRecords: mobileInitial?.initialVisibleCssMatchedRuleRecords || 0,
    totalStyleRulesConsidered: mobileInitial?.initialVisibleCssTotalStyleRules || 0,
    criticalCssChars: mobileCriticalCss.length,
    criticalCssGzipBytes: mobileCriticalCss ? gzipSync(Buffer.from(mobileCriticalCss)).length : 0,
  };

  cssRuleAnalysis = {
    parser: 'PostCSS',
    initialViewportCriticalCss: initialViewportAnalysis,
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
  note: 'Mobile critical CSS is generated from CSS rules matched to elements visible in the first viewport, including inherited and pseudo-element rules. Full-page coverage is measured separately; unused rules are not safe to delete without dynamic-state verification.',
};

await mkdir('artifacts', { recursive: true });
if (mobileCriticalCss) await writeFile('artifacts/nabex-mobile-critical.css', mobileCriticalCss);
await writeFile('artifacts/nabex-production-css-coverage.json', JSON.stringify(report, null, 2));
if (!mobileCriticalCss) assert.fail('No mobile first-viewport critical CSS was generated.');
assert.equal(criticalCssVerification?.matches, true, 'Mobile first-viewport critical CSS changed visible element styles.');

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
