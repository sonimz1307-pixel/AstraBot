# NABEX analytics — isolated feature-branch staging

The current isolated implementation and verification work is on `feature/nabex-analytics-clean-v1` (PR #104). The existing Render staging MCP service is separate: it remains on `feature/nabex-analytics-core-isolated-v2` (PR #80 branch), with auto-deploy disabled; it is not running the current PR #104 head. The staging service is intended for synthetic data only and is not connected to production. No migration in this directory has been applied to Supabase or another production database.

Current staging evidence and production blockers: [STAGING_VERIFICATION_2026-12-08.md](STAGING_VERIFICATION_2026-12-08.md).

The analytics reader uses a dedicated PostgreSQL login and fixed, aggregate-only queries. It must not receive an admin token, Supabase service key, or unrestricted database role.

## Available aggregate metrics

- Current unique client counts with Telegram linkage.
- Daily positive YooKassa token-credit ledger entries (not by themselves proof of cash receipts).
- Daily completed free-usage events.
- Daily paid-generation charge events grouped by recognized model; unknown classifications remain visible.
- Daily payment reconciliation, including duplicate and conflicting/unresolved amount indicators.
- Daily token refunds, kept separate from monetary refunds.
- Daily confirmed cash refunds from the dedicated YooKassa refund ledger, in RUB and grouped by shop.
- Daily provider-cost estimates only where an explicit provider-cost field was recorded; these are not provider invoices.
- Daily provider-reported native usage units (for example, KIE credits) tied to verified task/charge evidence; these are not USD/RUB costs.
- Revenue view separates recorded amounts, tariff-based estimates and unknown amounts. Estimated values must never be presented as booked receipts.

Dates are Moscow calendar dates, with an exclusive end. The database views assume source `created_at` columns are `timestamptz`; verify actual source schema and semantics before staging use.

## Paid-token revenue attribution (staging calculation helper)

`analytics.token_revenue_attribution.attribute_paid_token_revenue` allocates paid top-up receipts to model debits using a separate FIFO queue per canonical billing `user_id`. Top-ups and model debit records require timezone-aware timestamps and a positive integer billing user ID. Debits exceeding the customer's known paid lots remain unattributed; unused paid token balances remain visible.

The calculation accepts explicitly verified token refunds when the caller provides a complete timeline. A full refund must match the original `charge_id` and token count. A different balance owner requires a verified transfer between the debit and refund. For a partial refund across that transfer, the last tokens consumed by the original debit return at their original cost and FIFO position. The unrefunded portion still contributes model revenue. Duplicate and ambiguously ordered refunds are rejected.

`analytics.token_revenue_reconciliation.reconcile_token_revenue` accepts explicit payment IDs and independently verified successful generation records. It reads the applied YooKassa top-up intent and the original token credit, checks the payment reference, billing owner and token quantity, then resolves each generation to an exact negative ledger entry. The staging caller supplies an idle, separately authorized source connection with the necessary read privileges. The queries run in a read-only transaction and the result is for internal reconciliation.

For T-Bank top-ups, pass `tbank_manifest_path` to the FIFO reader or to `read_selected_model_profitability`. The selection requires full ledger-history replay and independent confirmation of zero finalized cash refunds (`expected_refund_ids: []`). T-Bank credits are replayed from their actual credit timestamps. Subscriptions require separate revenue attribution evidence. Model contribution and margin continue to require model-attributed fees, verified provider costs and a common reporting scope.

For generation paths with verified refund reasons, the lookup checks the original balance ledger for a matching reversal by stored reference or the original `meta.ref_tag`. The default selection stops on a linked reversal. In staging, callers can pass `replay_full_history=True` together with every top-up and independently verified generation for each affected balance. The same read-only transaction checks that the recognized events cover every ledger row for the selected owners, that the history runs from zero without a negative balance, and that its closing totals match `bot_user_balance`. Failed or cancelled jobs require a linked full token refund. Credits outside the supported sources, transfers, omitted debits and balance discrepancies keep replay unresolved.

For full-history replay, `verified_bonus_credits` accepts independently verified non-sale grants with `ledger_id`, `user_id`, `tokens`, `reason`, and `credited_at`. Every field must match the ledger. Bonus tokens follow the same chronological FIFO policy, contribute zero cash revenue, and are reported separately from paid and unknown tokens. A paid and bonus credit with identical timestamps for the same owner requires source ordering. The repository confirms that AstraBot calls `grant_welcome_bonus`, but the deployed RPC's ledger write and reason need verification before selecting real welcome credits.

An unambiguous linked Telegram ID with a zero closing balance can be included when every event on both balances is classified. Each balance replays its own credits and debits, in the order they were recorded. A balance transfer remains unresolved until its source, destination, amount and timing can be verified from the ledger.

The standalone FIFO calculation can replay a fully verified balance transfer through `verified_balance_transfers`. It moves the entire remaining source balance, keeping each paid or bonus lot's original acquisition time and value. It rejects a quantity mismatch, ambiguous ordering, incomplete balance history, or a refund held across the move.

The `billing-staging` job in [NABEX Analytics isolated verification](../.github/workflows/nabex-analytics-isolated.yml) provisions a separate PostgreSQL 16 container on each run and deploys [the synthetic billing RPC](fixtures/billing_staging.sql). It calls `public.nabex_balance_merge` using the application signature and deterministic reference. The staged contract records one registry row and a matched debit and credit atomically. The job verifies the transfer and runs FIFO as a read-only role. `replay_staging_merges=True` enables this contract only against `nabex_billing_staging` and requires full-history replay. The live RPC definition still needs independent verification before using transfer replay with real billing data.

On the synthetic stand, cross-balance refunds require evidence identifying the exact original charge. The confirmation transaction locks the refund row and preserves its first charge reference. Conflicting confirmations, including concurrent deliveries, leave the recorded credit intact and block read-only FIFO until the conflict is resolved. A confirmation does not update a token balance.

For YooKassa top-ups, the source connection must also be able to read the monetary refund ledger. Any recorded successful cash refund, including a partial one, leaves the selected token-revenue reconciliation unresolved. Confirming completeness of refunds against YooKassa data is part of the separate cash reconciliation.

`analytics.tbank_receipts.reconcile_tbank_receipts` reads applied T-Bank top-ups and subscriptions for an explicit list of order IDs. Under one read-only source snapshot it matches `nabex_tbank_orders` to the corresponding token credit and converts the original kopeck amount to exact RUB. The internal result provides gross receipts for the selection. Net receipts and model profitability require separately reconciled T-Bank refunds and fees.

Migration `015_tbank_receipts.sql` provides `daily_tbank_receipts`, queried by the admin dashboard and the `tbank_receipts` MCP metric. The report groups applied, ledger-verified orders by Moscow date and reports gross RUB before refunds and fees. MCP applies its existing date window, query budget and five-customer threshold. The billing source schema must already expose `public.nabex_tbank_orders` and the token ledger. Where row-level security is enabled, verify that the dedicated view owner can see a known applied order and its ledger credit through the approved read policy. Verify the aggregate-view owner and reader grants with `010_privilege_audit.sql` after applying the migration in an authorized environment.

`analytics.tbank_cash_reconciliation.reconcile_tbank_cash` accepts normalized finalized refunds and fee rows from verified T-Bank settlement evidence. Each row carries `entry_id`, `order_id`, `bank_payment_id`, `source_ref`, `currency` (`RUB`) and `amount_kopecks` (integer). The order reference can be a bare UUID, `tb-` followed by the UUID, or the bank's `nbx-` followed by the 32 hexadecimal digits. Use stable, unique operation IDs across overlapping exports. A verified set of refund IDs can be empty, while fee coverage requires evidence for each chosen order, including explicit zero fees. The function can produce net receipts for the selected orders when both sources are complete. Calendar settlement and bank-export column mapping require separately verified evidence.

The local import uses a JSON manifest with a nonempty `order_ids` list. Set `refund_files` and `fee_files` to lists of normalized UTF-8 CSV paths relative to the manifest or absolute. The headers are `entry_id,order_id,bank_payment_id,source_ref,currency,amount_kopecks`. Use `expected_refund_ids` and `expected_fee_ids` only for independently verified coverage. An explicit `expected_refund_ids: []` attests that the selected orders have no finalized refunds. Omit an expected-ID field to leave its category incomplete. The importer prints an aggregate JSON result with amounts as decimal strings.

Run the import with `NABEX_TBANK_BILLING_READ_DSN` set to the authorized read-only billing connection that can see the orders and their token credits.

```bash
python -m analytics.tbank_cash_import --manifest settlement.json
```

For the original semicolon-delimited T-Bank settlement register (Windows-1251 or UTF-8), run `python -m analytics.tbank_cash_import --settlement-export register.csv`. The read-only import matches each `Debit` row to an applied NABEX order by its `nbx-` order reference, bank Payment ID and exact gross amount. It verifies the listed transfer against both fee columns and returns aggregate sums by the date in the register. The import exposes only aggregate amounts and dates. Unsupported operation types, including refund rows, stop the import. The listed transfer is evidence from the settlement register. Verification against an actual bank posting requires a separate statement.

Before using the output for booked reporting, verify complete balance history including opening balances, free and promotional credits, token expiry, reversals, chargebacks and cash refunds. Account merges require historical ownership evidence. Reconcile cash refunds separately through the monetary-refund ledger.

## YooKassa refund handling

The webhook recognizes `refund.succeeded` separately from payment notifications. Processing remains feature-gated by `YOOKASSA_REFUNDS_WEBHOOK_ENABLED` and is disabled by default. Until the refund migration has been applied and verified in a disposable/staging database, the endpoint returns a retryable non-2xx response rather than acknowledging and dropping the event.

Refund reconciliation fetches the refund from the originating shop and also fetches its payment to validate live/test and shop metadata. It records the monetary refund idempotently and never changes token balances. A refund's identity, payment, shop, amount and currency are immutable. Stale events cannot downgrade succeeded or canceled status.

`analytics.yookassa_cash_reconciliation.reconcile_yookassa_cash` reads confirmed payment intents and succeeded RUB refunds for explicitly selected originating payment IDs in one read-only transaction. It requires the original shop account and shop ID from the payment intent and checks each refund against that identity and the paid amount. The recorded refund subtotal stays visible. To finalize the cash refund total and net receipts, supply the complete set of successful `(shop_id, refund_id)` pairs from independently verified shop data for the same payment selection and snapshot. An independently verified empty set means zero refunds. This reconciles a selection of originating payments and their returns, while the existing daily cash-refund view reports by refund date. The staging connection needs explicitly scoped access to these source records.

Supply a separately authorized `fee_connection` to read normalized payment fees from the staging import store. The reader matches each fee to the selected payment, shop account and RUB currency, rejects duplicates across imported documents, and applies the existing explicit conversion-evidence rules. Supply the complete `expected_fee_ids` from independently verified statements for the same payment selection to finalize fees. Cash after fees is available only when both refunds and fees are verified. Results are grouped by the original shop ID. Fees remain at the payment/shop level.

## Read-only MCP

- Local prototype: stdio transport.
- Remote prototype: Streamable HTTP with JWT validation, HTTPS issuer/resource/JWKS configuration and required `analytics:read` scope.
- Only aggregate `get_clients` and allowlisted `get_metrics` tools are exposed.
- The remote server requires an external OAuth authorization server; credentials and JWKS configuration must be provisioned outside Git.
- The reader role must be a dedicated, non-superuser, non-owner login with no inherited privileges, no RLS bypass, no raw-table access and SELECT only on individually approved views. Views must be owned by a separate non-login role with only required source-table SELECT grants; verify view-owner privileges and view security semantics in staging, because ordinary PostgreSQL views can execute with owner privileges.

## Staging checklist — approval required

1. Run the [source schema preflight](source_schema_preflight.sql) on staging before applying the analytics migrations. Review its findings, then verify the source timestamp conventions and financial definitions against the staging data.
2. Apply SQL only to a disposable PostgreSQL database first; run all integration tests, including duplicate/refund idempotency and permission-denial tests.
3. Provision a dedicated `NOINHERIT`, non-superuser, `NOBYPASSRLS` reader login outside this migration. Grant only schema usage and SELECT on approved aggregate views.
4. Audit inherited, PUBLIC, base-table, schema and function privileges. Confirm raw customer rows and all writes are denied.
5. Reconcile gross receipts, cash refunds, token refunds, payment fees, provider costs and operating expenses against authoritative source records. Keep unknown amounts explicit.
6. Configure OAuth issuer, resource audience, JWKS endpoint and the read-only database DSN in the deployment platform without exposing secrets.
7. Enable refund webhook processing only after the migration and staging verification are explicitly approved.
8. Prepare deployment and rollback instructions. Do not deploy or change production configuration without separate approval.

No production migration, Supabase change, Render change, deployment, real payment or live generation is authorized by this prototype.


## Unified provider evidence reconciliation (read-only prototype)

`analytics.provider_evidence_reconciliation.ingest_provider_snapshot` is an allowlisted dispatcher for explicit durable snapshots from Seedance 2.5, Kling 3.0 KIE, Kling Turbo, workspace music (SunoAPI/PiAPI), Wan 3.0, and completed Veo 3.1 Fast Relax tasks with provider-reported KIE usage. It also supports the Nano Banana 3 image queue through its dedicated submission and provider-usage Redis keys. The caller must obtain Redis job/state snapshots through a separately authorized read-only Redis client and pass them in; the dispatcher itself does not scan Redis, open connections, call provider APIs, or write to billing/Supabase.



For Nano Banana 3, the explicit `nano_banana_3` route requires `queue_name='workspace_nano_banana3'` and reads exactly two keys with `GET`: `astrabot:nb3:submission:<generation_id>` and `astrabot:nb3:provider_usage:<generation_id>`. It does not scan Redis or mutate the queue. The provider-usage snapshot must be a successful KIE `nano-banana-3` task, and its task ID must match the saved submission fence (`task:<task_id>` or `terminal`). The adapter verifies the exact original `nano_banana_3` debit, token amount, provider/model, resolution, origin and request fingerprint through the separate read-only ledger connection before writing the append-only task and optional native `kie_credit` evidence through migrations 005/006/014. If KIE does not report `creditsConsumed`, only the task evidence is stored and usage/cost remains unknown. The route is an explicit reconciliation capability only: no worker, scheduler or production path invokes it automatically.

For ordinary Redis-backed submission routes, import is rejected unless the reliable-state snapshot contains a provider task ID and the confirmed `provider_running` phase. Veo 3.1 Fast Relax is a separate completed-task route: it requires the persisted `provider_usage` tuple, matching task ID, `provider_succeeded`/`completed` phase and completed terminal state. The dispatcher also requires the original internal job and charge references. The route-specific adapters independently validate the exact debit reason and provider metadata through the separate read-only ledger connection before appending evidence to the isolated analytics store. Wan 3.0 is handled through its existing task mapping on the original ledger debit.

The async `ingest_provider_snapshot_from_redis` entrypoint is a read-only per-job collector:


Financial CSV parsers remain pure/in-memory. For explicit persistence into the isolated analytics staging database, `analytics.financial_import_store.persist_financial_import` stores normalized provider-cost and payment-fee rows through migration `008_financial_import_store.sql`. The raw source bytes are SHA-256 fingerprinted; document-name/content changes and entry-ID/payload changes are rejected, identical replays are idempotent, and the tables are append-only. The caller owns the database transaction and connection. Migration 008 is preparation only: do not apply it to Supabase or production without separate approval and a dedicated staging ingestion role.
`ingest_provider_snapshots_batch_from_redis` composes that exact per-job GET collector with the bounded async batch runner. It accepts only caller-supplied job snapshots (route, queue, job, observation timestamp, optional model), uses injected Redis/ledger/analytics connections, and retries only timeout/connection errors. It does not discover jobs or scan queues; invalid snapshots are reported per item. This remains an operator-invoked prototype, not an always-on production ingestion service.
 the caller injects an already-authorized Redis client, an explicit queue name, and the original job snapshot. It performs one exact reliable-state `GET` (never `SCAN`, `SET`, `DELETE`, or queue acknowledgement), then delegates to the allowlisted route adapter. Its key format follows `REDIS_RELIABLE_STATE_PREFIX` (default `astrabot:jobstate`). Wan 3.0 continues to use its ledger mapping and does not require Redis. The adapters resolve the original debit on a separate read-only ledger connection and persist the immutable evidence mapping/status event into the append-only analytics PostgreSQL journal via the controlled database function. The five covered worker queues retain terminal reliable state for 30 days after ACK, providing a bounded reconciliation window. A continuously running scheduler, credentials provisioning, monitoring, retries and production wiring are still outstanding; no live ingestion is enabled.

The bounded runners in `analytics.provider_evidence_batch` provide synchronous (`reconcile_provider_evidence_batch`) and asynchronous (`async_reconcile_provider_evidence_batch`) processing for caller-supplied snapshots. The async variant awaits Redis-backed collectors/importers and optional retry callbacks, with the same maximum batch size, transient-error retry classification, and per-item outcome reporting. It does not acquire snapshots, sleep/back off, create clients, schedule itself, or enable live ingestion. Because a retry can follow an ambiguous commit, the supplied importer must remain idempotent. This is a safe orchestration primitive for a separately managed collector, not a production scheduler.

This is a reconciliation boundary, not a production scheduler: it is not wired into production workers and does not guarantee historical recovery after Redis state has been deleted. Provider terminal status remains `unknown` until a separate authoritative status source is integrated. Missing or ambiguous source data must remain unresolved rather than being inferred as a successful generation or zero cost.

## Provider cost evidence import (read-only prototype)

`analytics.provider_cost_import.parse_provider_cost_csv` parses a normalized CSV export into validated in-memory records. It does not call KIE/Suno, access provider credentials, write to PostgreSQL/Supabase, or alter billing.

Required CSV columns:

`entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document`

Optional FX evidence must be supplied as a complete set:

`rate_to_rub,rate_date,rate_source`

Rules:

- Each invoice/usage line needs a stable unique `entry_id`, a model, a generation reference and a source-document reference.
- Amounts must be finite and nonnegative; currency must be a three-letter code.
- FX is never fetched or guessed. Without complete FX evidence, the line remains `pending` and has no RUB value.
- Duplicate line IDs, conflicting/malformed rows and partial FX evidence are rejected.
- The parser keeps provider/model/generation linkage so a later reconciliation can detect unallocated or unmatched costs.

This is an import boundary, not a live vendor integration or persisted cost ledger. Actual KIE/Suno exports must be mapped to this normalized format only after their official report fields and billing semantics are verified. Persistent storage, vendor API polling, and any Supabase schema changes remain separate work requiring explicit approval.


## Payment processor fee evidence import (read-only prototype)

`analytics.payment_fee_import.parse_payment_fee_csv` accepts normalized fee exports with stable fee ID, payment ID, shop account, amount, currency, charge date and source-document reference. Optional FX evidence is accepted only as a complete rate/date/source triple.

`summarize_payment_fees` deduplicates fee IDs and reports totals by shop account. If any fee lacks complete FX evidence, the overall total and affected shop total remain unavailable rather than treating an incomplete subtotal as final.

This is an in-memory import boundary only. It does not call YooKassa, infer fees from published tariffs, read credentials, persist records, or modify payment/token balances. The actual provider report format and meaning of each fee field must be confirmed against an official statement before mapping a real export.


## Selected-source cash statement (staging)

`analytics.financial_reconciliation.reconcile_selected_cash_statement` combines selected receipts, cash refunds and fees with reconciled provider invoices and caller-supplied evidence of settled operating expenses and taxes. Pass `payment_ids` for YooKassa, `tbank_manifest_path` for T-Bank, or both when their selections cover the same independently verified scope. The report includes a subtotal per payment processor. A combined component is available only when that component is verified for each selected processor. Operating expense and tax entries require a `source_document`, an `entry_id` and an `amount_rub`. A document entry cannot count in both categories. An explicitly verified empty collection means zero outflow; a missing collection remains unavailable.

For original T-Bank register CSV files, pass `tbank_settlement_paths` in place of `tbank_manifest_path`. The report includes gross payments and both types of listed fees, with the original aggregate and date breakdown in `tbank_register`. Refund coverage and the refund-dependent totals remain unavailable for this source. Supplying both T-Bank input forms for the same report is rejected to avoid counting the same operations twice.

Cash surplus after tax and its share of net receipts require complete components and a `verified_scope_ref` from the external reconciliation. The reference attests that the supplied selections cover the same cash reporting scope, including settlement of provider invoices. The reader accesses selected sources in separate read-only transactions; it does not derive a calendar reporting period or verify the external scope by itself. Use a consistent frozen export or reconciled snapshot for staging comparisons.

`analytics.calendar_cash_statement.calendar_cash_statement` builds a separate calendar report from complete, independently verified settlement exports for each cash category. Each export declares `coverage_start`, exclusive `coverage_end`, a `source_ref` and its `entries`. Settlement entries carry a stable, namespaced `event_id`, `amount_rub` and either timezone-aware `posted_at` or independently verified `posted_date_msk`. The report uses Moscow calendar dates and an exclusive end. Posting dates determine the periods for both the payment and its refund, even when those periods differ. Do not substitute intent application time, refund creation time, or an invoice's incurred date for a settlement date. A fully covered source with no postings contributes zero; a missing or partially covered source keeps that component and the final surplus unavailable.

The local CSV entry point builds the same report from a JSON manifest and normalized, independently verified exports. Use one manifest object per category, with `coverage_start`, exclusive `coverage_end`, `source_ref`, and `files` (one or more local CSV paths, relative to the manifest or absolute). The CSV headers are `event_id`, `amount_rub`, and `posted_at` or `posted_date_msk`. Both date columns are allowed if each row fills exactly one. A header-only CSV represents a verified export with zero entries. Omit a category when its evidence is unavailable. The command prints JSON with monetary amounts represented as decimal strings and leaves the source files untouched.

```bash
python -m analytics.calendar_cash_import --manifest manifest.json --start 2026-04-01 --end 2026-05-01
```

`analytics.yookassa_registry.parse_yookassa_registry` accepts the documented Russian customizable RUB payment and refund CSV reports that include control totals. It validates the shop ID, row count and control sums, and keeps only operation identifiers, amounts, and timestamps needed for reconciliation. The difference between gross and net payment amounts is the observed withholding. The reports describe successful operations, and their payment and refund timestamps have their own semantics. [YooKassa report formats](https://yookassa.ru/docs/support/merchant/payments/reports/reports-new)

`build_yookassa_settlement_entries` requires separately verified posting evidence for each receipt, refund and nonzero withholding. The evidence is keyed by `yookassa:<shop_id>:<payment|refund|withheld>:<operation_id>` and must supply a source reference, matching RUB amount and verified posting date or timestamp. Registry dates are kept as operation dates. Export coverage still needs to be established independently, including any additional methods of payment and any multipart or retried deliveries. [YooKassa daily reports](https://yookassa.ru/developers/payment-acceptance/after-the-payment/reports)

`analytics.yookassa_payout_reconciliation.reconcile_yookassa_payouts` matches a selection of parsed registries to verified payout detail and bank postings. Each payout detail supplies `shop_id`, `payout_id`, `source_ref`, and the member `payment_ids` and `refund_ids`. Each bank posting supplies the same shop and payout keys, a globally namespaced `bank_entry_id`, a `source_ref`, signed `amount_rub`, and `posted_at` or `posted_date_msk`. The bank amount must equal gross payments less withholdings and refunds, and each bank row and registry operation is used once. A separately posted refund may be matched to a bank debit. Entries are dated from the matched bank posting and retain both source references. This stage accepts only explicitly linked nonzero bank postings. The caller still verifies overall source coverage before using the entries in a calendar report.

The calendar command also accepts `--yookassa-payouts payouts.json`. The payout manifest names the raw Russian operation CSVs in `registries` (each with `file`, `kind` of `payments` or `refunds`, and `shop_id`), and points to two normalized local files:

- `allocations_file` has `shop_id,payout_id,source_ref,kind,operation_id`, one row per movement. Its `kind` is `payment` or `refund`.
- `bank_postings_file` has `shop_id,payout_id,source_ref,bank_entry_id,amount_rub` and the posting date columns used by the regular calendar importer.

Paths are relative to the payout manifest or absolute. Its `coverage` declares `coverage_start`, exclusive `coverage_end` and `source_ref` for each included category. The command combines the reconciled YooKassa categories with other verified sources supplied by `--manifest`. Each category in a report must come from one manifest. Omit `--manifest` to report only the YooKassa categories, with other components unavailable.

```bash
python -m analytics.calendar_cash_import --manifest other-sources.json --yookassa-payouts payouts.json \
  --start 2026-04-01 --end 2026-05-01
```

## Model-level profitability (evidence-gated prototype)

`analytics.model_profitability.calculate_model_profitability` accepts independently sourced revenue, provider-cost and payment-fee rows only when each row is explicitly attributed to a model and has a stable source ID. Amounts must already be evidenced RUB values. Duplicate IDs and malformed or negative amounts are rejected.

The calculation returns contribution and margin only when all three sources are supplied and the model has attributable revenue and provider cost, with no missing amounts. A verified empty fee export contributes zero; an unavailable fee source keeps the result incomplete. Shared payment fees must not be allocated to models without source evidence.

The internal `read_selected_model_profitability` reader accepts `payment_fee_entries` with `fee_id`, `payment_id`, `charge_ref`, `model`, `source_ref` and `amount_rub`. Supply `expected_payment_fee_ids` from independent evidence covering the same selection. Each fee needs a matching payment, charge and model in a complete FIFO replay. T-Bank payment IDs use the `tb-<order UUID>` form. A documented empty fee selection requires both empty lists. Verified fees appear as a component of the result, while contribution still requires independent verification of the full reporting scope.

Pass timezone-aware `datetime` values as `reporting_start_at` and `reporting_end_at` to select an end-exclusive generation window. Include the historical billing records needed for full replay. Opening top-ups and earlier debits determine FIFO value, while amounts and source matching use ledger debits in the selected window. The result labels the window in Europe/Moscow. This selection uses generation debit dates. Cash settlement reporting uses bank posting dates.

This is a tested calculation module, not yet a production admin API or dashboard integration. Existing aggregate payment and generation views do not prove a payment-to-generation/model relationship, so current aggregate revenue must not be presented as actual model revenue. Until that linkage exists, per-model profitability remains unavailable rather than estimated as fact.


## Token-ledger usage semantics

The `daily_paid_generations` view is a ledger charge-event report, not a count of provider jobs confirmed as completed. Negative token-ledger rows are classified by reason/model/provider metadata; positive refunds are excluded from charge-event counts. In particular, Kling uses a `kling_hold` debit when a job is created and a `kling_rollback` credit if the provider job fails. The hold is therefore one charge event; its rollback is not a second generation and does not erase the historical debit event.

The dashboard labels this metric as token charge events to avoid presenting it as successful completed generations. A true completed-generation metric requires joining the provider job/generation status source to its stable charge reference. Until that relation is verified end-to-end for each provider, do not relabel charge events as completed jobs or infer model revenue from them.


### Payment-fee attribution boundary

A processor fee is natively tied to a payment ID and shop account, not to an AI model or generation. A payment-to-model link must be established from source records before any model-level fee can be reported. The current fee CSV importer validates fee-to-payment references, shop and currency; it does not establish a payment-to-generation/model link.

Do not allocate a shared payment fee pro rata by token usage, generation count, revenue share, or tariff unless the business explicitly approves an allocation policy and the required source evidence is available. Until then:
- show processor fees at the payment/shop aggregate level only;
- keep per-model payment fees and contribution unknown when attribution is incomplete;
- treat an explicitly verified complete empty fee export differently from a missing export;
- do not infer zero fees for a model merely because no row for that model appears in a partial export.

The provider-cost importer requires a `generation_ref`, but that alone does not prove a successful generation. Reconcile it against the provider job status and the platform's stable charge reference before calling it a completed-generation cost.


### YooKassa receipts are token-sale revenue, not model revenue

The existing payment-intent flow records a YooKassa `payment_id`, user, token quantity, RUB amount, payment type and optional plan metadata before returning the checkout URL. The ledger records positive token-credit events keyed by payment metadata/reference. These records establish a token purchase and its cash receipt; they do not, by themselves, identify which later AI generation consumed those tokens.

Do not attribute the entire top-up or subscription receipt to the model that happens to be used next, and do not infer model revenue from a negative token charge alone. Model-level revenue requires an explicit, approved revenue-recognition/allocation rule (for example, a defined token value basis) plus a traceable consumption ledger linking the token debit to a provider generation. Until that rule and link are verified, report YooKassa receipts at the payment/shop aggregate level and keep per-model revenue/profitability unavailable.


## Provider cost-to-generation reconciliation (read-only prototype)

`analytics.provider_cost_import.reconcile_provider_costs` joins normalized provider invoice lines to independently supplied generation records and token-debit ledger records. A line is accepted only when the generation reference exists, provider and model agree, the generation status is successful, and the generation's stable charge reference resolves to a negative token-ledger debit. Duplicate source references, missing joins, failed/pending jobs, mismatched provider/model and non-debit ledger rows are reported or rejected rather than silently counted.

The function is pure in-memory validation: it does not query KIE/Suno, read credentials, write to PostgreSQL/Supabase, or populate the admin dashboard. Each source must be supplied independently; a missing source remains unavailable, not an empty export. RUB totals remain unavailable if any accepted line lacks complete FX evidence or any cost line cannot be reconciled. The provider's actual task/job export and the platform's charge-reference export must be mapped and verified before using this boundary with real data.

`analytics.provider_cost_reconciliation.reconcile_imported_provider_costs` reads selected staging invoice documents and provider-scoped task evidence. It matches one original negative ledger debit with the exact charge reason and computes RUB from the stored FX evidence. Conflicting latest observations keep the job status unresolved. To finalize the cost of the selected invoices, the caller supplies the complete entry ID set from the provider exports and independently authorized read-only staging and ledger connections. A token refund does not remove a provider invoice charge. Lines for unsuccessful jobs, missing FX or ambiguous debits keep the total unavailable. This is a staging reconciliation for the selected invoices.


### Exact token-debit reason matching

Provider-cost reconciliation requires each generation evidence record to name both its stable `charge_ref` and the exact expected `charge_reason`. The matched ledger row must have that same reason and a negative token delta. A refund row, an unrelated debit sharing a reference, or a row with a different billing reason is not accepted as the generation charge. Provider-specific source adapters must derive the expected reason from the actual billing path, not infer it from the display model name.


## Existing AstraBot provider-source audit (2026-12-06)

The current source code was inspected before attempting any live adapter wiring:

- Seedance 2.5 creates a stable internal `job_id` and separate `charge_ref_id`; its billing reason is `seedance25_video`. KIE returns a provider `taskId`. These identifiers must remain distinct. The importer needs a persisted mapping between provider task ID, internal job ID and charge reference before matching an invoice line.
- The Seedance worker captures KIE task IDs in a worker-local callback. That callback alone is not a durable analytics source. Do not treat a worker-local variable or internal queue `job_id` as the provider invoice generation reference.
- Kling variants use distinct billing reasons, including `kling3_kie_create`, `kling3_create`, and `kling3_turbo_create`; job payloads carry a `charge_ref_id`. Generic Kling hold/rollback paths are separate and must not be conflated with successful provider jobs.
- SunoAPI callbacks contain `task_id` and signed user/chat context. The billing helpers `charge_suno_generation` / `refund_suno_generation` exist, but the inspected callback handler does not itself persist a task-to-charge mapping. Do not infer one from user ID, callback time, or model label.

Live KIE/Kling/Suno adapters are therefore not yet connected to an authoritative persisted generation-to-ledger evidence source. The pure reconciliation function is a validation boundary only. The next safe implementation must add or identify a durable, read-only evidence source for each provider, preserving the original billing reference and exact charge reason. Any change to production billing, database schema, Supabase, provider credentials or deployment remains out of scope and requires separate approval.


### Provider evidence normalization contract

`analytics.provider_evidence.build_generation_evidence(provider_task, submission)` accepts two independent records: the provider's persisted task result and AstraBot's original submission/billing metadata. It keeps three identifiers separate: the provider task ID as `generation_ref`, AstraBot's internal `job_id`, and the original token-ledger `charge_ref_id` plus exact `charge_reason`. It rejects missing fields and provider/model disagreement between the records. The helper is pure normalization only: it does not fetch provider status, persist Redis/PostgreSQL records, or make an incomplete source authoritative. An adapter may call it only after reading both records from a durable source.


### Append-only provider evidence persistence boundary

`analytics.provider_evidence_store.persist_generation_evidence` writes to the staging tables only through a caller-supplied database connection; it never opens a connection or selects credentials itself. The caller must use a dedicated ingestion role on an isolated analytics staging database and own the transaction. Exact replays are idempotent, while reuse of a provider task ID or token charge reference with different metadata raises `EvidenceConflictError`. Status observations are appended with an idempotency key. The module is not wired into AstraBot workers, the production billing path, or the read-only MCP service. PostgreSQL integration tests exercise replay and conflicting charge-reference rejection.


### Follow-up audit: active Seedance KIE callback is not durable evidence

A direct import/call-path check on `feature/nabex-analytics` found an important distinction that must be preserved before building a live adapter:

- `worker_gen.py` imports the active `run_seedance_kie_* ` functions from `seedance_kie.py`, not the separate `seedance_25_kie.py` module.
- In the active worker path, `_remember_seedance_kie_task_id` only assigns a worker-local variable. It does not write the task ID to Redis, PostgreSQL, or a durable analytics table.
- The active `seedance_kie.py` helper `_notify_task_id` catches callback exceptions, logs them, and continues. It therefore does not guarantee durable task-ID persistence.
- The separate `seedance_25_kie.py` helper retries its callback until it succeeds, but the inspected active `worker_gen.py` does not import that module. Its stronger callback contract must not be assumed to apply to the active worker.
- The active worker's failure refund path uses `add_tokens(..., reason="seedance_video_refund", meta={...})` without passing the original charge `ref_id`. That makes a deterministic generation-to-original-charge join unavailable from that refund call alone.

This means a KIE task ID observed in the worker is not currently a durable, authoritative analytics source. Do not mark Seedance KIE generations as reconciled or use them in actual per-generation provider-cost/profit calculations until the active path stores a stable task-to-job-to-original-charge mapping and the refund path retains the original charge reference. Implementing that write in the live worker or changing token billing/refunds would cross into the protected production billing path and remains out of scope without separate approval.


### Follow-up audit: Suno integration and billing-reference semantics (2026-12-06)

A source-level review found multiple Suno-related clients in this repository. They must not be treated as one interchangeable provider path:

- `sunoapi_client.py` calls the direct SunoAPI service, requires a callback URL, returns `data.taskId`, and exposes a `record_info(task_id)` polling fallback.
- `app/services/sunoapi_client.py` is a separate service client for the same API family. It returns the raw create response and exposes `get_music_details(task_id)`.
- `piapi_suno.py` calls PiAPI's task API and returns a PiAPI task object with its own task identifier. A PiAPI task ID is not a SunoAPI task ID.
- `billing_db.py` defines `charge_suno_generation` with ledger reason `suno_generation` and `refund_suno_generation` with reason `suno_refund`. Both accept the same caller-supplied `ref_id`.

Important billing detail: `billing_db.add_tokens` normalizes a non-UUID `ref_id` into a generated UUID and preserves the original value as `meta.ref_tag`. Analytics joins must therefore use the actual persisted ledger reference semantics (UUID `ref_id` plus `meta.ref_tag` when present), not assume an arbitrary string passed by the caller is stored verbatim in `ref_id`.

The source review did not establish a durable mapping from any of these Suno provider task IDs to the original `suno_generation` ledger debit. A client returning a task ID is not proof that the mapping was persisted. Nor does the presence of a refund helper prove that every callback/error path invokes it exactly once.

Safe adapter contract:
1. Generate one stable UUID charge reference before charging.
2. Persist the provider family (`sunoapi` versus `piapi`), provider task ID, internal job ID, exact ledger reason, and exact ledger reference separately.
3. Reconcile against the persisted debit with reason `suno_generation`; treat `suno_refund` as a separate positive ledger event linked to the same stable reference.
4. Reject duplicate callbacks and conflicting task/reference mappings idempotently.
5. Keep missing callback/task evidence as unknown; never infer a successful generation from user ID, callback timestamp, or model name.

This remains an audit and integration contract only. No Suno callback handler, billing helper, production ledger, provider credential, Supabase object, or deployed service was modified.


### Persisted ledger-reference resolver

Added a pure analytics helper, `analytics/ledger_reference.py`, which resolves a caller-supplied charge reference against one actual persisted ledger row. It accepts an exact persisted `ref_id`, or an exact original `meta.ref_tag`, and returns only the persisted `ref_id`. Missing rows, missing UUIDs, and mismatches are rejected rather than guessed.

Unit tests cover both accepted match forms and invalid/missing evidence. This helper is not wired into production billing, provider callbacks, or an active Worker. A future reconciliation reader must fetch the authoritative ledger row first and call this resolver before joining generation evidence.


### Mandatory ledger proof at the evidence-store boundary

The staging persistence function `persist_generation_evidence` now requires a caller-supplied `ledger_row`. It resolves the submitted charge reference against that exact persisted row before writing provider-generation evidence. A caller cannot persist a provider-task/charge mapping merely by supplying a plausible string identifier.

The store still does not query billing tables itself, open connections, or run inside active workers. A future authorized reconciliation reader must fetch a row from the authoritative ledger and pass that row to the staging writer. A mismatch fails closed before any evidence insert. PostgreSQL integration coverage includes this rejection case.


### Narrow read-only lookup of authoritative token charges

`analytics.ledger_lookup.fetch_persisted_ledger_evidence` is a separate reconciliation helper for the future ingestion boundary. It accepts a caller-supplied database connection and never opens credentials or connections itself. Its query is parameterized and projects only `ref_id`, `reason`, `delta_tokens` and `meta`; it matches either the exact persisted UUID or the original `meta.ref_tag`, rejects missing/ambiguous matches, verifies the exact expected charge reason and requires a negative token delta. The transaction is explicitly read-only with a short statement timeout.

This helper is not registered as an MCP tool and is not connected to the public analytics reader. A future ingestion worker must use a separate, narrowly scoped database identity; do not reuse the MCP reader login or grant the MCP role access to `public.bot_balance_ledger`. The current helper is a boundary and testable lookup primitive, not a live provider adapter or production integration.


### Historical Seedance 2.5 task-ID callback audit (superseded)

The focused `tests/test_seedance25_task_id_persistence.py` test imports the helper in `seedance_25_kie.py` and verifies retry/cancellation behavior in isolation. At the time of the original audit, this test did not prove that the active Telegram worker consumed the reliable queue or resumed KIE tasks after a restart. That gap prompted the dedicated Telegram reliable worker and processor implementation described in the current status section below. The original helper test remains useful, but it is no longer the only Seedance worker coverage.


### Historical Seedance 2.5 Telegram queue-consumer audit (superseded, 2026-12-06)

A follow-up repository-wide path audit found a more fundamental integration gap than task-ID persistence:

- The Telegram submission path in `main.py` creates jobs with `type="seedance25_video"` and sends them to the reliable queue named by `SEEDANCE25_QUEUE_NAME` (default `seedance25`) using `enqueue_reliable_submission_job`.
- `worker_workspace_media.py` declares the same `SEEDANCE25_QUEUE_NAME`, but its `main()` starts ordinary list consumers, the dedicated Wan 3.0 reliable slots, and trend/Kling workers. It does not start a reliable consumer for the Seedance 2.5 queue. Its ordinary `_handle()` also has no `seedance25_video` job-kind handler.
- `worker_gen.py` consumes the ordinary generation queue and handles `type="seedance_video"`; the inspected active branch has no `seedance25_video` handler there either.
- The separate trend SQL model consumer supports the `seedance25` model key, but it claims SQL marketplace runs; it is not evidence that it consumes the Telegram Redis reliable queue.

This was the historical finding that triggered the implementation below. The missing Telegram consumer has since been added to the existing media Worker and covered by worker-level tests. The original findings remain here as an audit trail; they are not the current implementation status.


### Seedance 2.5 Telegram reliable worker — implementation status (2026-12-06)

The Telegram queue-consumer gap identified above has now been addressed in the feature branch:

- `worker_workspace_media.py` starts dedicated reliable-queue slots for `SEEDANCE25_QUEUE_NAME` inside the existing media Worker. It does not add a Render service or alter the deployment topology.
- `app/services/workspace_worker_jobs.py` now has a Telegram Seedance 2.5 processor for text-to-video, image-to-video and Omni Reference jobs.
- The worker persists KIE `taskId` to the Redis reliable-job state and reads it back before allowing provider polling. The state TTL is 30 days. On recovery, the processor polls the same task ID rather than issuing another createTask request.
- Lease heartbeat, stale-job recovery, ACK and shutdown requeue are implemented. The Seedance queue is checked against the project's reserved queues to prevent accidental queue sharing.
- Only an explicit KIE terminal `fail` triggers the existing idempotent Seedance refund path after the original debit amount is verified. Polling/timeouts after task creation remain retryable and are not refunded.
- If createTask was attempted but no task ID could be confirmed, the worker does not blindly retry or refund. It writes a durable Redis `review_required` state with the charge reference and user/chat identifiers, ACKs the stream item only after the state write succeeds, and informs the user to contact support.

**Supabase boundary:** the task-ID recovery state is Redis-only. This implementation does not write task IDs or review markers into `bot_balance_ledger`, add a Supabase migration, or change Supabase schema/data. The existing billing/refund integration is called only by the application processor for a verified terminal failure; no live billing operation was executed during development.

**Verification:** added `tests/test_seedance25_reliable_worker.py` and wired it into the NABEX analytics CI workflow. The test checks dedicated queue registration, lease/ACK/requeue wiring, Redis task-ID persistence/readback, and the terminal-failure versus unknown-submission settlement branches. A successful CI run verifies the branch code only; the worker remains undeployed and no live KIE generation was run.


### Kling 3.0 - New Telegram reliable worker — implementation status (2026-12-06)

A repository audit found that Telegram jobs were sent to `KLING3_KIE_QUEUE_NAME` (default `kling3_kie`) without a matching consumer in the existing media Worker. This has been corrected on the feature branch:

- Telegram submissions now use the Redis reliable stream and a stable UUID charge reference.
- The existing `worker_workspace_media.py` starts dedicated Kling 3.0 - New reliable slots; no additional Render service is required.
- The worker persists and verifies the KIE `taskId` in Redis before polling, heartbeats the lease, resumes known tasks after recovery, and ACKs only after terminal settlement.
- Confirmed provider rejection or terminal failure can refund only after verifying the original charge; the refund ledger reference is checked before crediting.
- Transport failures, HTTP 5xx and unreadable successful createTask responses are treated as unknown submission outcomes. They are not blindly retried or refunded; the job is retained in Redis as `review_required`.
- The authenticated web create route also avoids refunding an uncertain createTask outcome and returns a support reference.

### SunoAPI / workspace music reliable worker — implementation status (2026-12-06)

Workspace music generation now has a dedicated reliable queue, `WORKSPACE_MUSIC_QUEUE_NAME` (default `workspace_music`), consumed inside the same existing media Worker:

- The workspace music route enqueues jobs into a Redis reliable stream using a stable UUID charge reference. Legacy list-queue music jobs are forwarded into that stream before processing.
- When SunoAPI or PiAPI returns a task ID, the worker stores both `task_id` and provider backend in Redis and verifies the state before polling. The existing music-generation row is also updated with the already-supported provider task field; no table or schema change is introduced.
- After worker recovery, polling resumes the same provider task ID. A known task timeout, polling error, or delayed track metadata does not trigger a replacement generation, provider fallback, or refund.
- Provider fallback is allowed only after an explicit terminal failure or a definite pre-submission rejection. An ambiguous createTask response is recorded as `review_required` and is not automatically retried or refunded.
- A terminal failure after all configured providers have been exhausted uses the original charge reference and checks for an existing refund before crediting.

**Infrastructure and data boundary:** all three reliable queues (Seedance 2.5, Kling 3.0 - New, workspace music) run inside the existing `worker_workspace_media.py` process. No Render service, deployment, Supabase migration, new Supabase object, or live provider generation was created during this work. The code updates existing workspace generation records only when the application is running; no production data was changed by these development steps.

**Verification:** `tests/test_kling3_kie_reliable_worker.py` covers the Telegram queue consumer, Redis task-ID recovery, terminal refund checks and unknown submission behavior. `tests/test_workspace_music_reliable.py` covers SunoAPI task resume, pending-task retry, unknown submission handling, and Redis persistence of task ID plus backend. The full CI run is the final authority for the latest branch head; passing focused tests alone does not mean the worker has been deployed.


### Kling 3.0 Turbo Telegram reliable worker — implementation status (2026-12-06)

The Telegram Kling 3.0 Turbo path had refunded tokens for any exception, including failures after a KIE task may already have been accepted. It also used the ordinary media list queue without task-ID recovery. The feature branch now:

- Enqueues Telegram Turbo jobs into a dedicated Redis reliable stream, `KLING3_TURBO_QUEUE_NAME` (default `kling3_turbo`), consumed inside the existing media Worker. Legacy list-queue entries are forwarded into the reliable stream.
- Uses a stable UUID charge reference and checks the original charge plus any prior refund before issuing a credit.
- Persists and verifies the KIE `taskId` in Redis before polling, resumes that same task after recovery, and uses lease heartbeat, stale-job recovery, ACK and shutdown requeue.
- Treats ambiguous createTask transport/HTTP 5xx/unreadable-response outcomes as `review_required`, without blind replay or automatic refund.
- Treats known-task polling timeouts/errors as retryable; only an explicit terminal provider failure enters the refund path.

Coverage is in `tests/test_kling3_turbo_reliable_worker.py`, including task-ID recovery, Redis persistence, unknown submission, pending task, and verified terminal refund. This remains feature-branch code only; no deployment or live generation was performed.

## Provider evidence ingestion boundary

`analytics.provider_evidence_pipeline.ingest_provider_generation_evidence`
is an explicit staging ingestion entry point. It resolves the submitted charge
reference through a separate read-only ledger connection, then persists the
provider-task mapping and append-only status observation in one analytics
transaction. It is not imported by or wired into AstraBot workers.

The persistence operation is delegated to
`nabex_analytics.persist_provider_generation_evidence`, a
`SECURITY DEFINER` function with a fixed search path. The function owns the
idempotency/conflict check and both inserts. An application ingestion role
should receive only schema USAGE and EXECUTE on this exact function; it must
receive no direct SELECT, INSERT, UPDATE, DELETE, TRUNCATE, or ownership
privileges on either evidence table. The function owner must be a trusted
migration/DBA role, not the application role.

The ledger connection uses a separate role with SELECT only on the minimum
ledger columns. The analytics reader remains denied access to the evidence
tables. CI exercises this split using disposable PostgreSQL roles, checks the
privilege boundary, and runs an end-to-end ingestion/replay through the
pipeline. Production/staging connection provisioning and worker integration
remain separate approval-gated steps; no credentials, production schema, or
worker behavior are changed by this prototype.


### Provider evidence timestamp semantics

The provider-evidence pipeline preserves two different times and must not conflate them:
- `source_recorded_at` is read from the original token-debit row's `created_at` value using the read-only ledger connection.
- `observed_at` is the time the provider callback or poll result was observed and is stored in the append-only status-event history.

The ingestion role has schema USAGE and EXECUTE only on the guarded `SECURITY DEFINER` persistence function. It does not receive direct table SELECT or INSERT. The ledger lookup role is separately limited to the required ledger columns, including `created_at`.


### Wan 3.0 read-only ledger adapter

`ingest_wan3_provider_generation_evidence` imports a KIE task mapping only when the original `wan3_video` debit contains all three durable metadata values: `provider_task_id`, `wan3_job_id`, and `model`, and `provider` is exactly `kie`. It never calls KIE, changes Supabase, updates the billing ledger, or reads provider credentials. Because the existing ledger mapping does not prove a terminal provider result, the adapter records status as `unknown`; it does not infer success or failure. It writes only to the isolated analytics staging database through the existing guarded persistence function.


### Seedance 2.5 Redis-to-ledger adapter

The current Seedance 2.5 reliable worker intentionally persists the KIE `taskId` in Redis reliable-job state and does not patch the Supabase billing ledger. The explicit `ingest_seedance25_provider_generation_evidence` adapter therefore requires the caller to supply the recovered Redis `task_id`, internal `job_id`, model, and original `charge_ref_id`. It independently resolves the original `seedance25_video` debit through the read-only ledger connection and requires `meta.provider_kind=seedance25`. It writes only to the isolated analytics store. Since a Redis task ID alone does not establish a terminal KIE result, the imported status remains `unknown` until a separately verified provider status is ingested. This adapter is not imported by production workers and does not enable live ingestion.


### Kling 3.0 Redis-to-ledger adapters

`ingest_kling3_kie_provider_generation_evidence` and
`ingest_kling3_turbo_provider_generation_evidence` join caller-supplied task
IDs recovered from the respective reliable Redis queues to their original
KIE token debits. Each adapter enforces its exact ledger charge reason and
provider/model metadata before writing to the isolated analytics staging
database. The adapters never write to Redis, Supabase, or the billing ledger.
A Redis task ID alone does not prove a terminal provider result, so imported
status remains `unknown`. These are explicit ingestion functions and are not
wired into production workers.


### SunoAPI workspace music Redis-to-ledger adapter

`ingest_sunoapi_workspace_music_provider_generation_evidence` joins a
caller-supplied SunoAPI task ID and reliable-queue job ID to the original
`workspace_music` debit. It requires the exact charge reason and verifies
the existing ledger metadata identifies `origin=workspace_music`,
`ai=suno`, and `backend=sunoapi`. The current billing metadata does not
contain the selected Suno model or queue job ID, so those remain explicitly
caller-supplied evidence rather than ledger-verified fields. A recovered task
ID does not prove a terminal provider result; status remains `unknown`.
The adapter writes only to the isolated analytics store and is not connected
to production workers. It performs no Redis, Supabase, or billing writes.


### PiAPI workspace music Redis-to-ledger adapter and backend routing

`ingest_piapi_workspace_music_provider_generation_evidence` imports a
caller-supplied PiAPI task ID and reliable-queue job ID, verifies the original
`workspace_music` debit, and checks `origin=workspace_music`, `ai=suno`,
and the original backend selection (`auto` or `piapi`). The actual provider
must independently be `piapi` in the Redis task state. This distinction is
required because the initial debit is recorded before an `auto` provider
fallback resolves. The SunoAPI adapter applies the corresponding checks for
an actual Redis backend of `sunoapi`, and accepts an original ledger backend
selection of `auto` or `sunoapi`.

Neither adapter claims the ledger stores the selected model or internal queue
job ID; those are caller-supplied task evidence. Both preserve status as
`unknown` until a separately verified provider terminal result exists.
Both are explicit analytics-ingestion functions and are not wired into
production workers. No Redis, Supabase, or billing writes are performed.


### Explicit workspace music Redis reconciliation entry point

`ingest_workspace_music_redis_state` accepts a job payload and a reliable
Redis state snapshot supplied by an authorized caller. It validates the
internal job ID, generation ID, original charge reference, selected Suno AI,
provider task ID, actual backend, and `provider_running` phase before
dispatching to the SunoAPI or PiAPI evidence adapter. This handles the
important distinction between the original `auto` billing selection and the
actual backend recorded in Redis.

The entry point does not connect to Redis or open database connections. The
caller must supply a read-only ledger connection and a separate analytics
ingestion connection. It is not imported by or wired into production workers;
it is an explicit reconciliation boundary, with tests for both provider
routes and rejected/incomplete Redis states.


### Provider-reported usage evidence (migration 014; staging only)

KIE Veo 3.1 task details include the provider-reported `creditsConsumed` value. The reliable worker stores that exact native credit count with its provider task ID, model tier and requested resolution in Redis reliable state for 30 days. The operator-invoked `veo31_fast_relax` reconciliation route validates the completed Redis snapshot against the original `veo31_fast_relax_video` ledger debit and appends the usage to `provider_generation_usage_evidence` through a guarded database function.

Migration `014_provider_generation_usage_evidence.sql` creates an immutable usage journal and `daily_provider_usage` aggregate view. The view contains provider/model/resolution/unit, task count, native usage total and canonical distinct-customer count; it does not expose task IDs, job IDs, charge references or prompts. The read-only `provider_usage` metric is available to the admin analytics API and MCP only after the staging migration and least-privilege view grant. Migration `016_provider_usage_list_rate_estimate.sql` adds a separately labelled `estimated_cost_usd_list_rate` column using KIE's published base rate of approximately $0.005 per credit (snapshot dated 2026-12-12, also exposed as `list_rate_snapshot_date`). This is a list-rate estimate only: it excludes top-up bonus credits and is not actual booked cash cost or a RUB conversion. The admin/MCP metric reads the new aggregate-only view after both migrations are applied.

KIE credits are not automatically converted to USD/RUB. That requires an independently verified account credit purchase/top-up record to determine the effective cash price per credit. SunoAPI.org account balance is available through a read-only probe, but its reviewed generation/status API does not expose per-task consumed credits; account-wide balance changes are not allocated to concurrent jobs.

This is an explicit staging reconciliation adapter, not an always-on worker integration. It does not scan Redis, write to Redis, modify the billing ledger, change Supabase or deploy anything.

### Aggregate provider evidence dashboard metric

Migration `sql/007_provider_evidence_aggregate.sql` exposes the append-only provider task journal through a separate aggregate-only view. It reports counts by Moscow day, provider, model and latest observed status. Task IDs, internal job IDs and charge references are not selected or exposed. A missing status observation is shown as `unknown`, never as success.

The metric is available to the read-only analytics API as `provider_evidence`. The dedicated analytics reader must receive SELECT on `nabex_analytics.daily_provider_evidence` only after the staging migration and privilege audit. It must not receive SELECT on either underlying evidence table. This is an evidence-coverage metric, not a provider-cost invoice or a profitability calculation.


## Canonical customer cohort counts (migration 011; staging only)

Migration `011_customer_cohort_views.sql` appends `distinct_customers` to the daily aggregate views used by remote MCP. It resolves the billing identifier in `bot_balance_ledger.telegram_user_id` through `workspace_accounts.id` and `workspace_accounts.telegram_user_id`, so a workspace account linked to Telegram is counted as one customer rather than two.

- Paid-generation, token-credit, token-refund, provider-estimate, revenue and payment-reconciliation views use the resolved billing-ledger identity.
- Free-usage cohorts use explicit `telegram_user_id` and/or `workspace_account_id`. `user_id` alone is not treated as a canonical identity because its meaning is not sufficiently constrained.
- Provider-task evidence contributes to aggregate task volume; its distinct-customer count includes only tasks whose immutable charge reference and reason resolve to exactly one ledger debit and one customer. Unresolved evidence never contributes to the k-anonymity count.
- Cash refunds resolve through the original `yookassa_payment_intents.user_id`; unmatched identities do not contribute to the distinct-customer count.
- Ambiguous account mappings do not contribute to `distinct_customers`. The MCP sanitizer still requires both the metric's event threshold and at least five distinct customers before returning a grouped row.

The migration adds aggregate counts only; it does not expose customer IDs or add personal identifiers to the MCP response. It is included in the disposable PostgreSQL CI sequence, but has not been applied to Supabase or production. Before staging, compare all source column types and billing-ID semantics against the real database and run the read-only privilege audit.
