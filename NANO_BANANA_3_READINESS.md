# Nano Banana 3 integration status

Last reviewed: 2026-12-12

## Branch and checks

- Working branch: `feature/nabex-nano-banana-3`
- No changes to `main`, production, Supabase, or Render resources.
- Latest verified CI: 83 Nano Banana 3 Python tests, 28 GPT Image 2.6 Python tests, and 14 frontend Node tests all passed.
- CI: https://github.com/sonimz1307-pixel/AstraBot/actions/runs/48994306841

## Implemented

- KIE adapter for `nano-banana-3` text-to-image and image-to-image.
- Up to 14 reference images, 1K/2K/4K/8K, all 14 documented aspect ratios plus `auto`, transparent/opaque/automatic background, PNG/JPEG/WebP output.
- Existing AstraBot-SiteImage Worker and isolated Redis reliable queue.
- Task ID persistence and recovery; no duplicate KIE createTask after an ambiguous submission.
- Atomic/idempotent NB3 refund adapter on the existing generic refund RPC. It checks the original debit's user, amount, provider, model, resolution and request fingerprint; validates the positive refund ledger row; and reconciles a lost RPC response without a second credit. The existing worker's NB3 failure-settlement path uses this adapter. Before provider submission, the worker now also verifies the selected model and resolution against the debit metadata.
- Server-side tariff quote and request fingerprinting.
- Read-only capture of KIE `creditsConsumed` into durable Redis evidence at `astrabot:nb3:provider_usage:<generation_id>`.
- Append-only analytics ingestion adapter using existing staging SQL functions from migrations 005, 006 and 014. The canonical allowlisted collector route is implemented separately on `feature/nabex-analytics` at commit `2aa55f7d08c65935f63cc0f1de9886ed5b415012`; its CI passed 472 analytics tests. It reads exactly the NB3 submission and usage keys, verifies the billing owner and original debit, then stores provider-native `kie_credit` usage. Migration 016 adds an aggregate-only USD list-rate estimate at $0.005 per credit (snapshot 2026-12-12), while clearly excluding top-up bonuses and actual booked cash cost. No RUB conversion is claimed.
- Backend route, UI and preview are present, but the public generation path is hard-disabled.

## Hard safety gates

1. `_nb3_generation_enabled()` returns false, and `nb3_worker` returns without opening Redis or dequeuing unless explicitly passed `enabled=True`.
2. `CHARGE_RPC_CONTRACT_VERIFIED` is false. The codebase shows `nabex_wan3_charge_once` as a generic atomic debit RPC reused by Wan 3.0 and Seedance 2.5, but its deployed SQL source is not present in this repository branch or the saved SQL export. Acceptance of `reason='nano_banana_3'` is therefore not independently verified. `submit_nb3` fails before Redis, generation persistence, billing, or queue side effects until the deployed charge function is inspected. The refund adapter is implemented, but the saved refund-function export is historical evidence and does not prove the live Supabase definition is unchanged.
3. No real KIE request, customer debit, refund, or paid generation has been run. The queue consumer is hard-disabled by default as a second independent safety gate.
4. The analytics adapter is prepared but not scheduled or live-wired.

## Billing contract review

- The saved Supabase export `Supabase Snippet Untitled query 647.csv` contains the definition of `nabex_seedance25_refund_once`. Its SQL accepts caller-provided `p_reason` and `p_ref_id`, serializes retries with a transaction advisory lock, and checks for an existing ledger row before crediting. The NB3 refund adapter now verifies the exact original debit (user, amount, provider, model, resolution and request fingerprint), calls that generic RPC with `nano_banana_3_refund`, then verifies the positive refund ledger row. The saved export is historical evidence only; it does not prove the live Supabase definition has not changed.
- The separate `nabex_wan3_charge_once` SQL definition is still not present in the repository or the saved SQL export. Do not set `CHARGE_RPC_CONTRACT_VERIFIED=True` until the deployed charge function source is obtained and checked.

## Analytics staging boundary

- Render service `nabex-analytics-mcp-staging-niin` is deployed on `feature/nabex-analytics` at commit `39d849a52620ced08939a3b6e3b7ae0ae0615c05`.
- The current `feature/nabex-analytics` branch contains provider usage migration 014, the Nano Banana 3 collector route, and migration 016 for the dated KIE list-rate USD estimate at commit `2aa55f7d08c65935f63cc0f1de9886ed5b415012`. Its CI passed 472 analytics tests. These commits are later than the deployed service revision.
- Render PostgreSQL `nabex-analytics-mcp-staging-db` has an empty external IP allowlist. A read-only query attempt was blocked by Render networking; the allowlist was not changed.
- Therefore migrations 014 and 016 are not confirmed as applied to the staging database. No deployment, database migration, or allowlist change was attempted.
- Do not claim Nano Banana 3 usage or its USD list-rate estimate is visible in the admin analytics dashboard until the existing staging collector is wired, migrations 014 and 016 are verified in staging, and a synthetic evidence round-trip passes.

## Known follow-up work

- Obtain and inspect the deployed `nabex_wan3_charge_once` definition and compare the live `nabex_seedance25_refund_once` definition with the saved export, using read-only queries only. Until the charge contract is confirmed, keep all generation and charge gates closed.
- Run a synthetic end-to-end Redis-to-analytics collector round-trip using separate read-only billing-ledger and append-only analytics-ingestion connections.
- Verify migrations 014 and 016, the provider-usage aggregate, and the dated USD list-rate estimate in the existing synthetic staging database without widening network access. The current Render Postgres external IP allowlist blocks the available read-only query path; do not alter it as a workaround.
- Add optional KIE video-reference and mask-edit inputs, then separately consider the Layer Decomposition, Upscale, and Segment task models.
- Only after these checks, request separate approval for a staging deployment. Production remains out of scope.


## Live Supabase inspection status (2026-12-12)

- The connected Supabase project is visible to the connector, but its reported status is `INACTIVE` (region `eu-west-3`). No database branches are listed.
- No SQL was executed, no project restore was attempted, and no schema/data/privilege changes were made.
- The historical saved export contains the generic refund RPC definition, but it does not establish the current deployed definition or the charge RPC contract.
- A read-only audit script is prepared at `docs/NANO_BANANA_3_BILLING_READONLY_AUDIT.sql`. It retrieves the deployed definitions, checks EXECUTE privileges for standard Supabase roles, and inspects ledger table columns only. It contains SELECT statements only and is documentation, not a migration.
- Next prerequisite: confirm whether this inactive Supabase project is still the database used by the live billing service. If it is, the project must be restored by an explicitly approved action before the read-only audit can run. If billing has moved to another PostgreSQL host, inspect that actual database instead.
