import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const { chromium } = createRequire(import.meta.url)('playwright');
const origin = 'http://127.0.0.1:18432';
const site = new URL('../production/timeweb/site/', import.meta.url);
const mobileContextOptions = {
  viewport: {width: 400, height: 850},
  isMobile: true,
  hasTouch: true,
};
const trend = {
  id: 'workshop-like-session-fixture',
  slug: 'workshop-like-session-fixture',
  title: 'Когда перестарался с реализмом',
  type: 'video',
  available: true,
  generation_paused: true,
  likes_count: 1,
  views_count: 4,
};

const browser = await chromium.launch({
  ...(process.env.NABEX_TEST_BROWSER_CHANNEL && {channel: process.env.NABEX_TEST_BROWSER_CHANNEL}),
});
try {
  for (const [sessionStatus, heading, control, mobileViews = false, concurrentViews = false] of [
    [401, 'Войдите, чтобы продолжить', 'Войти в Nabex'],
    [503, 'Не удалось проверить вход', 'Повторить проверку входа'],
    [200],
    [401, null, null, true],
    [401, null, null, true, true],
  ]) {
    const context = await browser.newContext(mobileViews || sessionStatus === 200 ? mobileContextOptions : {});
    if (sessionStatus === 200) {
      await context.addInitScript(() => {
        window.webkit = {messageHandlers: {performAction: {postMessage() {}}}};
        if (!sessionStorage.getItem('nabex:workshopTelegramSession')) {
          sessionStorage.setItem('nabex:workshopTelegramSession', 'test-telegram-session');
        }
      });
    }
    const page = await context.newPage();
    const mutations = [];
    const likeMethods = [];
    const unexpected = [];
    let sessionReads = 0;
    let liked = false;
    let consentAccepted = false;
    let consentRequests = 0;
    let likesSaved = 0;
    let views = trend.views_count;
    let viewRequests = 0;
    const guestSessions = new Set();
    const firstViewRequest = Promise.withResolvers();
    const firstViewRelease = Promise.withResolvers();

    const handleRoute = async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) {
        unexpected.push(request.url());
        return route.abort();
      }
      if (request.method() !== 'GET') {
        if (sessionStatus === 200 && url.pathname === '/api/workspace/legal/accept-current' && request.method() === 'POST') {
          assert.equal(await request.headerValue('authorization'), 'Bearer test-telegram-session');
          assert.deepEqual(request.postDataJSON(), {terms_accepted: true, personal_data_accepted: true});
          consentRequests++;
          consentAccepted = true;
          return route.fulfill({json: {ok: true, access_token: 'test-telegram-renewed'}});
        }
        if (sessionStatus === 200 && url.pathname === '/api/trends/' + trend.id + '/like'
          && ['POST', 'DELETE'].includes(request.method())) {
          likeMethods.push(request.method());
          if (!consentAccepted) {
            return route.fulfill({status: 428, json: {detail: {code: 'LEGAL_CONSENT_REQUIRED'}}});
          }
          assert.equal(await request.headerValue('authorization'), 'Bearer test-telegram-renewed');
          liked = request.method() === 'POST';
          if (liked) likesSaved++;
          return route.fulfill({json: {liked, likes_count: Number(liked)}});
        }
        if (url.pathname === '/api/trends/' + trend.id + '/view' && request.method() === 'POST') {
          if (sessionStatus !== 200 && !mobileViews) return route.fulfill({json: {recorded: false}});
          viewRequests++;
          if (mobileViews) {
            const cookies = (await request.headerValue('cookie') ?? '').split(/;\s*/);
            if (cookies.some(cookie => guestSessions.has(cookie))) {
              return route.fulfill({json: {recorded: false}});
            }
            if (concurrentViews && viewRequests === 1) {
              firstViewRequest.resolve();
              await firstViewRelease.promise;
            }
            const sessionCookie = 'nabex_trend_session=workshop-test-guest-' + (guestSessions.size + 1);
            guestSessions.add(sessionCookie);
            views++;
            return route.fulfill({
              headers: {'set-cookie': sessionCookie + '; Path=/; HttpOnly; SameSite=Lax'},
              json: {recorded: true},
            });
          }
          if (viewRequests >= 3) return route.fulfill({status: 503, json: {detail: 'Test view outage'}});
          const recorded = viewRequests === 1;
          if (recorded) views++;
          return route.fulfill({json: {recorded}});
        }
        mutations.push(request.method() + ' ' + url.pathname);
        return route.abort();
      }
      if (url.pathname === '/trends' || url.pathname === '/trend/' + trend.slug) {
        return route.fulfill({path: fileURLToPath(new URL('trends.html', site))});
      }
      if (url.pathname === '/api/workspace/me') {
        sessionReads++;
        if (sessionStatus === 200) return route.fulfill({json: {user: {id: 'test-account'}}});
        return route.fulfill({status: sessionStatus, json: {detail: 'Test session response'}});
      }
      if (url.pathname === '/api/trends/config') {
        return route.fulfill({json: {marketplace_enabled: true}});
      }
      if (url.pathname === '/api/trends') {
        return route.fulfill({
          json: {items: [{...trend, liked: false, views_count: views,
            likes_count: sessionStatus === 200 ? Number(liked) : 1}]},
        });
      }
      if (url.pathname === '/api/trends/' + trend.slug) {
        return route.fulfill({json: sessionStatus === 200
          ? {...trend, liked, views_count: views, likes_count: Number(liked)}
          : {...trend, views_count: views, liked: sessionStatus === 503}});
      }
      if (/^\/trends[\w-]*\.(css|js)$/.test(url.pathname)) {
        return route.fulfill({path: fileURLToPath(new URL(url.pathname.slice(1), site))});
      }
      return route.fulfill({status: 404, body: ''});
    };
    await context.route('**/*', handleRoute);

    const viewBadge = (count, tab = page) => tab.getByRole('img', {name: 'Просмотры: ' + count, exact: true});
    const viewResponse = (tab = page) => tab.waitForResponse(response =>
      new URL(response.url()).pathname === '/api/trends/' + trend.id + '/view' &&
      response.request().method() === 'POST');

    if (concurrentViews) {
      const secondTab = await context.newPage();
      const first = viewResponse();
      const second = viewResponse(secondTab);
      const detailUrl = origin + '/trend/' + trend.slug;
      try {
        await page.goto(detailUrl);
        await Promise.race([firstViewRequest.promise, first]);
        await secondTab.goto(detailUrl);
        await viewBadge(4, secondTab).waitFor();
        await secondTab.waitForFunction(async () => (await navigator.locks.query()).pending
          .some(lock => lock.name === 'nabex:trend-view-cookie'), undefined, {timeout: 5000});
        assert.equal(viewRequests, 1);
        assert.deepEqual(await context.cookies(), []);
      } finally {
        firstViewRelease.resolve();
      }
      const responses = await Promise.all([first, second]);
      assert.deepEqual(responses.map(response => response.status()), [200, 200]);
      const results = await Promise.all(responses.map(response => response.json()));
      assert.deepEqual(results.map(result => result.recorded), [true, false]);
      await viewBadge(5).waitFor();
      await viewBadge(5, secondTab).waitFor();
      assert.equal(viewRequests, 2);
      assert.equal(views, 5);
      assert.deepEqual(mutations, []);
      assert.deepEqual(unexpected, []);
      console.log('Workshop concurrent guest views: second tab waits for the cookie; exactly one view is recorded');
      await context.close();
      continue;
    }

    if (mobileViews) {
      const titleLink = page.getByRole('link', {name: trend.title, exact: true});
      const catalog = page.getByRole('link', {name: 'Каталог', exact: true});
      const guestSession = page.waitForResponse(response =>
        new URL(response.url()).pathname === '/api/workspace/me');
      await page.goto(origin + '/trends');
      assert.equal((await guestSession).status(), 401);
      assert.equal(await page.evaluate(() => window.innerWidth), 400);
      await viewBadge(4).waitFor();

      for (const recorded of [true, false]) {
        if (!recorded) {
          await catalog.tap();
          await titleLink.waitFor();
          await viewBadge(5).waitFor();
        }
        const view = viewResponse();
        await titleLink.tap();
        const response = await view;
        assert.equal(response.status(), 200);
        assert.equal((await response.json()).recorded, recorded);
        await viewBadge(5).waitFor();
      }

      const secondTab = await context.newPage();
      const secondTabView = viewResponse(secondTab);
      await secondTab.goto(origin + '/trend/' + trend.slug);
      const response = await secondTabView;
      assert.equal(response.status(), 200);
      assert.equal((await response.json()).recorded, false);
      await viewBadge(5, secondTab).waitFor();
      await viewBadge(5).waitFor();
      assert.equal(viewRequests, 3);
      assert.equal(guestSessions.size, 1);
      console.log('Workshop mobile guest views: catalog and detail agree; repeat visit and second tab leave count unchanged');

      const independentContext = await browser.newContext(mobileContextOptions);
      await independentContext.route('**/*', handleRoute);
      assert.deepEqual(await independentContext.cookies(), []);
      const independentPage = await independentContext.newPage();
      const independentSession = independentPage.waitForResponse(response =>
        new URL(response.url()).pathname === '/api/workspace/me');
      const firstIndependentView = viewResponse(independentPage);
      await independentPage.goto(origin + '/trend/' + trend.slug);
      assert.equal((await independentSession).status(), 401);
      assert.equal(await independentPage.evaluate(() => window.innerWidth), 400);
      const confirmedView = await firstIndependentView;
      assert.equal(confirmedView.status(), 200);
      assert.equal((await confirmedView.json()).recorded, true);
      await viewBadge(6, independentPage).waitFor();

      const repeatedIndependentView = viewResponse(independentPage);
      await independentPage.reload();
      const repeatedView = await repeatedIndependentView;
      assert.equal(repeatedView.status(), 200);
      assert.equal((await repeatedView.json()).recorded, false);
      await viewBadge(6, independentPage).waitFor();
      assert.equal(guestSessions.size, 2);
      assert.equal(viewRequests, 5);
      assert.equal(views, 6);
      assert.deepEqual(mutations, []);
      assert.deepEqual(unexpected, []);
      console.log('Workshop independent mobile guest views: two sessions at 400 px record one view each; repeat opens do not count');
      await independentContext.close();
      await context.close();
      continue;
    }

    if (sessionStatus === 200) {
      const catalogHeart = page.getByRole('button', {name: 'Нравится: ' + trend.title, exact: true});
      const detailHeart = page.getByRole('button', {name: 'Нравится', exact: true});
      const titleLink = page.getByRole('link', {name: trend.title, exact: true});
      const favorites = page.getByRole('link', {name: 'Понравившиеся', exact: true});
      const catalog = page.getByRole('link', {name: 'Каталог', exact: true});
      const emptyList = page.getByRole('heading', {name: 'Здесь пока пусто', exact: true});

      await page.goto(origin + '/trends');
      await catalogHeart.and(page.locator('[aria-pressed="false"]')).waitFor();
      await viewBadge(4).waitFor();
      const catalogTimeOrigin = await page.evaluate(() => performance.timeOrigin);
      await catalogHeart.click();
      const consent = page.getByRole('dialog');
      await consent.getByRole('heading', {name: 'Примите условия Nabex'}).waitFor();
      assert.equal(await catalogHeart.getAttribute('aria-pressed'), 'false');
      assert.equal(likesSaved, 0);
      const terms = consent.getByRole('checkbox', {name: 'Принимаю условия использования'});
      const personalData = consent.getByRole('checkbox', {name: 'Даю согласие на обработку персональных данных'});
      const accept = consent.getByRole('button', {name: 'Принять и продолжить'});
      assert.equal(await terms.isChecked(), false);
      assert.equal(await personalData.isChecked(), false);
      await terms.check();
      await accept.click();
      assert.equal(consentRequests, 0);
      await personalData.check();
      await accept.click();
      await consent.waitFor({state: 'hidden'});
      assert.equal(consentRequests, 1);
      assert.deepEqual(likeMethods, ['POST']);
      await catalogHeart.click();
      await catalogHeart.and(page.locator('[aria-pressed="true"]')).waitFor();
      assert.equal(await page.evaluate(() => performance.timeOrigin), catalogTimeOrigin);
      await titleLink.click();
      await detailHeart.and(page.locator('[aria-pressed="true"]')).waitFor();
      await viewBadge(5).waitFor();
      await favorites.click();
      await catalogHeart.and(page.locator('[aria-pressed="true"]')).waitFor();
      await viewBadge(5).waitFor();
      const duplicateView = viewResponse();
      await titleLink.click();
      assert.equal((await (await duplicateView).json()).recorded, false);
      await viewBadge(5).waitFor();
      await detailHeart.and(page.locator('[aria-pressed="true"]')).click();
      await detailHeart.and(page.locator('[aria-pressed="false"]')).waitFor();

      const failedView = viewResponse();
      await page.reload();
      assert.equal((await failedView).status(), 503);
      await viewBadge(5).waitFor();
      await detailHeart.and(page.locator('[aria-pressed="false"]')).waitFor();
      await catalog.click();
      await catalogHeart.and(page.locator('[aria-pressed="false"]')).waitFor();
      await favorites.click();
      await emptyList.waitFor();
      await page.reload();
      await emptyList.waitFor();
      assert.deepEqual(likeMethods, ['POST', 'POST', 'DELETE']);
      assert.equal(likesSaved, 1);
      assert.equal(viewRequests, 3);
      assert.deepEqual(mutations, []);
      assert.deepEqual(unexpected, []);
      console.log('Workshop Telegram likes: 428 opens consent, one saved like on retry with the renewed session, catalog/detail/favorites agree');
      console.log('Workshop views: count increases only on confirmation; duplicate and 503 leave it unchanged');
      await context.close();
      continue;
    }

    const dialog = page.getByRole('dialog');
    for (const [path, buttonName, expectedPressed] of [
      ['/trends', 'Нравится: ' + trend.title, 'false'],
      ['/trend/' + trend.slug, 'Нравится', String(sessionStatus === 503)],
    ]) {
      const previousReads = sessionReads;
      await page.goto(origin + path);
      const heart = page.getByRole('button', {name: buttonName, exact: true});
      await heart.click();
      await dialog.getByRole('heading', {name: heading, exact: true}).waitFor();
      assert.equal(await dialog.getByRole(sessionStatus === 401 ? 'link' : 'button', {
        name: control, exact: true,
      }).count(), 1);
      await dialog.getByRole('button', {name: 'Закрыть', exact: true}).click();
      assert.equal(await heart.getAttribute('aria-pressed'), expectedPressed);
      assert.equal(sessionReads - previousReads, sessionStatus === 503 ? 3 : 1);
      assert.deepEqual(mutations, []);
    }
    assert.deepEqual(unexpected, []);
    console.log('Workshop like session ' + sessionStatus + ': expected prompt on both pages; no like mutations');
    await context.close();
  }
} finally {
  await browser.close();
}
