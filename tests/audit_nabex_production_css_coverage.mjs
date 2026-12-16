import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { chromium } from 'playwright';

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
        sourceURL, ruleCount: 0, usedRules: 0, unusedRules: 0, observedRuleChars: 0, unusedRuleChars: 0,
      };
      const ruleChars = Math.max(0, usage.endOffset - usage.startOffset);
      perScenario.ruleCount += 1;
      perScenario.observedRuleChars += ruleChars;
      if (usage.used) perScenario.usedRules += 1;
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
      stylesheets: [...scenarioSheetStats.values()].map((item) => ({
        ...item,
        unusedRulePercent: item.ruleCount ? Number((item.unusedRules / item.ruleCount * 100).toFixed(1)) : null,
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
  mainStylesheetSource: mainStylesheet ? sheets.get([...sheets.keys()].find((key) => key.includes('/styles.css')))?.text || null : null,
  note: 'Unused rules are only unused across the scenarios listed here. Do not delete CSS from this report alone; dynamic studios, dialogs, authenticated states and other routes require additional coverage.',
};

await mkdir('artifacts', { recursive: true });
await writeFile('artifacts/nabex-production-css-coverage.json', JSON.stringify(report, null, 2));
console.log(JSON.stringify({
  mainStylesheet,
  scenarios: scenarioResults,
  stylesheetCount: sheetReports.length,
  reportPath: 'artifacts/nabex-production-css-coverage.json',
}, null, 2));

if (!mainStylesheet) {
  console.error('WARNING: Production /styles.css was not observed. Check the production HTML and asset path.');
}
