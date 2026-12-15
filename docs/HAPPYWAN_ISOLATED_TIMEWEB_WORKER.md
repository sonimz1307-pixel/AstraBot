# HappyWan on NABEX staging

## Purpose and release boundary

Integrate HappyWan Standard into both NABEX Workspace and the Telegram bot,
using the same product pattern as Nano Banana 3 and GPT Image 2.6.

The integration is implemented in PR #13 on
`feature/nabex-analytics-happywan`, targeting
`feature/nabex-analytics`. It remains Draft. Do not merge to `main`, deploy
Production, or enable generation without separate explicit approval.

No additional paid Render services or Redis services may be created or resumed.
No paid KIE generation may be submitted. Production Supabase, Production Redis,
the existing Media Downloader, Nginx, and Uvicorn must remain untouched.

## Product integration

- Workspace frontend and API contain the HappyWan Standard flow.
- Telegram WebApp settings and bot handlers contain the same model flows.
- Supported flows: Text → Video, Image → Video, Omni Reference, Video Edit,
  and Video Extend.
- Approved retail tariffs are identical across backend, Workspace, and Telegram:
  480p — 1 token/sec; 720p — 2 tokens/sec; 1080p — 4 tokens/sec.
- HappyWan uses its own reliable Redis queue named `happywan`.
- Atomic billing, idempotency, taskId persistence, recovery, and refund paths
  are implemented and covered by automated tests.
- Generation is deliberately hard-disabled in the provider, Workspace API,
  Telegram handler, and Workspace frontend preview. The UI may show settings
  and tariff information, but cannot submit a generation.

## Staging billing — already completed

The HappyWan atomic billing extension was successfully applied on the
Timeweb staging Supabase host `nabex-supabase-stage` (server ID `8346291`).
The recorded successful result was:

`HAPPYWAN_STAGING_ATOMIC_BILLING_OK`

The staging check covered the atomic charge/refund contract, restricted
execution privileges (`service_role` only), and rollback-only test charge and
refund operations. Production was not changed.

**Do not rerun the SQL migration or repeat the billing test.** The script
`scripts/check_happywan_billing_staging_readonly.sh` is read-only and exists
for a future drift investigation only; there is no current reason to repeat
that check.

## Timeweb isolated Worker — completed

The user authorized a separate local Redis instance and separate HappyWan
Worker on `nabex-media-downloader-new` (Timeweb server ID `9769587`). This
authorization did not include changes to the existing Media Downloader,
Nginx, Uvicorn, Production, or Supabase Production.

The Timeweb console checks and final screenshot confirm:

- Dedicated Redis 7.0.15 is running as `redis-happywan.service`, bound only
  to `127.0.0.1:6380`, authenticated, with a separate data directory,
  bounded memory, AOF, and `noeviction`.
- Dedicated service account `nabex-happywan` exists.
- Checkout is at `/opt/nabex-happywan-worker`, on
  `feature/nabex-analytics-happywan`, commit
  `8413233334195d9bf4619e21d0fc69d5600e9720`.
- Python 3.12.3, the virtual environment, dependencies, and worker imports
  were verified.
- The root-only environment file
  `/etc/nabex-happywan-worker.env` and separate systemd unit
  `/etc/systemd/system/happywan-worker.service` were created by the installer.
  The environment file is mode 600; secret values were not printed or shared.
- `happywan-worker.service` is active and enabled at boot, running as the
  dedicated service user with concurrency 1.
- `redis-happywan.service`, `happywan-worker.service`,
  `nabex-media-downloader.service`, and `nginx.service` were all active in
  the final check.
- Authenticated Redis `PING` returned `PONG`; the isolated stream was empty
  and its consumer group had no pending entries during the read-only check.
- Worker logs report `happywan reliable slot=1 queue=happywan` and confirm
  that the recovery loop is disabled for this first idle smoke test.
- Staging Supabase read-only authentication returned HTTP 200; KIE credit
  endpoint read-only authentication returned HTTP 200 / API code 200.
- `HAPPYWAN_GENERATION_ENABLED=False`,
  `KIE_CREATE_TASK=NOT_CALLED`, and `PAID_GENERATIONS=0`.

**The Timeweb installer is complete. Do not run it again and do not recreate
or overwrite its environment file or systemd unit.** The later documentation
commit changed no Worker code, so the running service does not need a code
restart for that documentation-only change.

## CI verification

Latest code-bearing commit:
`8413233334195d9bf4619e21d0fc69d5600e9720`.

The successful CI runs below were attached to the subsequent documentation-only
commit `fa6c4202d9e434e5e9a1ba43d62def9e3401b6a9`; the application code in that
commit was identical to `8413233`.

- HappyWan offline contract workflow: SUCCESS — 82 HappyWan tests and 12
  model-surface parity tests.
- NABEX analytics verification workflow: SUCCESS — includes the 7-test
  Workspace → ephemeral Redis → HappyWan Worker → fake KIE pipeline and
  Telegram worker path.
- The only later commits on this branch update this runbook; no application
  code changed after the successful code verification.
- CI uses ephemeral Redis and mocked KIE for generation-path tests. The
  separate KIE authentication check is read-only; no `createTask` is called.

## What is not yet verified

The Timeweb Worker is an isolated idle staging consumer. It is not connected
to a staging Workspace API or staging Telegram webhook. The existing Render
staging Backend, Worker, and Redis are suspended Starter resources; resuming
them incurs charges, so leave them suspended.

### Exact API-to-Worker network boundary

The Workspace API and Telegram bot enqueue HappyWan jobs through
`queue_redis.get_redis()`, which currently obtains its Redis connection from
the process-level `REDIS_URL`. That same global client is used by other model
queues. Replacing `REDIS_URL` with the isolated HappyWan Redis would therefore
redirect unrelated model queues as well; do not do this.

The isolated Timeweb Worker runs as its own process and uses its own
`REDIS_URL`, set to authenticated loopback Redis at `127.0.0.1:6380`.
A Render-hosted API cannot reach a Redis listener bound to Timeweb loopback.
The current Render staging API/Worker/Redis are suspended. Production NABEX
Workspace is served from Timeweb `nabex-site-new`, whose `/api/` requests
proxy to the Render Production AstraBot API on `main`; the ordinary
Telegram Workers also run from Production `main`. Do not use either
Production path for staging tests.

The safe architecture needs a HappyWan-specific Redis connection isolated
from the global client, and a separate staging-only API/Telegram producer
path that can reach the private Timeweb queue through an explicitly approved
secure network route. A local staging API process on Timeweb could share
loopback Redis, but it would be an additional service and would not by itself
prove a real Workspace/Telegram request. A full live channel test also needs
a staging Workspace route and a separate staging Telegram bot/webhook.
No such end-to-end staging ingress/bot is currently documented or active.

A fresh read-only resource check on the small shared Timeweb host and explicit
approval for any additional API, tunnel, DNS, or Telegram staging setup are
required before implementing that deployment. Do not expose Redis publicly,
change the existing Media Downloader/Nginx routing, repoint any Production
service, or assume these additional components are authorized.

Therefore the current evidence proves code-level Workspace/Telegram
integration, mocked end-to-end paths, atomic staging billing readiness, and
the isolated Timeweb Worker startup. It does **not** prove a live
Workspace/Telegram request flowing through that Timeweb Worker to KIE.

A live provider task would be billable and remains prohibited. Do not enable
`HAPPYWAN_GENERATION_ENABLED`, remove the frontend preview lock, submit a KIE
`createTask`, or point Production services at the isolated Redis.

## Rollback

If the isolated test Worker must be stopped, stop and disable only
`happywan-worker.service` and the dedicated `redis-happywan.service`.
Do not stop or restart `nabex-media-downloader.service`, Nginx, Uvicorn,
Production services, or Production Redis.
