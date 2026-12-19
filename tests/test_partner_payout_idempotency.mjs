import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const source = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
const helperStart = source.indexOf('function partnerPayoutIdempotencyStorageKey()');
const submitStart = source.indexOf('async function submitPartnerPayout()');
const submitEnd = source.indexOf('\nasync function loadVoices()', submitStart);
assert.ok(helperStart >= 0 && submitStart > helperStart && submitEnd > submitStart,
  'partner payout idempotency helpers and submit flow must exist');

const helpers = source.slice(helperStart, submitStart);
const submit = source.slice(submitStart, submitEnd);
assert.match(helpers, /PARTNER_PAYOUT_IDEMPOTENCY_PREFIX/);
assert.match(helpers, /localStorage\.getItem\(storageKey\)/,
  'the same account must reuse a pending request key after reload');
assert.match(helpers, /localStorage\.setItem\(storageKey, key\)/,
  'the request key must be persisted before the network call');
assert.match(helpers, /state\.me\?\.workspace_user_id/,
  'request keys must be isolated by workspace account');
assert.match(submit, /idempotency_key:\s*idempotencyKey/,
  'the Mini App must pass the key to the existing backend contract');
assert.match(submit, /clearPartnerPayoutIdempotencyKey\(\);[\s\S]*?if \(result\.idempotent_replay\)/,
  'successful and replayed requests must clear the pending key');
assert.match(submit, /if \(Number\(e\?\.status \|\| 0\) >= 400 && Number\(e\?\.status \|\| 0\) < 500\)/,
  'definitive client rejections may clear the key');
const catchStart = submit.indexOf('  } catch (e) {');
assert.ok(catchStart >= 0, 'payout failure handler must exist');
const catchBlock = submit.slice(catchStart);
assert.match(catchBlock, /if \\(Number\\(e\\?\\.status \\|\\| 0\\) >= 400 && Number\\(e\\?\\.status \\|\\| 0\\) < 500\\) \\{\\s*clearPartnerPayoutIdempotencyKey\\(\\);/,
  'only definitive 4xx responses may clear the key');
assert.match(catchBlock, /Number\\(e\\?\\.status \\|\\| 0\\) >= 500 \\|\\| !e\\?\\.status/,
  'ambiguous network and server failures must preserve the key');
assert.match(catchBlock, /защита от дубля сохранена/,
  'the partner must be told to retry the same request after an ambiguous failure');
console.log('Partner payout idempotency regression passed.');
