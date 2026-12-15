# HappyWan isolated Timeweb staging worker

## Purpose

This runbook describes a separate HappyWan-only staging process. It must not be
started through the production media worker and must not share Production Redis
or Production billing credentials.

## Important host distinction

`nabex-media-downloader-new` is an existing Media Downloader application, not
an AstraBot workspace worker. Installing Redis alone does not turn it into a
HappyWan worker. The HappyWan consumer imports the AstraBot repository modules,
including `app.services.workspace_worker_jobs`, `billing_db`, and
`queue_redis`, and needs the matching Python dependencies and staging
credentials.

If that Timeweb host is ever used, deploy a separate AstraBot checkout/virtual
environment and a separate systemd process. Do not modify the existing
Media Downloader service, its Nginx/Uvicorn configuration, or its environment.

## Required isolation

- Redis must be a dedicated local instance bound only to `127.0.0.1` (or
  `::1`), on a port separate from any existing Redis service.
- Configure Redis persistence for the reliable Streams journal and use
  `noeviction`; do not point `REDIS_URL` to `astrabot-queue` or any other
  Production Redis.
- The process must use the staging Supabase API URL and staging service key.
  The expected hostname must be supplied separately in
  `HAPPYWAN_STAGING_SUPABASE_HOST`; the entrypoint compares it exactly with
  the hostname parsed from `SUPABASE_URL`.
- KIE credentials are required for polling an already accepted task.
  The entrypoint explicitly refuses to start if the code-level
  `HAPPYWAN_GENERATION_ENABLED` flag is ever turned on; new provider tasks
  therefore remain blocked. No paid generation is enabled by this runbook.
- Do not use the shared `worker_workspace_media.py` entrypoint for this
  isolated process: it starts other model consumers. Use only
  `happywan_staging_worker.py`.

## Required environment

Set these only in the separate staging process environment; never copy
Production values:

- `HAPPYWAN_WORKER_ENABLED=true`
- `HAPPYWAN_STAGING_MODE=true`
- `REDIS_URL=redis://:<local-redis-password>@127.0.0.1:<isolated-port>/0`
- `SUPABASE_URL=https://<staging-supabase-host>`
- `HAPPYWAN_STAGING_SUPABASE_HOST=<exact-staging-supabase-host>`
- `HAPPYWAN_STAGING_CONFIRMATION=I_CONFIRM_HAPPYWAN_STAGING_ONLY`
- `SUPABASE_SERVICE_KEY=<staging-service-key>`
- `KIE_API_TOKEN=<KIE-token>`

The entrypoint refuses to start unless both worker/staging flags are enabled,
Redis is loopback-only, the Supabase URL hostname exactly matches the explicitly
declared staging hostname, the staging confirmation is present, and both
Supabase/KIE credentials exist. It does not print secret values.

## Start and rollback

After a separately approved server change, install the full AstraBot
dependencies in a dedicated virtual environment and start only:

```bash
python happywan_staging_worker.py
```

Run it under a separate service manager unit with resource limits and a
dedicated log. Do not change the existing Media Downloader service.

Rollback is limited to stopping/disabling the dedicated HappyWan staging
process and stopping the dedicated local Redis instance. Do not stop or
restart the existing Media Downloader, Production services, or shared Redis.

## Current release boundary

This runbook is preparation only. No package installation, Redis startup,
server file change, environment-variable change, service start, deployment,
Production change, or paid KIE task is authorized by this document.

The current entrypoint can verify the isolated consumer/recovery process. A
real `createTask` smoke generation remains a separate billable action and
requires explicit approval; it is not part of this staging setup.
