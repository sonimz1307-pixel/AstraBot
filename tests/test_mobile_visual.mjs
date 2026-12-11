import { chromium } from 'playwright';
import { mkdir } from 'node:fs/promises';

const baseUrl = process.env.NABEX_PREVIEW_URL || 'http://127.0.0.1:4173/';
const viewports = [320, 375, 390, 430, 768, 1024, 1280, 1440, 1640];
const browser = await chromium.launch({ headless: true });

try {
  await mkdir('test-results/mobile', { recursive: true });
  for (const width of viewports) {
    const context = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 1 });
    await context.addInitScript(() => {
      try {
        localStorage.removeItem('astrabot:view');
        sessionStorage.removeItem('nabex:mobileSplashSeen');
      } catch (_) {}
    });
    const page = await context.newPage();
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.hostname === '127.0.0.1' || url.hostname === 'localhost') return route.continue();
      return route.abort();
    });

    try {
      await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
      const mobile = width <= 900;
      await page.waitForFunction(
        (expected) => document.body.classList.contains(expected),
        mobile ? 'workspace-view' : 'showcase-view',
        { timeout: 15000 },
      );

      // Do not capture the branded startup overlay as if it were the actual page.
      await page.waitForFunction(
        () => {
          const splash = document.getElementById('mobileSplashScreen');
          if (!splash) return true;
          const style = window.getComputedStyle(splash);
          return document.documentElement.classList.contains('mobile-splash-seen')
            || document.body.classList.contains('mobile-splash-gone')
            || style.display === 'none'
            || style.visibility === 'hidden';
        },
        { timeout: 10000 },
      );
      await page.waitForTimeout(120);
      await page.locator(mobile ? '#workspaceSection' : '#showcaseView').waitFor({ state: 'visible' });

      // Verify that the visible RU/EN selector works on mobile and desktop, and synchronizes every header.
      const setLanguage = async (language) => {
        if (mobile) {
          const languageSwitcher = page.locator('.language-switcher--mobile:visible').first();
          const nativeLanguageSelect = languageSwitcher.locator('select.global-language-select');
          if (await nativeLanguageSelect.count()) {
            await nativeLanguageSelect.selectOption(language);
          } else {
            const languageTrigger = languageSwitcher.locator('.ab-select-trigger');
            await languageTrigger.waitFor({ state: 'visible' });
            await languageTrigger.click();
            await languageSwitcher.locator(`.ab-select-option[data-value="${language}"]`).click();
          }
        } else {
          const languageSwitcher = page.locator('.language-switcher--segmented:visible');
          const languageButton = languageSwitcher.locator(`[data-action="set-language"][data-language="${language}"]`);
          await languageButton.waitFor({ state: 'visible' });
          await languageButton.click();
          await page.waitForFunction((expected) => {
            const active = document.querySelector('.language-switcher--segmented .language-option[aria-pressed="true"]');
            return active?.dataset.language === expected;
          }, language);
        }
        await page.waitForFunction((expected) => document.documentElement.lang === expected
          && localStorage.getItem('nabex:interfaceLanguage') === expected
          && Array.from(document.querySelectorAll('.global-language-select')).every((select) => select.value === expected), language);
        if (!mobile) {
          await page.waitForFunction((expected) => {
            const studioLabel = document.querySelector('.site-primary-nav [data-label-ru="Студии"]');
            const workspaceLabel = document.querySelector('.workspace-button-label');
            return studioLabel?.textContent.trim() === (expected === 'en' ? 'Studios' : 'Студии')
              && workspaceLabel?.textContent.trim() === (expected === 'en' ? 'Open Workspace' : 'Открыть Workspace');
          }, language);
        }
      };
      await setLanguage('en');
      if (mobile) {
        await page.locator('[data-action="mobile-open-menu"]').click();
        for (const [studio, expected] of [['image', 'Image'], ['video', 'Video'], ['voice', 'Voice'], ['music', 'Audio / Music']]) {
          const label = page.locator(`#mobileStudioMenu [data-studio="${studio}"] strong`);
          await label.waitFor({ state: 'visible' });
          if ((await label.innerText()).trim() !== expected) {
            throw new Error(`English mobile menu label mismatch for ${studio}`);
          }
        }
        await page.locator('#mobileNavDrawer [data-action="mobile-close-overlays"]').click();
      }
      await setLanguage('ru');
      console.log(`RU/EN selector persistence passed at ${width}px`);

      // Exercise the mobile studio drawer and verify that each creative workspace can be selected.
      if (mobile) {
        const studioMenu = page.locator('#mobileStudioMenu');
        for (const studio of ['image', 'video', 'music', 'voice']) {
          await page.locator('[data-action="mobile-open-menu"]').click();
          await studioMenu.waitFor({ state: 'visible' });
          const studioButton = studioMenu.locator(`[data-action="switch-studio"][data-studio="${studio}"]`);
          await studioButton.waitFor({ state: 'visible' });
          await studioButton.click();
          await page.waitForFunction(() => {
            const title = document.querySelector('#mobileStudioTitle');
            return !!title && title.textContent.trim().length > 0
              && !document.body.classList.contains('mobile-nav-open');
          }, { timeout: 5000 });
          // Wait for the drawer's CSS exit transition, not only the state class removal.
          await page.waitForFunction(() => {
            const drawer = document.querySelector('.mobile-nav-drawer');
            if (!drawer) return true;
            return drawer.getBoundingClientRect().right <= 1;
          }, { timeout: 5000 });
          const studioViewport = await page.evaluate(() => {
            const width = window.innerWidth;
            const overflowing = Array.from(document.querySelectorAll('body *'))
              .map((element) => {
                const rect = element.getBoundingClientRect();
                const style = window.getComputedStyle(element);
                return {
                  tag: element.tagName.toLowerCase(),
                  id: element.id || '',
                  className: typeof element.className === 'string' ? element.className : '',
                  right: Math.round(rect.right),
                  left: Math.round(rect.left),
                  width: Math.round(rect.width),
                  scrollWidth: element.scrollWidth,
                  clientWidth: element.clientWidth,
                  position: style.position,
                };
              })
              .filter((item) => item.width > 0 && (item.right > width + 1 || item.left < -1 || item.scrollWidth > item.clientWidth + 2))
              .slice(0, 12);
            return {
              width,
              document: document.documentElement.scrollWidth,
              body: document.body.scrollWidth,
              overflowing,
            };
          });
          if (studioViewport.document > studioViewport.width + 1 || studioViewport.body > studioViewport.width + 1) {
            throw new Error(`Horizontal overflow after switching to ${studio} at ${width}px: ${JSON.stringify(studioViewport.overflowing)}`);
          }
          await page.screenshot({ path: `test-results/mobile/viewport-${width}-${studio}.png`, fullPage: true });
          console.log(`Responsive studio screenshot passed: ${studio} at ${width}px`);
        }
      }

      const metrics = await page.evaluate((isMobile) => {
        const title = isMobile
          ? document.querySelector('#mobileStudioTitle')
          : document.querySelector('.showcase-hero h1');
        const primaryAction = isMobile
          ? document.querySelector('.mobile-bottom-bar .mobile-bottom-item')
          : document.querySelector('.showcase-hero__actions .btn.primary');
        const rect = (element) => element ? element.getBoundingClientRect().toJSON() : null;
        return {
          viewport: window.innerWidth,
          document: document.documentElement.scrollWidth,
          body: document.body.scrollWidth,
          title: rect(title),
          primaryAction: rect(primaryAction),
          workspace: isMobile ? rect(document.querySelector('#workspaceSection')) : null,
          mobileBar: isMobile ? rect(document.querySelector('.mobile-bottom-bar')) : null,
          chatComposer: isMobile ? rect(document.querySelector('.chat-composer')) : null,
        };
      }, mobile);

      if (metrics.document > metrics.viewport + 1 || metrics.body > metrics.viewport + 1) {
        throw new Error(`Horizontal overflow at ${width}px: document=${metrics.document}, body=${metrics.body}`);
      }
      if (!metrics.title || metrics.title.width <= 0 || metrics.title.right > width + 1) {
        throw new Error(`Main title is clipped or missing at ${width}px`);
      }
      if (!metrics.primaryAction || metrics.primaryAction.width <= 0 || metrics.primaryAction.right > width + 1) {
        throw new Error(`Primary action is clipped or missing at ${width}px`);
      }
      if (mobile && (!metrics.workspace || !metrics.mobileBar || metrics.mobileBar.width <= 0)) {
        throw new Error(`Mobile workspace chrome is missing at ${width}px`);
      }
      if (mobile && metrics.chatComposer && metrics.chatComposer.height > 0
        && metrics.chatComposer.bottom > metrics.mobileBar.top + 1) {
        throw new Error(`Chat composer overlaps fixed mobile navigation at ${width}px: composer bottom=${metrics.chatComposer.bottom}, navigation top=${metrics.mobileBar.top}`);
      }

      // The CI preview serves static frontend files without the live backend.
      // Hide transport-error notifications in screenshots; notification behavior is covered separately.
      await page.addStyleTag({ content: '#toastStack { display: none !important; }' });
      await page.screenshot({ path: `test-results/mobile/viewport-${width}.png`, fullPage: true });
      console.log(`Responsive visual smoke passed at ${width}px (${mobile ? 'workspace' : 'showcase'})`);
    } finally {
      await context.close();
    }
  }
} finally {
  await browser.close();
}
