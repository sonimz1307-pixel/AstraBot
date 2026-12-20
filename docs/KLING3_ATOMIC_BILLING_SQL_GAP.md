# Kling 3.0 New — atomic billing SQL compatibility gap

Status: review note only. This file is not a migration and must not be executed.

## Confirmed application contract

The Kling Telegram handler calls:

- `nabex_wan3_charge_once(bigint, integer, text, uuid, jsonb, uuid)`
  - source ledger reason: `kling3_kie_create`
- `nabex_seedance25_refund_once(bigint, integer, text, uuid, jsonb, uuid)`
  - refund ledger reason: `kling3_kie_refund`

The Python refund allowlist maps `kling3_kie_refund` to `kling3_kie_create` and verifies the exact source user, ref UUID, negative delta and amount before calling the RPC.

## Mismatch found in committed SQL review candidates

The candidate `docs/NANO_BANANA_3_CHARGE_CANDIDATE.sql` currently:

- permits only `wan3_video`, `seedance25_video`, and `nano_banana_3`;
- searches existing charge rows only for those three reasons;
- has no Kling-specific metadata validation or recovery marker branch.

Therefore it does not accept `kling3_kie_create` as written.

The main-branch review candidate `docs/ATOMIC_REFUND_SOURCE_CANDIDATE.sql` currently:

- maps Seedance, Wan, HappyWan, Nano Banana and GPT Image refund reasons;
- does not map `kling3_kie_refund`;
- does not include `kling3_kie_create` among recognized source debit reasons;
- does not include `kling3_kie_refund` among recognized existing credits.

Therefore it does not accept Kling refunds as written.

These are review-candidate files, not proof of the live database function definitions. The deployed PostgreSQL RPCs have not been queried or modified.

## Charge candidate follow-up

The manual candidate `docs/NANO_BANANA_3_CHARGE_CANDIDATE.sql` has now been extended to recognize `kling3_kie_create`, validate the Telegram/KIE model metadata, and include the exact Kling source debit in its idempotency lookup. Its existing baseline-definition hash guard and privilege checks are retained. Static regression tests were added and wired into NABEX Analytics CI.

This is still a review candidate only. The accepted baseline hashes have not been independently matched against the currently deployed PostgreSQL function, and the live function has not been inspected. A separate review-only refund candidate, `docs/KLING3_ATOMIC_REFUND_CANDIDATE.sql`, was added from the current main-branch baseline. It maps `kling3_kie_refund` only to `kling3_kie_create`, includes the Kling source and refund reasons in the exact-row checks, and retains baseline-body and restricted-ACL guards. Static regression tests for both candidates are wired into NABEX Analytics CI. The charge candidate also rejects multiple supported source rows for a Kling ref rather than selecting one arbitrarily. During this audit, a PL/pgSQL `FOUND`-state bug was caught: the duplicate-count query overwrote the result of the original source-row lookup. The candidate now snapshots `FOUND` immediately after the source-row lookup and uses that saved boolean after the count query; a regression assertion enforces the ordering. Neither candidate has been validated against the live deployed RPC definitions. No SQL was executed and no Supabase state was changed.

## Required contract before any deployment

1. Obtain the exact deployed definitions, signatures, owners, SECURITY DEFINER settings, search_path and grants for both RPCs through an explicitly approved read-only database inspection.
2. Confirm the charge RPC allows `kling3_kie_create`, serializes concurrent calls on the stable `ref_id`, checks balance and inserts the debit in the same transaction, and returns a stable idempotent result on replay.
3. Confirm the refund RPC maps `kling3_kie_refund` exclusively to `kling3_kie_create`, verifies exactly one matching negative source debit for the same canonical user and amount, rejects conflicting/legacy credits, serializes concurrent refunds, and credits balance plus inserts the refund ledger row in one transaction.
4. Confirm service-role-only execution and preserve existing ACLs; no grants to `anon` or `authenticated`.
5. Add disposable PostgreSQL regression fixtures for:
   - same-key concurrent duplicate charges;
   - same-key concurrent duplicate refunds;
   - wrong user, wrong amount, wrong source reason and missing source debit;
   - conflicting source rows and pre-existing refund credits;
   - transaction rollback if ledger insertion fails;
   - lost RPC response followed by safe retry;
   - charge/refund metadata and recovery marker consistency.
6. Only after independent review and explicit database-change authorization, prepare a migration candidate with a baseline guard matching the actual deployed RPC definition. Do not execute it as part of this PR.

## Redis task-state loss recovery

A further failure-mode review identified that a reliable stream redelivery could arrive after Redis job state was lost even though the provider task ID had already been durably written to the source billing debit.

The worker now resolves the provider task ID in this order:

1. Redis reliable job state.
2. Task ID already carried by the re-delivered job payload.
3. Exact source billing debit metadata for `kling3_kie_create`.

When found in the billing ledger, the worker restores the Redis task state and resumes polling instead of calling the provider create endpoint again. The lookup is read-only. If the billing lookup fails, processing fails closed and retries; it does not create a new provider task or refund.

Regression tests cover ledger fallback and Redis precedence. This protects task-state loss when the reliable stream entry is redelivered. It does not reconstruct a completely lost stream entry or its original prompt payload; that separate disaster-recovery path remains open and must not be described as solved.

## Provider-accepted / taskId-not-yet-persisted crash window

A second replay audit found a narrower but serious crash window: KIE may accept `createTask`, then the worker may terminate before the returned taskId is written to Redis and the source debit. A redelivered stream entry would otherwise have no taskId and could call `createTask` again.

The worker now writes `kling3_provider_submission_started=true` to the exact `kling3_kie_create` source debit before making the provider request. If a later delivery has no taskId but finds this marker (or the existing manual-review marker), it raises the ambiguous-submission path and is quarantined for manual review instead of creating another provider task. The pre-submit marker must be confirmed in the billing ledger; if that write fails, the provider call is not made.

Regression coverage asserts that the marker callback runs before the provider create call and that both the submission-started and manual-review ledger markers block a second create. This deliberately favors a manual-review false positive over duplicate paid provider submissions.

## Kling 3.0 Turbo cross-audit

The Turbo consumer had an incorrect ambiguity branch: it wrote the quarantine state and ACK against the Grok queue rather than the Turbo queue. It also checked only transient Redis phase state, so a complete Redis state loss could miss an earlier provider submission. The branch now uses the Turbo queue consistently, resolves taskId from the exact `kling3_turbo_create` ledger row, persists taskId to that row before considering recovery complete, and writes a durable pre-submit marker before KIE createTask. An ambiguous retry is quarantined in the Turbo stream and marked in the source ledger.

Turbo source debits are now marked with `wan3_recovery_open=true` and included in the existing bounded recovery scan. After a refund, the worker verifies the positive refund ledger row before closing the source recovery flag. This improves visibility and prevents an unverified close, but does **not** make the debit/refund atomic: Turbo still uses `billing_db.add_tokens`, and the live refund RPC contract is not verified. Do not describe Turbo billing as exactly-once until the SQL/RPC contract and concurrency tests are reviewed.

Important remaining billing gap: Turbo still charges and refunds through `billing_db.add_tokens`, not a confirmed atomic debit/refund RPC. This code audit does not add SQL or change Supabase. Therefore Turbo billing atomicity is not release-certified and needs a separately approved database/RPC change before any claim of exactly-once billing.

## Topaz / Replicate reliability finding and mitigation

The Workspace Topaz path previously wrapped a combined create-and-poll call in a retry loop, allowing a polling or ambiguous transport failure to trigger a second paid prediction.

The current PR branch mitigates this replay hazard without a schema migration:

1. Split prediction creation from polling. The create endpoint is called once; polling always uses the returned prediction ID.
2. Before create, persist a pre-submit marker in the existing Workspace generation row's `error_code` field. The worker verifies that marker by reading the row back before calling Replicate.
3. Immediately after create returns, persist `provider_task_id` to that same existing generation row and verify it before polling.
4. On redelivery, resume polling from the persisted prediction ID. If there is no ID but any prior error marker exists, quarantine the job for manual review instead of issuing another create.
5. Topaz failures are excluded from the generic automatic refund path because an ambiguous create outcome must not be treated as a confirmed provider failure.

This is a fail-closed duplicate-submission mitigation, not a complete automated recovery workflow: if Replicate accepted a create request but the response/ID was lost before it could be persisted, the job requires manual review. Staging fault-injection and CI verification are still pending. No schema change, paid provider request or live service change was performed.

## Full Redis stream-entry loss: recovery is not yet complete

A follow-up repository audit checked for an existing independent durable job-payload store:

- `chat_job_store.py` stores status JSON in Redis with a TTL; it is not an independent durable payload store.
- The Kling Telegram handler builds the complete job payload in memory and calls `enqueue_reliable_job`.
- Before enqueue, it stores recovery coordinates and refund fields in the source billing row, but not the complete prompt/settings/image URL payload.
- The reliable queue dedupe receipt is also a Redis key. If Redis loses the stream entry but retains the receipt, the normal enqueue path can treat the job as already submitted; if Redis loses both, the source billing row cannot reconstruct the job.

The ledger task-ID fallback therefore only recovers a redelivered stream entry whose job payload still exists. It does not recover a completely lost stream entry and prompt payload.

Do not copy arbitrary user prompts and private input URLs into the financial ledger. That would expand retention and access to user content in an accounting table.

Required next design:
1. Identify an already-approved durable payload store with suitable privacy, access controls and retention. Redis status storage does not qualify.
2. Persist an immutable payload record keyed by stable charge reference before enqueue; keep only a non-sensitive pointer/hash in the ledger.
3. Distinguish stream-entry existence from a stale dedupe marker; a marker alone is not proof that the payload remains consumable.
4. Re-enqueue only when the system can prove no provider submission started and the durable payload is available. Ambiguous submissions remain manual-review cases.
5. Add fault-injection tests for stream loss with receipt retained, total Redis loss, payload-store outage, duplicate reconciliation and provider-started ambiguity.

The storage inventory was extended across the repository:
- `chat_attachment_storage.py` uploads to Supabase Storage (default bucket `workspace-videos`); this is not eligible under the current no-Supabase-changes boundary.
- Workspace video-edit jobs persist `payload_json` in Supabase tables, also outside the permitted boundary.
- `requirements.txt` includes Supabase and Redis clients but no S3/R2/MinIO SDK. A repository search found no configured S3 endpoint, R2 credentials or MinIO integration.
- The isolated Timeweb Redis/Worker deployment documented for HappyWan is not an approved shared payload store for Kling; its topology explicitly isolates that worker and Redis, and it is not connected to the active Workspace/Telegram producer path.

No already-approved independent payload store was confirmed in the inspected repository. Do not silently repurpose Supabase Storage, the HappyWan isolated host, or ephemeral Render filesystems. This remains a release blocker, not a completed feature.

## Safety boundary

- This note records review findings; PR #101 also contains application-code and regression-test changes.
- No Supabase connection, SQL execution, schema change, Production deployment, customer balance mutation or paid generation was performed.
- PR #101 must remain draft and must not be merged or deployed until the database contract and CI are independently verified.

## Kling 3.0 Turbo atomic billing follow-up

The Telegram handler now uses `charge_wan3_once` with reason `kling3_turbo_create`; the previous `add_tokens` debit and TypeError fallback were removed. Queue-enqueue failure first persists the refund obligation against the exact Turbo source debit, then calls `refund_wan3_once`.

The Turbo worker's terminal-failure refund now calls the same atomic refund path instead of the previous check-then-`add_tokens` sequence. The refund reason map and review-only SQL candidates now pair `kling3_turbo_create` with `kling3_turbo_refund`, validate Turbo metadata, and include the Turbo source in refund identity checks. Static regression tests cover handler, worker, and SQL candidate wiring.

These are source and test changes only. The SQL files remain review candidates; no database function has been changed or executed. The existing CI run must pass before this branch is considered verified.

## Topaz Workspace billing follow-up

Topaz is dispatched through the existing generic Workspace image queue and consumer, not through a dedicated Telegram Topaz consumer. The Workspace route now uses the atomic charge boundary for `workspace_topaz_photo`; it generates a canonical UUID reference for the RPC and, if enqueue/route rollback fails, records the refund obligation before invoking the atomic refund path. The Python refund-reason map and review-only SQL charge/refund candidates include the matching Topaz source/refund pair.

This does not add a Telegram Topaz integration and does not change the worker's conservative behavior for ambiguous Replicate create/poll outcomes: those remain quarantined for reconciliation rather than automatically refunded or recreated. SQL remains a review candidate only; it has not been applied.
