// Exercise the actual workspace fetch/checkout functions without a network or DOM.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.join(__dirname, '..');
// Timeweb serves its own frontend. Point this variable at its bundle to exercise its tariff page too.
const siteDir = process.env.NABEX_SITE_FRONTEND_DIR;
const workspaceDir = siteDir || path.join(root, 'web_workspace_frontend');
const source = fs.readFileSync(path.join(workspaceDir, 'app.js'), 'utf8');

function extract(name, next) {
  const start = source.indexOf(`async function ${name}(`);
  const end = source.indexOf(next, start);
  assert.ok(start >= 0 && end > start, `Function not found: ${name}`);
  return source.slice(start, end);
}
function response(status, data) {
  return { status, ok: status < 300, text: async () => JSON.stringify(data), json: async () => data };
}
function setup(fetch, initialStorage = new Map([['pending_topup', '10']])) {
  const state = { storage: new Map(initialStorage), clears: 0, bootClears: 0, saved: [] };
  const location = { href: 'https://example.invalid/account?auth=login&topup=10&ref=keep#workspace' };
  const context = {
    Headers, URL, fetch, crypto: { randomUUID: () => '123e4567-e89b-42d3-a456-426614174000' }, window: { location }, BOOT_QUERY: new URL(location.href).searchParams,
    history: { replaceState(_state, _title, value) { location.href = new URL(value, location.href).href; state.bootClears++; } },
    getApiBaseUrl: () => 'https://api.example.invalid', shouldUseLegacyMigrationAuth: () => false,
    isLegalConsentRequiredError: () => false, requireAuth: () => true,
    PENDING_TOPUP_KEY: 'pending_topup', PENDING_TOPUP_RETURN_KEY: 'pending_return', PENDING_TOPUP_IDEMPOTENCY_KEY: 'astrabot:pendingTopupIdempotency',
    localStorage: { getItem: key => state.storage.has(key) ? state.storage.get(key) : null, setItem: (key, value) => state.storage.set(key, String(value)), removeItem: key => { state.storage.delete(key); if (key === 'pending_topup') state.clears++; } },
    safeStorageGet: (key, fallback) => state.storage.has(key) ? state.storage.get(key) : fallback,
    safeStorageRemove: key => { state.storage.delete(key); if (key === 'pending_topup') state.clears++; },
    safeJsonParse: (value, fallback) => { try { return JSON.parse(value); } catch { return fallback; } },
    safeStorageSet: (key, value) => { state.saved.push([key, value]); state.storage.set(key, String(value)); return true; }, PENDING_YOOKASSA_PAYMENT_KEY: 'pending_payment',
    LEGACY_PENDING_PAYMENT_KEY: 'legacy_pending_payment', yookassaReconcileInFlight: false,
    loadBalance: async () => {}, loadBalanceHistory: async () => {}, loadMe: async () => {}, render() {},
    runtime: { pendingTopupInFlight: false, topupCreationInFlight: false }, state: { authToken: 'offline', me: { id: 42 } }, toast() {},
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(root, 'static/nabex-payments.js'), 'utf8'), context);
  vm.runInContext(extract('apiFetch', 'function readPendingTopupTokens'), context);
  vm.runInContext(source.slice(source.indexOf('function readPendingTopupTokens('), source.indexOf('async function startWorkspaceTopup(')), context);
  vm.runInContext(extract('startWorkspaceTopup', 'async function resumePendingTopup'), context);
  vm.runInContext(extract('resumePendingTopup', 'function pushRun'), context);
  return { context, state };
}

const { createHash } = require('node:crypto');
async function checkTariffs() {
  const tariffs = fs.readFileSync(path.join(siteDir, 'tariffs.html'), 'utf8');
  const helper = fs.readFileSync(path.join(siteDir, 'nabex-payments.js'), 'utf8');
  const digest = createHash('sha256').update(helper).digest('base64');
  assert.ok(tariffs.includes('integrity="sha256-' + digest + '"'));

  function tariffFunction(name, next) {
    const start = tariffs.indexOf('async function ' + name + '(');
    const end = tariffs.indexOf(next, start);
    assert.ok(start >= 0 && end > start);
    return tariffs.slice(start, end);
  }
  for (const [fn, arg, route] of [['createTopup', 5, '/topup/create'], ['createSubscription', 'spark', '/subscription/create']]) {
    for (const scenario of ['available', 'unavailable', 'login']) {
      const posts = [];
      const alerts = [];
      const redirects = [];
      const context = {
        API_BASE: '', window: { location: { href: 'https://nabex.ru/tariffs.html' } },
        setButtonBusy() {}, loadCurrentSubscription() {}, alert: msg => alerts.push(msg),
        redirectToWorkspaceAuth: tokens => redirects.push(tokens),
        fetchWithCookieThenLegacy: async (url, options) => {
          if (url.endsWith('/methods')) {
            if (scenario === 'login') return response(401, {});
            const ids = scenario === 'available' ? ['legacy', 'tbank'] : ['legacy'];
            return response(200, { ok: true, methods: ids.map(id => ({ id })), default: 'legacy' });
          }
          assert.ok(url.endsWith(route));
          posts.push(JSON.parse(options.body));
          return response(200, { confirmation_url: 'https://pay.tbank.ru/unit', payment_id: 'tb-unit' });
        }
      };
      vm.createContext(context);
      vm.runInContext(helper, context);
      vm.runInContext(tariffFunction('choosePaymentMethod', 'async function reconcilePendingYookassaPayment'), context);
      vm.runInContext(tariffFunction('createSubscription', 'function setActiveTab'), context);
      await context[fn](arg);
      if (scenario === 'available') {
        assert.equal(posts.length, 1);
        assert.equal(posts[0].payment_account, 'tbank');
        assert.equal(posts[0].tokens ?? posts[0].plan_code, arg);
        assert.equal(context.window.location.href, 'https://pay.tbank.ru/unit');
      } else {
        assert.equal(posts.length, 0);
        if (scenario === 'login') assert.deepEqual(redirects, [fn === 'createTopup' ? arg : undefined]);
        else assert.match(alerts[0], /Т-Банк/);
      }
    }
  }
}

(async () => {
  let checks = 0;
  if (siteDir) {
    await checkTariffs();
    checks += 6;
  }
  for (const status of [401, 403, 404, 429, 503]) {
    let posts = 0;
    const { context } = setup(async (url, options) => {
      if (options.method === 'POST') posts++;
      return response(status, { detail: 'Unavailable' });
    });
    await assert.rejects(() => context.startWorkspaceTopup(10), error => error.status === status);
    assert.equal(posts, 0);
    checks++;
  }

  const canceled = setup(async () => { throw new Error('Canceled checkout must not send a request'); });
  canceled.context.window.NabexPayments = { choose: async () => null };
  assert.equal(await canceled.context.resumePendingTopup(), false);
  assert.equal(canceled.context.readPendingTopupTokens(), 0);
  assert.equal(canceled.state.storage.has('pending_topup'), false);
  assert.equal(canceled.context.window.location.href, 'https://example.invalid/account?ref=keep#workspace');
  assert.equal(canceled.state.clears, 1);
  assert.equal(canceled.state.bootClears, 1);
  assert.equal(canceled.context.runtime.pendingTopupInFlight, false);
  assert.equal(await canceled.context.resumePendingTopup(), false);
  assert.equal(canceled.state.clears, 1);
  checks++;

  for (const ids of [['tbank'], ['legacy', 'tbank']]) {
    const selectedRequests = [];
    const newBackend = setup(async (url, options) => {
      selectedRequests.push({ url, options });
      return url.endsWith('/methods') ? response(200, { ok: true, methods: ids.map(id => ({ id })), default: ids[0] })
        : response(200, { ok: true, payment_id: 'new-payment', confirmation_url: 'https://checkout.example.invalid/new' });
    });
    assert.equal(await newBackend.context.resumePendingTopup(), true);
    assert.equal(JSON.parse(selectedRequests[1].options.body).payment_account, 'tbank');
    assert.deepEqual(newBackend.state.saved, [['pending_payment', 'new-payment']]);
    checks++;
  }
  let releaseMethods;
  let requests = 0;
  const concurrent = setup(async (url) => {
    requests++;
    if (url.endsWith('/methods')) {
      await new Promise(resolve => { releaseMethods = resolve; });
      return response(200, { ok: true, methods: [{ id: 'tbank' }] });
    }
    return response(200, { ok: true, payment_id: 'tb-unit', confirmation_url: 'https://checkout.example.invalid/new' });
  });
  const first = concurrent.context.startWorkspaceTopup(10, { redirect: false });
  assert.equal(await concurrent.context.startWorkspaceTopup(10, { redirect: false }), null);
  releaseMethods();
  assert.equal((await first).payment_id, 'tb-unit');
  assert.equal(requests, 2);
  checks++;

  const returned = setup(async (url, options) => {
    assert.ok(url.endsWith('/payment/reconcile/tb-unit'));
    assert.equal(options.method, 'POST');
    return response(200, { ok: true, status: 'applied', tokens: 10 });
  }, new Map([['legacy_pending_payment', 'tb-unit']]));
  assert.equal(await returned.context.checkPendingYookassaPayment(), true);
  assert.equal(returned.state.storage.has('legacy_pending_payment'), false);
  checks++;
  console.log(`Workspace payment integration: ${checks} offline checks passed`);
})().catch(error => { console.error(error); process.exitCode = 1; });
