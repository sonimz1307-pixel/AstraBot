# Nano Banana 3 integration status

Last reviewed: 2026-12-12

## Branch and checks

- Working branch: `feature/nabex-nano-banana-3`
- The operator applied the charge RPC update in Supabase Studio. Application changes remain on the feature branch.
- Last implementation changes: live request UUID and retry handling, plus frontend regression tests (`8f0efe96e8de123050de46dacaac3244cf62de5c`). Read branch HEAD from GitHub rather than maintaining a self-referential commit count.
- Latest verified adapter CI: 88 Nano Banana 3 Python tests, 28 GPT Image 2.6 Python tests, and 21 frontend Node tests passed.
- Adapter CI: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49009678630
- Isolated billing, Redis recovery and browser preview CI: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49009638197

## Implemented

- KIE adapter for `nano-banana-3` text-to-image and image-to-image.
- Up to 14 reference images, 1K/2K/4K/8K, all 14 documented aspect ratios plus `auto`, transparent/opaque/automatic background, PNG/JPEG/WebP output.
- Existing AstraBot-SiteImage Worker and isolated Redis reliable queue.
- Task ID persistence and recovery; no duplicate KIE createTask after an ambiguous submission.
- Atomic/idempotent NB3 refund adapter on the existing generic refund RPC. It checks the original debit's user, amount, provider, model, resolution and request fingerprint; validates the positive refund ledger row; and reconciles a lost RPC response without a second credit. The existing worker's NB3 failure-settlement path uses this adapter. Before provider submission, the worker now also verifies the selected model and resolution against the debit metadata.
- Server-side tariff quote and request fingerprinting.
- Read-only capture of KIE `creditsConsumed` into durable Redis evidence at `astrabot:nb3:provider_usage:<generation_id>`.
- Append-only analytics ingestion adapter using existing staging SQL functions from migrations 005, 006 and 014. The canonical allowlisted collector route is implemented separately on `feature/nabex-analytics` at commit `2aa55f7d08c65935f63cc0f1de9886ed5b415012`; its CI passed 472 analytics tests. It reads exactly the NB3 submission and usage keys, verifies the billing owner and original debit, then stores provider-native `kie_credit` usage. Migration 016 adds an aggregate-only USD list-rate estimate at $0.005 per credit (snapshot 2026-12-12), while clearly excluding top-up bonuses and actual booked cash cost. No RUB conversion is claimed.
- Backend submission route, existing Worker dispatch, and live frontend request path are wired in the feature branch. The live UI is hidden unless the backend returns an explicit enabled flag and a complete server-side tariff.
- Preview mode remains a separate validation-only path; it does not call KIE, billing, or the generation route.
- The existing Render preview pair remains live on the feature branch with auto-deploy disabled. The separate `nabex-backend-stage` and `nabex-worker-stage` services are suspended on `main`; neither was resumed, changed, or deployed. The production `AstraBot-SiteImage` worker remains on `main` and was not changed.
- The API and Worker share a dual opt-in feature gate: `NABEX_NB3_GENERATION_ENABLED=1` and `NABEX_NB3_WORKER_ENABLED=1`. The Worker additionally requires KIE credentials, Redis, and Supabase service-role configuration. The staging kill switch overrides both. Neither activation flag has been enabled in Render.
- Live frontend now passes the mandatory request UUID and preserves it in browser storage for identical unconfirmed requests; it stores only a digest and UUID, not raw prompts or files. It does not change deployed configuration.
- KIE's current list price is 4/6/9/18 provider credits for 1K/2K/4K/8K respectively. Customer-facing release tariffs agreed in conversation: 2/3/5/9 NABEX tokens, respectively. They must be explicitly configured via `NABEX_NB3_TOKENS_*`; preview prices are synthetic and do not activate the live tariff.

## Hard safety gates

1. `_nb3_generation_enabled()` is false unless both API and Worker opt-in flags are explicitly set. `NABEX_STAGING_GENERATION_DISABLED` always overrides them. The Worker uses the same dual gate and returns without opening Redis or dequeuing by default.
2. `CHARGE_RPC_CONTRACT_VERIFIED` is true for the audited contract. A false flag still blocks submission before any side effects. Keep the public route and worker disabled pending separate approval.
3. No real KIE request, customer debit, refund, or paid generation has been run. Both activation flags remain unset; the queue consumer is independently default-off.
4. The analytics adapter is prepared but not scheduled or live-wired.

## Billing contract review

- SQL Editor export 533 originally allowed only Wan and Seedance. After the operator applied docs/NANO_BANANA_3_CHARGE_CANDIDATE.sql, export 533 (1) matched the tested charge definition (normalized MD5 e6b2609ea28e3c76b378301c085c1b26). The refund definition matched the previous export. Both functions denied EXECUTE to anon and authenticated and allowed service_role.
- The application must verify the original debit before invoking the generic refund RPC. The RPC itself does not verify the debit.
- Disposable PostgreSQL tests cover repeated installation, retries, rollback, legacy recovery markers and eight concurrent sessions per operation. The exported SQL verifies the database definition, not an end-to-end live transaction.

## Analytics staging boundary

- Migration 014 and 016 were applied and verified on the existing synthetic Render PostgreSQL database on 2026-12-12 at 18:33:32 UTC. Bootstrap deploy `dep-dcep6k6q1p3s73f9as1g` logged: "014=applied; 016=applied; 015=not applied; untouched. Privilege audit and aggregate reader checks passed." Bootstrap service was suspended again.
- Analytics CI #1173 passed 474 tests, including the atomic and repeatable 013 to 014/016 upgrade: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49010271657.
- Analytics MCP staging deployment `dep-dcep7eqfngtc73dqt570` (commit `ae9d4c7002fbbbcc53fcd54299231ec9b9c000d3`) is live; startup and health HTTP 200 confirmed. The connected MCP tool call still requested authorization, so remote authenticated metric retrieval is not verified.
- External database IP allowlist remains empty. No Supabase migration was performed in this upgrade. No live collector or real provider usage is claimed. Do not repeat completed migrations or disposable Redis-to-PostgreSQL tests as a publication prerequisite.

## Known follow-up work

- COMPLETED in disposable CI: Redis-to-PostgreSQL collector round-trip, separate ledger-reader and evidence-writer roles, owner rejection, idempotent replay, native credits and list-rate aggregate. Test `test_nb3_redis_to_postgres_replay_and_owner` passed on analytics commit `a60d2191fa1085f95a2dd6258b8acdac28c61132`: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49000990495. Do not repeat this implementation merely because hosted staging still needs migration verification.
- COMPLETED: hosted staging migration 014/016, privilege audit, aggregate access, and MCP startup. Do not rerun without evidence of schema drift.
- Add optional KIE video-reference and mask-edit inputs, then separately consider the Layer Decomposition, Upscale, and Segment task models.
- Live analytics collector scheduling and authenticated MCP access remain separate follow-up work. Do not treat them as evidence of actual production usage.
- A real KIE generation, customer debit/refund test, enabling either activation flag, or resuming/deploying the separate suspended staging backend/worker requires separate explicit approval.


## Production release plan — NOT authorized or executed

- Main baseline and current production API commit: `03a0420d436a25940310f5926c8255792af1f097`. API rollback deploy: `dep-dcekd849v7es73bc5gjg`. Existing SiteImage worker rollback deploy: `dep-dceikcivcj2c73cclfdg` (commit `76544630abd2f05463a7876077f78e9f7f46ca4c`).
- Production API and worker have the required KIE/Redis/Supabase environment variable names, but this does not prove their values or actual connectivity. Reuse existing resources; no new paid service. Production auto-deploy is enabled, so a merge requires explicit approval and a controlled release commit containing `[skip render]`, followed by individually targeted deploys (as with GPT Image 2.6).
- Deploy compatible API/worker code with NB3 gates OFF first. Stage the four server-side tariffs (`NABEX_NB3_TOKENS_1K=2`, `2K=3`, `4K=5`, `8K=9` using the same full prefix). Verify health and disabled quote behavior. Do not send paid requests.
- After explicit activation approval, start the existing worker with both NB3 flags set; verify the NB3 consumer is actually running and uses the same Redis as the API before opening the API gate. Do not enable API submission if worker health/readiness is not established.
- The production website frontend is served from Timeweb, not the older Render static preview. Historical production frontend path: `/var/www/nabex-site`. Before publication verify actual installed files against the expected base, preserve all unrelated live changes, back up app.js/styles.css/index.html, apply only the NB3 diff, validate JS, update cache versions, check publicly served bytes. Restore the backups if verification fails. Do not replace the entire site blindly.
- Emergency rollback: close NB3 API admission first; keep the consumer running for any already accepted tasks until safely reconciled. Preserve Redis and billing evidence. Restore the Timeweb frontend backups and use the recorded Render rollback versions if necessary, with operator approval. Do not revert the database RPC or analytics migrations as a routine UI rollback.
- Production publication, activation flags, and any paid test generation require separate explicit authorization. A real provider result and actual debit/refund have not yet been observed.
