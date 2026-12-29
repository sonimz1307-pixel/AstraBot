# Model profitability integration readiness

Status: calculation helper tested; production data integration is not complete.
Scope: isolated staging branch `feature/nabex-analytics-core-isolated-v2` only. This document does not authorize applying migrations, changing Supabase, deploying, or changing `main`.

## What exists

- `token_revenue_attribution.py` implements FIFO attribution of paid RUB top-ups to model token debits. It requires caller-supplied authoritative event lists and reports unattributed tokens. It does not read PostgreSQL itself.
- `model_profitability.py` calculates contribution and margin only from explicitly model-attributed RUB amounts. Missing sources remain unknown; shared payment fees are not allocated.
- `provider_generation_evidence` and `daily_provider_evidence` retain/aggregate task status evidence without exposing task, job, or charge identifiers.
- `financial_import_documents` and `financial_import_entries` are append-only staging storage for provider-cost and payment-fee source documents.
- The admin page intentionally displays a not-ready state for model profitability. The admin API does not expose a `model_profitability` metric.

## Runtime usage evidence (2026-12-09)

- KIE's unified `GET /api/v1/jobs/recordInfo` response includes `creditsConsumed`. The Veo 3.1 adapter now captures that exact task-level integer after success and passes it to the reliable worker.
- The Veo reliable worker persists the usage tuple (provider task ID, model tier, requested resolution, credits consumed, unit and source) in its Redis recovery state for 30 days. It preserves this state after queue acknowledgement when usage evidence exists. No prompt, image, video or audio payload is stored in this usage record.
- Migration `014_provider_generation_usage_evidence.sql` adds an append-only native-usage journal and aggregate `daily_provider_usage` view. The explicit `veo31_fast_relax` reconciliation route verifies the completed Redis task/usage tuple against the original read-only `veo31_fast_relax_video` debit, then persists task success and usage atomically through guarded database functions. The `provider_usage` metric is allowlisted for the read-only admin API/MCP and includes canonical distinct-customer counts for cohort suppression. It is not automatically scheduled or wired into the production worker.
- KIE credits are not converted to USD or RUB by this path. A separate account purchase/credit-pack record is required to establish the effective cash price per credit, including any top-up bonus. The public price list is only a reference price, not proof of the account's paid unit rate.
- Current public KIE Veo 3.1 reference pricing is listed per 8-second video: Lite 30 credits at 720p / 35 at 1080p; Fast 60 / 65; Quality 250 / 255. These are catalogue references only. The stored `creditsConsumed` value from each completed task remains authoritative for actual KIE credit usage; converting that usage to cash still requires the account's actual top-up/bonus evidence. Recheck the live catalogue before any tariff change.
- Veo 1080p may be selected in the original createTask request. The separate `veo/get-1080p-video` task is for upgrading an already-created successful video. Runtime `creditsConsumed`, rather than a hard-coded price, is the usage evidence to retain.
- SunoAPI.org documents credit-pack balances and a read-only `GET /api/v1/generate/credit` balance endpoint. The Suno client now exposes `get_remaining_credits()` for a validated account-level balance read; it preserves a legitimate zero balance and does not create a generation task. The reviewed public generation/status docs do not expose a per-task consumed-credit field or a fixed V6 unit debit. The account-level balance must not be assigned to an individual task when requests may run concurrently. Per-task Suno cost remains unknown until a provider usage export or an isolated, attributable balance record is available.
- SunoAPI.org (`api.sunoapi.org`) is distinct from SunoAPI.com and KIE's own Music API. Their public tariffs and credit rules must not be interchanged.

## Provider-specific cost evidence

- The workspace Suno connector defaults to `https://api.sunoapi.org/api/v1`; its documented V6 generation route is `POST /api/v1/generate`. This is SunoAPI.org, not KIE's separate Music API.
- SunoAPI.org publicly lists prepaid credit packages (for example, 1,000 credits for $5), but the public generation documentation does not state a fixed V6/V6_MINI/V6_WILD credit debit per task. The account's remaining-credit endpoint reports a balance, not a per-task invoice.
- Do not copy KIE's separate $0.06/request price into SunoAPI.org cost estimates. A confirmed unit cost requires an account usage export or auditable before/after balance evidence tied to the provider task ID.
- The workspace's internal token charge (currently configured independently) is customer billing, not provider cost. Until provider debit evidence is imported and reconciled, Suno provider cost and model margin must remain unknown.

## Verification checkpoint (2026-12-19)

- The isolated NABEX Analytics workflow passed on commit `9a5a9c567a2db9d371daa72e44c1a42597c8c2f1`: analytics unit tests and disposable PostgreSQL tests, module compilation, MCP/financial-reader imports and disposable Redis availability all succeeded.
- The current PR remains Draft. This verification does not authorize or perform a merge, staging deployment, production change or database migration.
- Payment-fee CSV parsing and append-only staging import already exist. YooKassa cash reconciliation can read imported fee rows and verify them against selected payments, shops, currencies, FX evidence and expected fee IDs. This proves processor-level fees only; it does not allocate a fee to one model when a payment funded token lots later consumed by multiple models.
- Provider invoice CSV parsing, immutable staging import and task/debit reconciliation also exist. The remaining gap is a normalized, period-complete invoice read model and independent proof that every required provider export for the same reporting window has been supplied.

## Blocking integration gaps

1. **Only a partial read-only database adapter exists for FIFO inputs.** `token_revenue_reconciliation.py` can read selected YooKassa payment intents, linked ledger credits, selected generation debits/refunds and verified T-Bank orders. However, the caller must supply the payment IDs and generation evidence (`charge_ref`, `charge_reason`, model and status), and independently verified bonus evidence. It does not discover and certify every top-up, generation, bonus and refund for a complete reporting window on its own. Canonical billing-owner resolution and full-history checks are performed only for the selected records; source-period coverage still needs an independent completeness contract.
2. **No normalized provider-invoice read model.** Imported JSON payloads are immutable evidence, but are not yet normalized into a validated relation joining provider, provider task/generation reference, model, amount, currency, invoice identity and FX evidence.
3. **No verified fee-to-model attribution.** A payment fee cannot be allocated to a model merely because it shares a day or payment period. A source-backed payment-to-top-up-to-token-debit link or an explicitly approved allocation policy is required.
4. **No completeness contract across the same reporting window.** Late invoices, missing provider statuses, refunds, unresolved FX and duplicate/ambiguous invoice lines must prevent a final model contribution from being marked complete.

## Required implementation sequence

1. Complete the existing partial read-only FIFO adapter so it can independently enumerate and classify every top-up, token debit, token refund and bonus credit for the reporting scope, rather than relying on caller-selected payment IDs and generation entries. Resolve linked Telegram/workspace accounts to one canonical billing owner; exclude ambiguous identities.
2. Add validated normalized read models and source-coverage manifests for provider invoice lines and payment fees. Preserve source document hash and source entry ID. Keep original evidence append-only; do not treat a manually supplied list of expected IDs as proof that an export is complete.
3. Reconcile invoice lines to provider task evidence and token charge IDs across every provider represented in the reporting window. Preserve ambiguous evidence, but withhold its amount from confirmed totals.
4. Define and test an explicit, approved fee-allocation policy linking processor fees to FIFO payment-to-token-to-generation allocations. Until then, keep verified processor-level fees separate and model contribution unknown; do not silently spread fees across models.
5. Calculate FIFO model revenue and pass only fully reconciled RUB costs/fees to `calculate_model_profitability`.
6. Expose a read-only admin metric only after the data adapter and completeness checks are implemented. Until then, keep the UI status as not ready.
7. Add PostgreSQL tests for canonical identity merges, late/missing invoice lines, duplicate documents, duplicate task references, refunds, FX gaps, fee attribution and reporting-window completeness. Add API authorization and UI tests.

## Acceptance criteria

A model can be marked complete only when, for the selected window:
- all paid token credits, bonus credits, token debits and token refunds are accounted for;
- every attributed debit has an unambiguous model and canonical billing owner;
- every billable provider cost is reconciled to a unique task/charge or explicitly classified;
- currency conversion is evidenced and deterministic;
- payment fees are directly attributed or covered by an approved, tested policy;
- no unresolved duplicate, missing source, ambiguous identity or late-import condition remains.

Otherwise revenue, cost, contribution and margin remain `null` with machine-readable missing-evidence reasons. Estimates must remain separate from booked or invoice-backed figures.

## Verification checkpoint (2026-12-19, follow-up hardening)

- Current isolated verification commit: `bfeb88b3f0c04c7541bc20bb762ca65d325a4fcf`.
- NABEX Analytics isolated workflow passed: 474 tests; disposable PostgreSQL 16 checks, Python compilation, MCP/financial-reader imports and disposable Redis 7 availability all succeeded.
- All five PR workflow checks passed on this commit.
- YooKassa calendar cash imports now require independently supplied `control_entry_count` and `control_total_rub` for every payout-derived category. The statement rejects a row count or RUB total that differs from those controls. The importer no longer derives those control values from the same imported rows.
- The YooKassa registry parser separately checks each registry's own documented operation count, gross RUB total and (for payments) net-after-fee total against its detail rows.
- These checks validate internal consistency against supplied source controls. They do not independently prove that every shop, registry, payout, bank statement page or reporting-period export was supplied. Coverage provenance still requires a separately verified complete source manifest.
- Provider invoice reconciliation remains selection-based: a caller supplies source document references and, for a verified invoice total, independently verified invoice entry IDs. A normalized period-complete provider invoice read model and independent proof of export completeness remain open.
- No staging source-schema verification, WorkOS OAuth token exchange, production deployment, database migration or live data reconciliation was performed. PR #80 remains Draft.

## Token-ledger history test coverage (2026-12-19)

- Added isolated unit tests for the full-history verifier using a fake read cursor; no database connection is opened.
- Covered: complete classified ledger matching, unclassified extra entries, missing entries, current-balance mismatch, bonus-credit mismatch and negative intermediate balances.
- New test file: `analytics/tests/test_token_revenue_reconciliation.py`.
- New head: `be8fea662c95569e765d43d22f7852f040aa1b4c`; all five workflows have been queued for this exact commit. The new tests are not yet considered verified until the analytics workflow completes.

## Latest isolated verification (2026-12-19)

- Token-ledger full-history regression coverage was added in `analytics/tests/test_token_revenue_reconciliation.py`: complete classification, unclassified extra row, missing row, closing-balance mismatch, bonus-ledger mismatch and negative intermediate balance.
- The isolated analytics workflow passed on code commit `be8fea662c95569e765d43d22f7852f040aa1b4c`: **480 tests** passed, including the six new full-history cases; disposable PostgreSQL tests, Python compilation, MCP/financial-reader imports and disposable Redis availability also passed.
- All five PR workflow checks passed on that same code commit.
- The subsequent PR head `59b0f145f9c9f07162f742e7941b00fd1bc2b13e` changes only this readiness document (7 lines); no executable code changed after the verified code commit.
- PR #80 remains Draft. This is isolated automated verification only, not a live-data reconciliation or a production-readiness certification.
- Remaining blockers are unchanged: the FIFO adapter still depends on explicitly selected payment IDs and generation evidence; complete source-period coverage is not independently enumerated; provider invoice completeness across all providers is not proven; payment fees are not safely attributed to models; common reporting-scope evidence and staging schema/OAuth checks remain outstanding.


## Financial source period coverage contract (2026-12-19)

- Added `financial_source_coverage.py` to compare normalized provider-cost or payment-fee rows against independently supplied per-document entry counts and per-currency control totals for a half-open reporting period.
- The verifier rejects unlisted documents, duplicate source row IDs, out-of-period rows, missing manifest provenance, count mismatches and currency-total mismatches. It preserves original-currency totals; it does not invent FX.
- Added isolated tests for provider invoices, payment processor fees, late/unlisted documents, count and amount mismatches, provenance requirements and reporting boundaries.
- Important limitation: matching controls do not authenticate the manifest or prove that its scope includes every provider account, shop, payout or export. Manifest authenticity and complete account coverage must be verified by the operator/source system before the result can support a final statement.
- This is a pure validation helper. It does not read or write a database, fetch provider APIs, change Supabase, deploy or expose financial metrics.


## Provider cost double-counting guard (2026-12-19)

- Provider cost reconciliation now rejects a token-ledger charge reference assigned to more than one provider generation. A single debit can no longer be reused to validate multiple provider invoice lines/generations.
- Added a regression test with two distinct provider task references sharing one billing charge reference; reconciliation must fail closed.
- This is a conservative integrity guard. It does not resolve the separate open question of legitimate multi-component invoices for one generation; those still require explicit component identifiers and independent source classification.


## Latest provider debit uniqueness verification (2026-12-19)

- Provider cost reconciliation now rejects any token-ledger `charge_ref` reused by multiple provider generation records. This prevents a single customer debit from validating multiple provider tasks and inflating the reconciled provider-cost scope.
- Added regression test: two distinct provider task references sharing one `charge_ref` must raise a validation error.
- Code/test commit: `dece75c9604451c1dcdf4799be496f11e1e4b173`.
- Analytics isolated CI on that commit passed **492 tests**, disposable PostgreSQL 16 checks, Python compilation, MCP/financial-reader imports and disposable Redis 7 availability.
- All five PR workflows passed on the code/test commit. All five workflows also passed on current PR head `de79a9e8160f67f3e5894031b8a553b3cd6e8dfc`, which adds only this readiness-document checkpoint.
- PR #80 remains open and Draft; branch is 159 commits ahead and zero commits behind main. No merge or Production action was performed.
- Remaining blockers are unchanged: complete period-wide FIFO enumeration and independently proven source coverage, normalized provider invoice coverage across all accounts/providers, defensible fee-to-model allocation, source-schema verification and WorkOS OAuth authorization checks.


## FIFO same-timestamp ambiguity guard (2026-12-19)

- Full-history replay now rejects two ledger events for the same billing owner with identical `created_at` timestamps. The database ordering cannot prove their true sequence, so the reader must not claim a deterministic FIFO replay or certify a zero-opening-balance path.
- Added a regression test for same-owner timestamp collisions. Existing bonus-evidence mismatch coverage was adjusted to use distinct timestamps so it continues testing the intended validation.
- Latest analytics CI on `ea3ec95a38d19dc12c48a1a6609d8f8bebcb44be` passed **493 tests**, including disposable PostgreSQL 16, Python compilation, MCP/financial-reader imports and Redis 7. All five PR workflows passed on that exact head.
- PR #80 remains open and Draft; 163 commits ahead of main, zero behind; 106 changed files. No merge or Production action was performed.

## Important automation boundary — source discovery is not yet automatic

- `reconcile_token_revenue` still requires the caller to provide explicit `payment_ids` and `generation_entries`. It validates the supplied selection and then verifies every ledger event for the selected owners, but it does not independently enumerate every eligible payment or generation for the reporting period.
- Provider evidence ingestion accepts explicit snapshots/batches supplied by the caller. It deliberately does not scan Redis queues or discover all historical jobs automatically.
- Provider invoice reconciliation likewise requires explicit source-document names, expected entry IDs and an independently obtained coverage manifest.
- Therefore, the current 493-test success proves validation behavior for supplied synthetic fixtures, not automatic period-wide discovery or completeness of real financial history. Do not label the financial period complete until an authorized, read-only staging source enumerator has been implemented and its source schema, access scope and independent control totals verified.
- Same-timestamp ledger events remain a hard blocker for deterministic FIFO ordering. A stable, authoritative sequence key or a source guarantee of unique per-owner event ordering is required; do not infer order from token amount or UUID lexical order.


## Authenticated source-manifest import gate (2026-12-19)

- Added Ed25519 verification for signed source manifests, SHA-256 verification of the exact original document bytes, and binding to source kind, source system, account ID and half-open reporting period.
- Added authenticated staging import entry points for provider-cost invoices and payment processor fees. They parse the source, verify the signature and document hash, compare row counts and original-currency totals, and only then call the append-only staging persistence function.
- Invalid signatures, unknown signing keys, account/period mismatches, missing/extra documents, changed document bytes, row-count mismatches and currency-total mismatches fail before the first database write.
- Added tests for valid provider and fee imports, invalid signature, and signed-control mismatch. CI status for the latest branch head must be checked before treating these tests as passed.
- The current authenticated import functions accept a trusted-public-key mapping from their caller. A production/staging runtime must source this mapping from an operator-controlled trust registry/configuration; an untrusted request must never be allowed to supply its own trusted key set.
- No real provider currently supplies this project's proposed Ed25519 manifest format by default. Until a source can issue an independently verified signed manifest, this gate is a secure ingestion contract/prototype, not proof of authenticity for existing CSV exports.
- The signed manifest proves the issuer's signed claims, not that every provider account, shop, payout or export was enumerated. Trusted signer governance and authoritative account/period enumeration remain required.
- This code remains isolated in PR #80. No live imports, database migrations, staging deploy, Production changes or Supabase changes were performed.


## Trusted manifest key registry hardening (2026-12-19)

- Added load_trusted_financial_manifest_public_keys, which loads Ed25519 public keys only from the operator-managed NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON service environment setting. Import requests cannot nominate their own trust registry.
- The loader rejects an unset/empty registry, malformed JSON, duplicate key IDs, invalid base64 and public keys that are not exactly 32 bytes. The sample environment file documents the setting; it contains an empty placeholder registry, not a usable trust key.
- Authenticated provider-cost and processor-fee import entry points now load this operator-managed registry internally. Their public function signatures no longer accept a caller-supplied trusted-key mapping, preventing an import request from nominating its own signer.
- Added regression coverage for registry parsing and for the import pipeline default registry behavior, including a fail-closed missing-registry case that asserts no database write occurs.
- Follow-up security hardening removed the trusted-key parameter from both public import functions and added tests for the server-owned registry and fail-closed behavior. Latest code/test commit: 4d34777c674e623808b069a0d5d08e3694b31246. GitHub Actions for the latest head must complete before this change is considered CI-verified.
- The configured registry is currently empty in the example file. No real provider-issued Ed25519 manifests or operator-approved public keys have been supplied, so this is not yet a live authenticity integration.
- PR #80 remains Draft. No merge, staging deployment, production change, Supabase change, live financial import or paid generation was performed.


## Public import trust-boundary regression (2026-12-19)

- Added a regression test that both authenticated public import entry points reject a caller-supplied trusted-key registry with TypeError before any database write.
- This explicitly locks in the server-owned trust boundary for provider-cost and payment-fee imports.
- Code/test commit: bebfa0a8cb41b56cfa6a58e76f4056c13c964068. The new head must pass the isolated analytics workflow and the other PR checks before being considered CI-verified.
- The deployment environment still has no operator-approved signer key configured, and the sample environment value is intentionally empty. Real signed source exports are not yet available; this remains a fail-closed integration contract.
- PR #80 remains Draft. No merge, deployment, Supabase change, live financial import or paid generation was performed.


## Empty-period completeness guard (2026-12-19)

- Period discovery no longer reports an empty token-ledger interval as complete. It now emits `empty_ledger_period_requires_independent_zero_activity_evidence` when no ledger rows exist, because an empty ledger query alone does not prove that the reporting scope had no payments, credits, refunds or provider activity.
- Added a regression test confirming the period remains incomplete, returns no inferred payments/generations and does not query staging provider evidence.
- Code/test commits: `b9251978554737c236f0acff236e511681eaba53` and `f2b99beaa9f6d1eab614df32253921c816bea249`. CI must pass on the current head before this is treated as verified.
- This is a conservative completeness gate only. It does not create financial records or change any database, service or production configuration.


## Workspace alias scope guard (2026-12-19)

- Period discovery now inspects `public.workspace_accounts` for linked `(id, telegram_user_id)` pairs touching owners active in the reporting period.
- If a linked account has distinct Workspace and Telegram identifiers, discovery emits `linked_workspace_alias_history_not_enumerated` and refuses to certify completeness. This deliberately blocks rather than silently omitting ledger history associated with the alias.
- Added regression coverage for a linked Workspace account. The implementation does not yet merge or replay alias ledgers; that remains a separate task requiring a verified account-identity and balance-history strategy.
- Code/test commits: `01835ce76f32814123a619329410d42f98a9247e` and `96998c1d3cb0a3f99a77697cec53d81cc325e989`. CI for the latest head must pass before this guard is considered verified.
- Read-only scope discovery only; no database writes, migrations, deployment, production changes or Supabase access.


## Workspace alias diagnostics (2026-12-19)

- Scope discovery now returns a deterministic `linked_workspace_aliases` list and `linked_workspace_alias_count`, making the exact Workspace ID ↔ Telegram ID pairs visible to the reconciliation operator instead of exposing only a generic blocker.
- Invalid/non-positive identity pairs now produce `invalid_workspace_account_identity_mapping` and remain blocking; they are not silently dropped.
- Added regression coverage for both valid distinct-ID mappings and malformed identity mappings.
- This is diagnostic visibility only: the system still does not merge separate ledgers or certify profitability when aliases are present. Full-history reconciliation must independently verify each ledger and balance before any alias can be cleared.
- Code/test commits: `1f00572b74ec57709db43b44e3bbc3c122f4d603` and `6e846839117e3ebe001dd275cc9805a2ff24a8c2`. CI on the latest head is required.


## Sequenced cursor regression fixture (2026-12-19)

- Fixed the `test_period_ledger_event_missing_from_owner_history_blocks_discovery` cursor fixture to return an empty result for the additional read-only `workspace_accounts` lookup. The fixture now models the actual query sequence and preserves the intended missing-owner-history assertion.
- No production code changed in this follow-up. Isolated analytics workflow was triggered for commit `bb1974f4f6bc28ab0d080a4a8bf0eef1ea0b3131`; result is pending and must be checked before declaring tests green.


## Unsigned provider-coverage release gate (2026-12-19)

- Found that `reconcile_imported_provider_costs` accepted caller-supplied `coverage_manifest` controls for a legacy completeness comparison and then promoted a matching count/total to `invoice_verified`.
- This bypassed the Ed25519/raw-document verification boundary used by the authenticated import pipeline. Caller-supplied document names, counts and totals are diagnostic controls only; they do not prove source authenticity.
- Closed the release gate: legacy coverage may still be calculated for diagnostics, but `source_coverage_verified`, `source_coverage_authenticity_verified` and `invoice_verified` remain false until signed manifest + original document bytes are verified at the reconciliation boundary.
- Consequently provider cost totals, model profitability contributions and cash surplus/margin remain null when the only provenance is an unsigned coverage manifest.
- Updated PostgreSQL integration expectations to assert this fail-closed behavior, including the cash statement and model reader paths.
- Next implementation step: thread the original signed manifest and raw source document bytes through the reconciliation API, load trusted public keys only from operator-managed environment configuration, and verify exact account/source/period before release.
- No SQL migrations, production changes, Supabase access or provider actions performed.


### Immutable provenance persistence follow-up (2026-12-19)

- Authenticated imports now attach the verified signed manifest, source system/account, reporting period, original document SHA-256, and import-time signature/row-coverage flags to each immutable staged entry payload.
- The raw document digest is taken from the signed document control, not the hash of the manifest JSON.
- Added an integration assertion that the persisted payload contains the exact signed manifest and verified raw document digest.
- Important: this is an audit-retention step, not yet a release certification step. Provider reconciliation deliberately remains fail-closed until it independently verifies the persisted manifest signature against the operator-managed key registry and matches the signed digest to the immutable document record.


## Canonical Workspace/Telegram FIFO audit (2026-12-19)

- The latest isolated PR head `fa848ffd43d762e59e0b436962c288cd0ef0a4b6` passed all five configured PR workflows. The NABEX Analytics workflow log reports 591 tests passing. This verifies the current code/test contract only; it is not a live-data reconciliation.
- Runtime billing identity resolution in `billing_db.py` is exact-Workspace-ID first, then unique Telegram-link lookup. `merge_user_balance_records` delegates the balance operation to the `nabex_balance_merge` database RPC using a deterministic source→target reference.
- Workspace account synchronization invokes that merge as best effort and catches/logs failures rather than failing account linking. Therefore an account link alone is not proof that the legacy balance/history merge completed.
- The RPC implementation for `nabex_balance_merge` is not present in the isolated branch's tracked SQL migrations. Its exact ledger-transfer semantics, locking, idempotency, historical-row treatment and rollback behavior cannot be independently verified from this repository snapshot. No Supabase access or migration was performed to inspect it.
- Analytics currently fails closed: `_verified_history_aliases` rejects ambiguous mappings, nonzero legacy alias balances and aliases that collide with an active canonical owner; `_verify_full_history` rejects any remaining ledger rows under a linked alias rather than replaying that ledger as an independent FIFO stream. Period discovery also blocks when linked alias events exist.
- This is intentionally safe but means canonical cross-ID FIFO is not implemented. Do not clear the blocker merely because a balance merge RPC returned success or because the alias balance is zero.
- Partial attribution requires one physical source ledger per resolved billing owner. A payment intent recorded under the linked Telegram ID can still match a Workspace credit when the credit and generation debit are booked to the same ledger.
- Before enabling transfer replay on real billing data, obtain and review the authoritative SQL contract for `nabex_balance_merge` through an approved, read-only source. Verify deterministic merge identity, transactional source/target balance updates, no double credit on retry, immutable transfer evidence, complete historical event coverage, and a single canonical ordering for FIFO replay. The separate synthetic `billing-staging` job exercises a reference contract with those rules.

Run the [balance merge contract preflight](balance_merge_contract_preflight.sql) in an approved read-only PostgreSQL session on the billing database whose ledger will be reconciled. The query inspects `public.nabex_balance_merge` in the catalog and returns each overload's definition, owner, execution context, and permissions, or reports `MISSING`. Use the overload called by `billing_db.py` for the review above. Handle function definitions as internal evidence. The preflight neither invokes the RPC nor reads customer data, and its output requires separate review before enabling canonical FIFO replay.

The catalog check on `nabex_analytics_mcp_staging_db` on 2026-12-22 reproduced the two source tables and found zero `public.nabex_balance_merge` overloads in a read-only transaction. This confirms the isolated analytics database lacks the billing RPC needed for a staging contract review.

Scope discovery now reports `linked_balance_transfer_evidence` for unambiguous zero-balance Telegram aliases. It searches the visible ledger history for the deterministic reference built by `billing_db.py`. A paired debit and credit in the expected direction with equal amounts is `observed_pair`; missing rows are `no_entries`, and one-sided, duplicated or mismatched rows are `inconsistent_entries`. An observed pair is diagnostic evidence pending verification of the RPC and of the historical token lots carried by the transfer. Canonical replay stays gated on that verification.
- Acceptance tests must cover: merge success; retry/idempotency; concurrent merge attempts; rollback on partial failure; source and target ledger history before/after merge; zero and nonzero legacy balances; refunds and bonuses on both identities; same-timestamp ordering; and exact agreement between replayed totals and current balances.
- Until that contract and tests exist, linked identity periods remain incomplete and paid-token revenue/model contribution/margin stay blocked where affected. No merge, deployment, migration, production change or paid provider action is authorized by this audit.
