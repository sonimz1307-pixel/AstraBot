# HappyWan on the existing NABEX staging worker

## Purpose

Use the same deployment pattern as Nano Banana 3 and GPT Image 2.6:
reuse the existing NABEX staging Backend, media Worker, and staging Redis.
Do not create a new paid Render Worker or Redis service. A separate local
Timeweb Worker/Redis test was explicitly authorized, but only after a fresh
read-only preflight and only as a fully separate process that leaves the
existing Media Downloader application untouched.

## Intended topology

- Backend: existing Render `nabex-backend-stage`.
- Worker: existing Render `nabex-worker-stage`, whose start command already
  launches `worker_workspace_media.py`.
- Queue: existing Render `nabex-redis-stage`, with HappyWan isolated in its
  own reliable Redis queue named `happywan`.
- Both Workspace and Telegram jobs are consumed by the HappyWan consumer
  started inside the existing `worker_workspace_media.py` process.
- The Production `AstraBot-SiteMedia` Worker and `astrabot-queue` Redis are
  not staging resources and must never be used for HappyWan tests.

## Authorized Timeweb isolated test path

The user explicitly authorized a read-only Timeweb preflight followed, only if
the current resource check is safe, by a separate local Redis instance and a
separate HappyWan worker process. This does **not** authorize changing,
restarting, replacing, or reconfiguring the existing Media Downloader,
Nginx, or Uvicorn application.

The only confirmed candidate host is `nabex-media-downloader-new`
(Timeweb server ID `9769587`). The latest historical inventory reported
1 CPU, 2 GB RAM, 30 GB disk, Python 3.12.3, approximately 1.5 GB RAM and
19 GB disk free, no Docker, no local Redis, the existing
`nabex-media-downloader.service`, and Uvicorn on port 8000. This is a
historical snapshot, not current confirmation.

A read-only preflight script is available at
`scripts/happywan_timeweb_preflight.sh`. It prints host resources, listening
ports, relevant service/process names, Redis/Docker availability, and whether
the dedicated HappyWan paths already exist. It does not read environment
values, install packages, write files, or restart services.

If the fresh preflight is safe, the isolated design is:
- Dedicated checkout/venv under `/opt/nabex-happywan-worker`.
- Dedicated local Redis bound only to `127.0.0.1:6380`, with its own data
  directory and bounded memory.
- Dedicated `happywan-worker.service` running only
  `happywan_staging_worker.py` with concurrency 1.
- The dedicated staging entrypoint starts the consumer with
  `enable_recovery=False` for the first smoke test. This prevents the recovery
  reconciler from settling old staging charges while verifying the isolated
  process/Redis connection. Recovery behavior remains covered by the offline
  CI tests and remains enabled by default in the normal shared Worker.
- Staging-only Supabase credentials and exact staging Supabase hostname.
- No shared ports, Redis data, service units, working directories, or
  environment files with Media Downloader.

Do not proceed if available RAM/disk is insufficient, port 6380 is occupied,
the proposed paths already belong to another application, or the staging
Supabase hostname/credentials cannot be positively identified. Never use
Production Supabase, Production Redis, or the Timeweb production site.

## Fail-closed startup requirements

The existing media worker starts the HappyWan consumer only when all of the
following conditions pass:

- `HAPPYWAN_WORKER_ENABLED=true`
- `HAPPYWAN_STAGING_MODE=true`
- `HAPPYWAN_STAGING_CONFIRMATION=I_CONFIRM_HAPPYWAN_STAGING_ONLY`
- `SUPABASE_URL` has the exact hostname declared in
  `HAPPYWAN_STAGING_SUPABASE_HOST`
- `REDIS_URL` points either to loopback Redis for isolated local tests, or
  its hostname exactly matches `HAPPYWAN_STAGING_REDIS_HOST`
- The known Production Render Redis resource
  `red-d6hlu6tm5p6s73bm7910` is explicitly denied, even if mistakenly added
  to the staging allowlist.
- A staging Supabase service key and KIE credential are present.

The worker does not print secret values. The queue isolation guard also rejects
a HappyWan queue name that overlaps another reserved model queue.

## Required staging environment

The existing staging services already expose the common variable names
`REDIS_URL`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, and `KIE_API_TOKEN`.
Before a staging Worker is ever started, configure these additional variables
on `nabex-worker-stage` only:

- `HAPPYWAN_WORKER_ENABLED=true`
- `HAPPYWAN_STAGING_MODE=true`
- `HAPPYWAN_STAGING_CONFIRMATION=I_CONFIRM_HAPPYWAN_STAGING_ONLY`
- `HAPPYWAN_STAGING_SUPABASE_HOST=<exact hostname from staging SUPABASE_URL>`
- `HAPPYWAN_STAGING_REDIS_HOST=<exact hostname from staging REDIS_URL>`

Do not copy Production URLs or credentials. Do not set these variables on
Production services.

The code-level `HAPPYWAN_GENERATION_ENABLED` flag remains `False`. Workspace
and Telegram generation gates remain closed before billing or enqueue, and
the provider adapter refuses new KIE submissions. This worker can only be
used for no-spend queue/recovery verification; it must not submit a new KIE
task.

## Current cost boundary

The existing `nabex-backend-stage`, `nabex-worker-stage`, and
`nabex-redis-stage` resources are Render Starter services and are suspended.
Resuming them incurs compute charges; leave them suspended.

The Timeweb isolated path is the only currently authorized live-worker
candidate under the no-new-Render-cost constraint. The fresh read-only
preflight must pass before any installation. The existing Timeweb Media
Downloader service must remain operational and unchanged. If preflight fails,
stop and retain GitHub Actions ephemeral Redis + mocked KIE as the verified
no-cost end-to-end test.

## Timeweb host progress — 2026-12-15

The user's Timeweb console screenshots confirm the following work has already
been completed on the isolated candidate host:

- Redis 7.0.15 was installed separately from the system Redis package.
- The dedicated `redis-happywan.service` is active on loopback TCP port 6380.
- The dedicated `nabex-happywan` service account exists.
- The HappyWan branch was cloned to `/opt/nabex-happywan-worker`; Python 3.12.3,
  its virtual environment, dependencies, and worker imports were verified.
- The staging Supabase endpoint `https://storage.nabex.ru` was resolved and
  authenticated with a staging service key (HTTP 200). The key was not saved
  in the shell environment.
- The installer `scripts/install_happywan_timeweb_worker.sh` was subsequently
  executed successfully and printed `HAPPYWAN_TIMEWEB_WORKER_SETUP_COMPLETE`.
- The dedicated `/etc/nabex-happywan-worker.env` and
  `/etc/systemd/system/happywan-worker.service` now exist. The environment
  file is root-only (mode 600); secret values were not printed or shared.
- `happywan-worker.service` is active and enabled at boot, runs as the
  dedicated `nabex-happywan` user, and its startup log reports
  `happywan reliable slot=1 queue=happywan`.
- `redis-happywan.service` is active, authenticated Redis responds with
  `PONG`, listens only on `127.0.0.1:6380`, and its dedicated DB0 had one
  queue metadata key after startup. The HappyWan stream was empty and its
  consumer group had no pending entries during the read-only queue check.
- The worker log explicitly reports that the recovery loop is disabled for
  this first isolated staging smoke test. This is intentional; do not enable
  the recovery reconciler for this idle check.
- The final host check confirmed the expected branch and commit
  `8413233334195d9bf4619e21d0fc69d5600e9720`, with
  `happywan-worker.service`, `redis-happywan.service`,
  `nabex-media-downloader.service`, and `nginx.service` all active.
- The installer performed read-only authentication checks only:
  staging Supabase HTTP 200 and KIE credit endpoint HTTP 200 / API code 200.
  `HAPPYWAN_GENERATION_ENABLED=False`, `KIE_CREATE_TASK=NOT_CALLED`, and
  `PAID_GENERATIONS=0`.

**Important: the Timeweb installer is complete. Do not run it again and do
not recreate or overwrite its environment file or systemd unit.** The current
Timeweb worker is an isolated idle staging consumer; it does not prove a live
Workspace/Telegram-to-provider generation, because provider submissions
remain disabled.


- Rechecks the branch, service user, venv, Media Downloader/Nginx status,
  dedicated Redis bind/authentication, and empty Redis DB.
- Requests the staging Supabase service key and KIE API token through hidden
  terminal input; it never prints either value or sends them to ChatGPT.
- Performs only read-only authentication checks against the staging Supabase
  REST root and KIE `GET /api/v1/chat/credit`.
- Writes a root-only environment file and a separate
  `happywan-worker.service`, then starts only that worker.
- Keeps `HAPPYWAN_GENERATION_ENABLED=False`, skips the recovery reconciler
  for the first idle smoke test, and never calls KIE `createTask`.

The installer refuses to overwrite an existing environment file or systemd
unit. If it stops or reports an existing file, do not rerun it; inspect the
reported state first. Never send secrets in chat.

## Start and rollback

For the authorized Timeweb test, run the read-only preflight first. Only after
reviewing its output may the separate Redis and HappyWan systemd unit be
installed. The worker must use `happywan_staging_worker.py`, never the shared
Media Downloader process. To roll back, stop and disable only
`happywan-worker.service` and the dedicated Redis instance; do not stop or
restart `nabex-media-downloader.service`, Nginx, Uvicorn, Production
services, or Production Redis.

## Release boundary

This runbook is preparation only. It does not authorize resuming paid Render
resources, changing Production, changing `main`, writing to Supabase, enabling
generation, or making a billable KIE `createTask` request. PR #13 remains Draft
until the required checks and explicit release approvals are complete.