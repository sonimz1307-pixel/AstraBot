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
- Post-install read-only health verification on Dec 15 at 15:54 UTC confirmed
  `happywan-worker.service`, `redis-happywan.service`, Media Downloader,
  and Nginx active; Worker enabled at boot, zero restarts, exit code 0; Redis
  PING returned PONG; no Worker errors or Tracebacks were reported.
- Redis memory snapshot: 418.59 KB of its configured 128 MB limit, with
  `noeviction`, AOF enabled, and localhost binding.
- The latest recorded full host-capacity figures are from before installation:
  1 CPU, about 1.5 GB available RAM, 19 GB free disk, load average
  0.02/0.01/0.00, 395 MB RAM used, and no swap use. Media Downloader used
  about 54 MB and had 2 tasks at that time. These are a baseline, not a
  post-install capacity measurement.
- A post-install health check was completed, but it did not record updated
  host-wide free RAM/disk/load or per-service memory consumption. Capture
  only those current resource figures before adding any further process.
- Staging Supabase read-only authentication returned HTTP 200; KIE credit
  endpoint read-only authentication returned HTTP 200 / API code 200.
- `HAPPYWAN_GENERATION_ENABLED=False`,
  `KIE_CREATE_TASK=NOT_CALLED`, and `PAID_GENERATIONS=0`.

**The Timeweb installer is complete. Do not run it again and do not recreate
or overwrite its environment file or systemd unit.** The later documentation
commit changed no Worker code, so the running service does not need a code
restart for that documentation-only change.

## CI verification

Latest verified code head:
`79f10c50892867ba3fe0c2269aee59126fbcd59a`.

- HappyWan offline contract workflow, run `49595121868`: SUCCESS — 93
  HappyWan tests and 12 model-surface parity tests.
- NABEX analytics verification workflow, run `49595121867`: SUCCESS —
  474 analytics tests and the 7-test Workspace API → ephemeral Redis →
  HappyWan Worker → fake KIE pipeline, including the Telegram worker path.
- The latest tests include a real ephemeral Redis test for the dedicated
  HappyWan client and a guard test proving an invalid staging Redis is
  rejected before Telegram billing or enqueue.
- CI uses ephemeral Redis/PostgreSQL and mocked KIE for generation-path tests.
  The separate KIE credential check is read-only; no `createTask` is called.

The code head above is in the Draft PR branch only. It has not been deployed
to Production or to the isolated Timeweb Worker.

## What is not yet verified

The Timeweb Worker is an isolated idle staging consumer. It is not connected
to a staging Workspace API or staging Telegram webhook. The existing Render
staging Backend, Worker, and Redis are suspended Starter resources; resuming
them incurs charges, so leave them suspended.

### Exact API-to-Worker network boundary

The Workspace API and Telegram bot enqueue HappyWan jobs through
`queue_redis.get_redis()`. The feature branch now supports the dedicated
`HAPPYWAN_REDIS_URL` connection for the `happywan` queue only; all other
model queues continue to use the existing global `REDIS_URL`. If
`HAPPYWAN_REDIS_URL` is unset, HappyWan falls back to `REDIS_URL`, preserving
the current deployment behavior.

When `HAPPYWAN_STAGING_MODE=true`, the HappyWan queue client fails closed
unless `HAPPYWAN_STAGING_CONFIRMATION=I_CONFIRM_HAPPYWAN_STAGING_ONLY` and
the effective HappyWan Redis URL points to loopback or exactly matches
`HAPPYWAN_STAGING_REDIS_HOST`. The known Production Redis host is rejected.
Workspace API and Telegram both run this check before billing, and the queue
client repeats the guard before connecting. The tests verify that other model
queues stay on `REDIS_URL`.

The isolated Timeweb Worker runs as its own process and currently uses its
own `REDIS_URL`, set to authenticated loopback Redis at `127.0.0.1:6380`.
Its installed checkout remains at commit
`8413233334195d9bf4619e21d0fc69d5600e9720`; the newer feature-branch
Redis-client changes have **not** been deployed to that host. No Timeweb
environment file or systemd unit was changed by these code commits.

A Render-hosted API cannot reach a Redis listener bound to Timeweb loopback.
The current Render staging API/Worker/Redis are suspended. Production NABEX
Workspace is served from Timeweb `nabex-site-new`, whose `/api/` requests
proxy to the Render Production AstraBot API on `main`; the ordinary
Telegram Workers also run from Production `main`. Do not use either
Production path for staging tests.

The remaining architecture work is a separate staging-only API/Telegram
producer path that can reach the private Timeweb queue through an explicitly
approved secure network route. A local staging API process on Timeweb could
share loopback Redis, but it would be an additional service and would not by
itself prove a real Workspace/Telegram request. A full live channel test also
needs a staging Workspace route and a separate staging Telegram bot/webhook.
No such end-to-end staging ingress/bot is currently documented or active.

The pre-install capacity check and post-install service-health check are
already documented above; do not repeat the installer, Redis setup, billing
migration, or the full preflight. Before adding an API process, obtain one
targeted read-only post-install snapshot of current host free RAM/disk/load
and per-service resource usage. Any API, tunnel, DNS, or Telegram staging
setup must remain within the existing host and receive explicit approval
before it is implemented. Do not expose Redis publicly, change the existing
Media Downloader/Nginx routing, repoint any Production service, or assume
additional components are authorized.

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
