# Nano Banana 3 integration status

Last reviewed: 2026-12-12

## Branch and checks

- Working branch: `feature/nabex-nano-banana-3`
- The operator applied the charge RPC update in Supabase Studio. Application changes remain on the feature branch.
- Last implementation changes: live request UUID and retry handling, plus frontend regression tests (`8f0efe96e8de123050de46dacaac3244cf62de5c`). Read branch HEAD from GitHub rather than maintaining a self-referential commit count.
- Latest verified adapter CI: 88 Nano Banana 3 Python tests, 28 GPT Image 2.6 Python tests, and 19 frontend Node tests passed.
- Adapter CI: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49006842307
- Isolated billing, Redis recovery and browser preview CI: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49006825219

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
- KIE's current list price is 4/6/9/18 provider credits for 1K/2K/4K/8K respectively. Customer-facing NABEX token tariffs are a separate decision and must be explicitly configured via `NABEX_NB3_TOKENS_*`; preview prices are synthetic and are not customer tariffs.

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

- Render service `nabex-analytics-mcp-staging-niin` is deployed on `feature/nabex-analytics` at commit `39d849a52620ced08939a3b6e3b7ae0ae0615c05`.
- The current `feature/nabex-analytics` branch contains provider usage migration 014, the Nano Banana 3 collector route, and migration 016 for the dated KIE list-rate USD estimate at commit `2aa55f7d08c65935f63cc0f1de9886ed5b415012`. Its CI passed 472 analytics tests. These commits are later than the deployed service revision.
- Render PostgreSQL `nabex-analytics-mcp-staging-db` has an empty external IP allowlist. A read-only query attempt was blocked by Render networking; the allowlist was not changed.
- Therefore migrations 014 and 016 are not confirmed as applied to the staging database. No deployment, database migration, or allowlist change was attempted.
- Do not claim Nano Banana 3 usage or its USD list-rate estimate is visible in the admin analytics dashboard until the existing staging collector is wired, migrations 014 and 016 are verified in staging, and the deployed collector is verified. The disposable CI round-trip already passed.

## Known follow-up work

- COMPLETED in disposable CI: Redis-to-PostgreSQL collector round-trip, separate ledger-reader and evidence-writer roles, owner rejection, idempotent replay, native credits and list-rate aggregate. Test `test_nb3_redis_to_postgres_replay_and_owner` passed on analytics commit `a60d2191fa1085f95a2dd6258b8acdac28c61132`: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/49000990495. Do not repeat this implementation merely because hosted staging still needs migration verification.
- Verify migrations 014 and 016, the provider-usage aggregate, and the dated USD list-rate estimate in the existing synthetic staging database without widening network access. The current Render Postgres external IP allowlist blocks the available read-only query path; do not alter it as a workaround.
- Add optional KIE video-reference and mask-edit inputs, then separately consider the Layer Decomposition, Upscale, and Segment task models.
- Verify the hosted staging SQL boundary and collector configuration before requesting a separate staging deployment. Production remains out of scope.
- A real KIE generation, customer debit/refund test, enabling either activation flag, or resuming/deploying the separate suspended staging backend/worker requires separate explicit approval.
