# HappyWan on the existing NABEX staging worker

## Purpose

Use the same deployment pattern as Nano Banana 3 and GPT Image 2.6:
reuse the existing NABEX staging Backend, media Worker, and staging Redis.
Do not create a new persistent Worker or Redis service, and do not repurpose
the Timeweb Media Downloader host.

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

The Timeweb host `nabex-media-downloader-new` is a separate Nginx/Uvicorn
Media Downloader application. It is not part of this deployment path and must
remain untouched.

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
`nabex-redis-stage` resources are Render Starter services and are currently
suspended. Resuming them incurs compute charges. Under the no-additional-cost
constraint, leave them suspended and use the GitHub Actions ephemeral Redis
container and mocked KIE tests for now.

A live Render staging Worker check requires a separate explicit decision to
resume the existing paid staging resources. Do not create a replacement
service, do not use Production Redis, and do not deploy this branch to the
Production `AstraBot-SiteMedia` Worker.

## Start and rollback

After a separately approved staging resume/deploy, the existing service start
command runs `worker_workspace_media.py`; its startup guard will launch only
the dedicated HappyWan consumer when the staging allowlist passes.

To disable HappyWan on staging, set `HAPPYWAN_WORKER_ENABLED=false` and
redeploy only the staging Worker. Do not stop or restart Production services,
the Timeweb Media Downloader, or Production Redis.

## Release boundary

This runbook is preparation only. It does not authorize resuming paid Render
resources, changing Production, changing `main`, writing to Supabase, enabling
generation, or making a billable KIE `createTask` request. PR #13 remains Draft
until the required checks and explicit release approvals are complete.
