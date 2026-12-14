import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const app = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
const landing = await readFile(new URL('../web_workspace_frontend/ambassadors.html', import.meta.url), 'utf8');

test('explicit partner links are not overridden by the saved start page', () => {
  assert.match(
    app,
    /state\.profilePreferences\.loaded\s*&&\s*BOOT_QUERY\.get\('studio'\)\s*!==\s*'partner'/,
    'The partner CTA must open the partner workspace even when the account normally starts on the showcase.'
  );
  assert.match(app, /studio: BOOT_QUERY\.get\('studio'\) === 'partner' \? 'partner'/);
});

test('website payout requests reuse a server idempotency key and block double clicks', () => {
  assert.match(app, /const PARTNER_PAYOUT_REQUEST_KEY = 'astrabot:partnerPayoutIdempotencyKey'/);
  assert.match(app, /function getPartnerPayoutIdempotencyKey\(\)/);
  assert.match(app, /if \(state\.partner\.payoutSending\) return;/);
  assert.match(app, /idempotency_key: idempotencyKey/);
  assert.match(
    app,
    /canPayout && !state\.partner\.payoutSending \? '' : 'disabled'/,
    'The submit control must be disabled while a payout is in flight.'
  );
  assert.match(app, /localStorage\.removeItem\(PARTNER_PAYOUT_REQUEST_KEY\)/);
});

test('public partner page does not promise an unverified fixed commission rate', () => {
  assert.doesNotMatch(landing, /30\s*%|up to 30/i);
  assert.match(landing, /Актуальный процент начисления отображается в личном кабинете/);
  assert.match(landing, /current commission rate is shown in the partner dashboard/i);
  assert.match(landing, /Минимальная сумма вывода/);
});


test('partner refund accounting is visible and payout is blocked while debt remains', () => {
  assert.match(app, /const refundDebt = Math\.max\(0, Number\(stats\.reversal_debt_rub \|\| 0\)\)/);
  assert.match(app, /refundDebt <= 0 && Number\(stats\.available_balance_rub/);
  assert.match(app, /net_commission_amount_rub \?\? item\.commission_amount_rub/);
  assert.match(app, /Задолженность по возвратам/);
  assert.match(app, /reversed_commission_amount_rub/);
  assert.match(app, /−/);
});
