import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {readFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {pathToFileURL} from 'node:url';

const digest = process.env.HW_STAGING_TOKEN_SHA256;
assert.match(digest ?? '', /^[0-9a-f]{64}$/, 'A staging token digest is required');
const port = Number(process.env.PORT || 4179);
assert.ok(Number.isInteger(port) && port > 0 && port <= 65535, 'Invalid staging port');
const localPglite = process.env.HW_LOCAL_PGLITE;
const {PGlite} = await import(localPglite ? pathToFileURL(localPglite).href : '@electric-sql/pglite');
const db = new PGlite();

const user = {id: 4242, telegram_user_id: 4242, display_name: 'HappyWan staging'};
const chargeName = 'nabex_wan3_charge_once';
const refundName = 'nabex_seedance25_refund_once';
const columns = new Set(['id', 'telegram_user_id', 'ref_id', 'reason']);

const migrations = ['tests/sql/nb3_billing_fixture.sql', 'tests/sql/kling45_working_charge_baseline.sql',
  'docs/ATOMIC_REFUND_SOURCE_CANDIDATE.sql', 'docs/KLING45_CHARGE_ALLOWLIST_CANDIDATE.sql',
  'docs/KLING45_REFUND_ALLOWLIST_CANDIDATE.sql'];
for (const file of migrations) {
  await db.exec((await readFile(file, 'utf8')).replaceAll('\r\n', '\n'));
}
await db.query('INSERT INTO public.bot_user_balance (telegram_user_id,balance_tokens,updated_at) VALUES ($1,100,now())', [user.id]);

const ledgerApi = createServer(async (req, res) => {
  try {
    let input = '';
    for await (const chunk of req) input += chunk;
    const body = JSON.parse(input);
    const getBalance = 'SELECT balance_tokens::int AS balance FROM public.bot_user_balance WHERE telegram_user_id=$1';
    let result;
    if (req.url === '/balance') {
      result = (await db.query(getBalance, [user.id])).rows[0];
    } else if (req.url === '/rpc') {
      const {name, params} = body;
      assert.ok([chargeName, refundName].includes(name));
      result = (await db.query(`SELECT public.${name}($1::bigint,$2::int,$3::text,$4::uuid,$5::jsonb,$6::uuid) AS value`,
        [params.p_telegram_user_id, params.p_amount, params.p_reason, params.p_ref_id, params.p_meta, params.p_ledger_id])).rows[0].value;
    } else if (req.url === '/ledger') {
      const where = Object.entries(body.filters ?? {});
      const clauses = where.map(([key], i) => {
        assert.ok(columns.has(key));
        return `${key}=$${i+1}`;
      });
      result = (await db.query('SELECT id,telegram_user_id::int,delta_tokens::int,reason,ref_id,meta,created_at FROM public.bot_balance_ledger WHERE '
        + (clauses.length ? clauses.join(' AND ') : 'TRUE') + ' ORDER BY created_at LIMIT 100', where.map(([,value]) => value))).rows.slice(0, body.limit ?? 100);
    } else if (req.url === '/update-meta') {
      assert.deepEqual(Object.keys(body.filters), ['id']);
      result = (await db.query('UPDATE public.bot_balance_ledger SET meta=$1 WHERE id=$2 RETURNING id', [body.change.meta, body.filters.id])).rows;
    } else {
      throw new Error('Unknown local ledger operation');
    }
    res.writeHead(200, {'Content-Type':'application/json'}).end(JSON.stringify(result));
  } catch (error) {
    console.error('Ledger fixture:', error.message);
    res.writeHead(500, {'Content-Type':'application/json'}).end(JSON.stringify({error:error.message}));
  }
});

ledgerApi.listen(0, '127.0.0.1');
await once(ledgerApi, 'listening');
const runtimeEnv = {
  PATH: process.env.PATH,
  LANG: process.env.LANG || 'C.UTF-8',
  PYTHONDONTWRITEBYTECODE: '1',
  PYTHONUNBUFFERED: '1',
  PYTHONPATH: process.env.PYTHONPATH || process.cwd(),
  HW_LEDGER: `http://127.0.0.1:${ledgerApi.address().port}`,
  HW_STAGING_TOKEN_SHA256: digest,
  HW_PUBLIC_ORIGIN: process.env.RENDER_EXTERNAL_URL || `http://127.0.0.1:${port}`,
  HW_BIND_HOST: process.env.RENDER_EXTERNAL_URL ? '0.0.0.0' : '127.0.0.1',
};
for (const key of ['SYSTEMROOT', 'TEMP', 'TMP', 'HW_REDIS_EXE']) {
  if (process.env[key]) runtimeEnv[key] = process.env[key];
}
const stage = spawn(process.env.HW_PYTHON || 'python', ['staging/happywan/stage.py', String(port)], {
  stdio: 'inherit',
  env: runtimeEnv,
  windowsHide: true,
});
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, () => stage.kill(signal));
}
const [code] = await once(stage, 'exit');
ledgerApi.closeAllConnections();
await new Promise(resolve => ledgerApi.close(resolve));
await db.close();
process.exitCode = code ?? 1;
