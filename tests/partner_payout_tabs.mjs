import assert from 'node:assert/strict';

// Only the payout form handler is exercised. No external traffic or payment API.
export async function checkPartnerPayoutTabs(browser, source) {
  const start = source.indexOf('async function submitPartnerPayout(');
  const end = source.indexOf('async function loadVoices(', start);
  assert.ok(start >= 0 && end > start);
  const context = await browser.newContext();
  try {
    const form = ['Amount', 'Card', 'Name', 'Comment'].map(field =>
      '<input id="partnerPayout' + field + '" value="0000000000001234">').join('');
    await context.route('**/*', route => route.fulfill({ contentType: 'text/html', body: form }));
    await context.addInitScript(() => {
      window.state = { authToken: 'test', partner: {} };
      window.requireAuth = window.partnerCashAllowed = () => true;
      window.partnerDashboard = () => ({ profile: { user_id: 41 } });
      window.render = window.loadPartnerDashboard = () => {};
      window.notices = [];
      window.toast = type => notices.push(type);
      window.apiFetch = async (url, options) => {
        window.key = JSON.parse(options.body).idempotency_key;
        return new Promise((resolve, reject) => {
          window.timeoutRequest = () => reject(Error('timeout'));
          window.finishRequest = () => resolve({ json: async () => ({
            ok: true, payout_id: 'a', created: false, idempotent_replay: true,
            payout: { id: 'a', amount_rub: 1234, status: 'pending' }
          }) });
        });
      };
    });
    await context.addInitScript({ content: source.slice(start, end) + '\nwindow.submitPartnerPayout = submitPartnerPayout;' });
    const first = await context.newPage();
    const second = await context.newPage();
    for (const page of [first, second]) await page.goto('http://localhost:8109/test');
    await first.evaluate(() => { window.done = submitPartnerPayout(); });
    await first.waitForFunction(() => window.key);
    const key = await first.evaluate(() => window.key);
    await second.evaluate(() => submitPartnerPayout());
    assert.deepEqual(await second.evaluate(() => [window.key, ...notices]), [undefined, 'info']);
    await first.evaluate(() => { timeoutRequest(); return done; });
    await second.reload();
    await second.evaluate(() => { window.done = submitPartnerPayout(); });
    await second.waitForFunction(() => window.key);
    assert.equal(await second.evaluate(() => window.key), key);
    await second.evaluate(() => { finishRequest(); return done; });
    assert.deepEqual(await second.evaluate(() => [localStorage.length, ...notices]), [0, 'info']);
    console.log('PASS Chromium two tabs, timeout, reload, confirmed replay, cleanup');
  } finally {
    await context.close();
  }
}
