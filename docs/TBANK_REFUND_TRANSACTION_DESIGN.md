# T-Bank refund transaction design — repository-grounded, no schema assumptions

Status: design only. No migration, payment-path change, database call, or deployment is included.

## 1. Verified facts in the repository

### Original T-Bank sale
`sql/20261206_tbank_payments.sql` defines `nabex_tbank_orders` with:
- immutable sale identity fields: order UUID, terminal key, bank payment ID, user ID, original amount in kopecks, purchased tokens, optional plan code and duration;
- local state constrained to `pending | applied | canceled`;
- `next_check_at` used for retry/reconciliation;
- uniqueness on (terminal_key, bank_payment_id).

`nabex_apply_tbank_order` locks the order row, verifies terminal/payment/amount against the stored sale, and commits token credit, subscription activation/event, and order state in one PostgreSQL transaction. If already applied, it is idempotent and returns without crediting again.

The Python service then delivers the partner top-up commission and Telegram confirmation separately. The order's `next_check_at` is used as a retry/outbox marker; this delivery is not in the same SQL transaction as the original credit.

### Token ledger
`billing_db.py` routes balance mutations through `nabex_balance_change`, passing a reason, reference ID, metadata and ledger UUID. T-Bank uses the sale order UUID as the reference ID and records the reason as `tbank_topup` or `tbank_subscription`.

The inspected repository code does not establish a per-purchase token-lot/depletion model. Tokens are fungible in the exposed balance API. Therefore, the system cannot safely infer how many tokens from a particular T-Bank purchase remain unspent merely by looking at the current aggregate balance.

### Subscription records
The T-Bank SQL function creates a subscription row with source `tbank`, payment_id equal to the T-Bank order UUID, and a matching `plan_purchased` event. It can replace other active subscriptions and extends same-plan purchases from the later existing expiry.

This means a refund must not simply cancel whichever subscription happens to be active now. A later independently purchased or administratively granted plan may have replaced the original row.

### Partner commission and payouts
`app/services/partner_program.py` reads separate `partner_commissions`, `partner_balances` and `partner_payouts` records. The visible balance fields include earned, available, pending-payout and paid totals. Commission creation is guarded by a stable unique `source_payment_id` and a duplicate-safe RPC.

Payouts are created and transitioned through separate RPCs (`partner_create_payout[_idempotent]`, `partner_mark_payout_paid`, `partner_reject_payout`). The repository snapshot does not contain their installed SQL definitions or all table constraints. No assumptions about safe balance reversal, in-flight payout locks, or paid-out clawback are permitted until those definitions are inspected on the explicitly identified staging database.

## 2. Consequences for refund design

1. Preserve the original order and original sale ledger entry. A refund is a new compensating event, never an edit/delete of the sale.
2. Keep provider status separate from local accounting disposition. `REVERSED` / `PARTIAL_REVERSED` concern authorization; `REFUNDED` / `PARTIAL_REFUNDED` concern settled money.
3. Do not derive a refund delta from the ambiguous `GetState.Amount`. A delta requires a cumulative refund amount from an authoritative, authenticated source with documented semantics, or a separately authenticated refund-operation history.
4. Serialize refund reconciliation per original order. Store the last verified cumulative amount in integer kopecks; reject stale regressions and values above the original amount.
5. Give every refund operation a stable provider operation identity where available. If no such identity is supplied, serialize and reconcile cumulative state before writing a delta. Never use notification arrival time as identity.
6. Token compensation is not safe to automate yet. Without purchase-specific token-lot accounting, aggregate balance cannot identify whether tokens from this sale were consumed or whether current tokens came from another purchase/bonus. A negative balance, arbitrary balance clawback, or automatic debt would be a product-policy change and requires explicit approval.
7. Subscription compensation must target the exact source payment/order and preserve later independent entitlements. If the schema cannot reconstruct the entitlement chain unambiguously, route to manual review rather than canceling the current active plan.
8. Partner commission compensation must reference the original commission row. If commission is still available, a reversible accounting offset may be possible; if reserved in a pending payout or already paid, preserve payout history and create a separately auditable receivable/offset only after the actual payout RPC semantics are verified.
9. Keep the financial event atomic: refund event identity, cumulative refund update, compensating ledger rows, entitlement decisions, commission adjustment and reconciliation status must commit together where they share the same database. External provider calls must happen before the transaction; notifications/outbox delivery must be retryable after commit.

## 3. Proposed local data model — not executable SQL

The staging review should decide whether a separate `nabex_tbank_refund_events` table is safer than expanding the sale row. Preferred logical fields:

- internal UUID primary key;
- original T-Bank order UUID;
- provider terminal/payment IDs;
- provider operation ID (nullable only if provider does not expose one);
- provider raw status;
- operation type: full/partial refund or authorization reversal;
- requested amount and verified cumulative refunded amount, both integer kopecks and kept semantically distinct;
- currency;
- verified source/evidence timestamp and reconciliation timestamp;
- idempotency key / unique provider event identity;
- immutable sanitized metadata;
- local processing state: observed, verified, applied, duplicate, review_required, failed_retryable;
- created/updated timestamps.

Required invariants:
- unique provider operation identity within terminal/payment scope where supplied;
- at most one applied compensation per operation identity;
- cumulative refunded amount is monotonic and never exceeds original amount;
- authorization reversals never create settled-refund compensation;
- a duplicate or stale notification cannot change balances or entitlements;
- no refund event can point to a different user/order/payment/currency than its original sale.

## 4. Required staging-only metadata inspection

The existing PR preflight SQL is a metadata-only script intended for a separately authorized read-only run against a positively identified staging billing database. The GitHub Actions workflow does **not** connect to staging: it validates the script against empty and partial disposable PostgreSQL schemas and runs the contract labs on synthetic fixtures only. A successful CI run is not evidence that the actual staging schema has been inspected. The preflight queries the columns, constraints, indexes, RPC definitions/ACLs, RLS policies and triggers for:
- `nabex_tbank_orders`;
- `bot_user_balance`, `bot_balance_ledger`;
- `user_subscriptions`, `subscription_events`;
- `partner_commissions`, `partner_balances`, `partner_referrals`, `partner_payouts`.

It also inspects `nabex_balance_change` and the listed partner payout RPC definitions/ACLs, and performs a catalog-only name scan for candidate token/debit/consumption/balance/generation relations. This scan discovers candidates; it does not establish their semantics or read application rows.

Remaining staging-only checks:
- inspect any discovered token-consumption tables and their constraints/triggers to establish whether purchase-level token provenance exists;
- all triggers and constraints that enforce token non-negativity or ledger immutability;
- exact unique constraints and status transitions for commission and payout rows.

Run only with a read-only role against a positively identified staging database. Do not query payment/customer rows. If staging identity cannot be established, stop.

## 5. Release gates

No executable migration or payment-handler integration until all are true:
- provider refund amount semantics and event identity are confirmed from official docs plus sandbox fixtures;
- exact staging DDL/RPCs/ACLs are inspected;
- token provenance and spent-token policy are resolved;
- subscription overlap/replacement behavior is specified;
- partner commission and payout rollback/offset semantics are proven;
- a single transactional RPC is tested for duplicate, concurrent, out-of-order, full, partial and conflicting events;
- disposable PostgreSQL tests prove rollback on every intermediate failure;
- provider sandbox end-to-end tests pass.

No Production, main, Supabase changes, real payment attempts, paid generations, or additional paid infrastructure are part of this work.
## 6. Transaction test matrix — acceptance criteria, not yet executed

These scenarios must run against a disposable PostgreSQL instance using the final candidate schema/RPC. Pure policy unit tests and catalog preflight do not prove transaction isolation or rollback.

| Scenario | Concurrent/intermediate sequence | Required persisted result |
|---|---|---|
| Duplicate operation | Submit the same verified provider operation twice | One refund event and one compensation; second call is idempotent |
| Concurrent cumulative snapshots | Two workers observe the same prior cumulative amount and submit different verified snapshots | Per-order serialization; final cumulative amount is the greatest valid verified amount; each delta applied once |
| Out-of-order snapshot | Apply cumulative 6,000, then receive 2,500 | Reject or mark stale; no ledger/balance/entitlement changes |
| Conflicting operation identity | Reuse a provider operation ID with different payment, currency or amount | Reject and flag for manual review; no financial mutation |
| Failure after refund-event insert | Inject failure before ledger write | Entire transaction rolls back; no partially applied event |
| Failure after token-ledger write | Inject failure before subscription/commission decision | Entire transaction rolls back; no partial compensation |
| Failure after commission adjustment | Inject failure before final reconciliation state | Entire transaction rolls back; no partial payout/commission mutation |
| Full after partial | Apply partial cumulative 2,500, then full cumulative 10,000 | Apply only 7,500 additional; original payment remains immutable |
| Subscription replaced | Refund old order after a newer independent plan is active | New entitlement remains active; old source entitlement is adjusted only if lineage is proven |
| Partner payout pending | Refund source payment while commission is reserved in a pending payout | Preserve payout history; apply only a schema-proven, auditable offset or route to manual review |
| Partner payout paid | Refund source payment after payout is paid | Never rewrite paid payout; create a separately auditable receivable/offset only under approved policy |
| Unknown token provenance | Refund after fungible token spend with no purchase-lot lineage | No automatic token clawback or negative balance; manual review/policy path |

### Isolation and implementation requirements

- Lock the original payment/order row before reading/updating its refund watermark.
- Enforce operation idempotency with database uniqueness, not an application-only pre-check.
- Use integer kopecks for all monetary values.
- Keep provider notification receipt separate from verified refund evidence.
- Make the transaction retry-safe under serialization/deadlock retries.
- Use fault injection to prove rollback after each write boundary.
- Verify that outbox/notification delivery occurs after commit and can be retried independently.
- Record an explicit review_required outcome for unresolved token, subscription or partner-payout lineage; do not silently approximate.

These are release gates. No migration or handler integration is authorized by this design update.
## 7. Token provenance assessment from current repository code

Read-only inspection of `main` files `sql/20261206_tbank_payments.sql` and `billing_db.py` confirms:

- The T-Bank purchase RPC credits tokens through `nabex_balance_change` with `p_ref_id = sale.id` and reason `tbank_topup` or `tbank_subscription`.
- The balance API exposes an aggregate `bot_user_balance` balance and a `bot_balance_ledger` history with `delta_tokens`, `reason`, `ref_id`, `meta`, and timestamps.
- `billing_db.add_tokens` records balance mutations through the same RPC, but the inspected API does not associate each later debit with a specific original purchase lot.
- The T-Bank order row is locked and marked `applied` in the same SQL transaction as the original token credit and subscription activation. This protects initial purchase application, not refund compensation.

### Conclusion

The existing ledger can identify the original T-Bank credit by its reason and order `ref_id`, and can reconstruct aggregate credits/debits if the full ledger is retained. It does not, by itself, prove which purchase's tokens were consumed when multiple purchases, bonuses, transfers/merges, and generation debits share one fungible balance.

Therefore do not implement a simplistic `current_balance -= purchased_tokens` refund. It could remove tokens from unrelated purchases or bonuses and could create an unintended negative balance.

### Safe compensation policy until provenance is proven

1. Record the verified cash refund as its own immutable financial event.
2. Preserve the original T-Bank credit ledger row.
3. Do not claw back fungible tokens automatically.
4. Set token disposition to `review_required` unless the product owner approves a deterministic, auditable policy.
5. If purchase-lot accounting is later introduced, use immutable token lots and explicit consumption allocations; do not retroactively pretend historical debits have provenance they never stored.
6. Keep cash refund accounting independent from token disposition, subscription disposition, and partner commission disposition, while recording their linked review states.

### Future token-lot model — proposal only

A future design could introduce `token_lots` keyed by source ledger entry and `token_lot_consumptions` keyed by debit ledger entry, with integer token quantities, unique source/debit references, and a deterministic consumption order. A refund would then know remaining unconsumed units per purchase. Historical rows without trustworthy allocation remain `unknown_provenance` and require manual policy; no guessed backfill.

No schema or runtime changes are authorized by this design note.
## 8. Additional direct audit of the current T-Bank application handler

Read-only inspection of `app/services/tbank_payments.py` on `main` confirms these concrete release blockers:

1. `CANCELED` currently includes `REVERSED` and `REFUNDED` alongside pre-settlement statuses. `reconcile()` sends all of them to `cancel_pending()`, which only updates orders whose local state is `pending`. An already-applied sale is therefore not compensated.
2. The current PR #96 adds `PARTIAL_REVERSED` and `PARTIAL_REFUNDED` to the `handle_notice()` allowlist, so both now pass to order lookup and `matches_order()`. After signature and order checks, the handler deliberately logs and raises `RuntimeError` for both because no durable refund/reversal reconciliation exists yet. The router maps that failure to HTTP 503, so the bank is asked to retry rather than receiving a false `200 OK`. This is a temporary fail-safe, not final processing; the durable inbox described below is still required.
3. `matches_order()` assumes `GetState.Amount` can be less than or equal to the original amount for `REVERSED`, `REFUNDED`, and `PARTIAL_REFUNDED`. This is not established by the documented response schema. The original amount must remain immutable and refund amounts must come from an independently verified provider field/event.
4. `reconcile()` only enters the provider `GetState` path for `pending` orders, or a confirmed notice against a locally canceled order. An already `applied` order does not enter refund reconciliation at all.
5. The partner commission is delivered after purchase through a separate idempotent RPC keyed by the original payment. The inspected path has no refund-aware commission reversal or payout-state policy.

### Required status handling

- `CANCELED`, `REJECTED`, `DEADLINE_EXPIRED`: pending sale did not settle; cancel only a still-pending local order after verifying provider identity.
- `REVERSED`, `PARTIAL_REVERSED`: authorization reversal path; do not treat as a refund of a settled sale. Confirm the payment never settled before closing a pending order.
- `REFUNDED`, `PARTIAL_REFUNDED`: settled-payment refund reconciliation. This must be a separate path that can locate an already-applied order and apply only a verified cumulative refund delta exactly once.
- Unknown, contradictory, stale, or incomplete provider evidence: retain accounting and entitlement state, mark reconciliation for review, and retry only when a new authoritative snapshot/event is available.

### Subscription entitlement policy

The existing purchase RPC creates a new active subscription row and marks all currently active rows for that user as `replaced`. The new row's expiry may be extended from the latest prior expiry for the same plan. A refund must therefore target the subscription row linked to the refunded T-Bank order (`source='tbank'`, `payment_id=order.id`), not cancel whichever row is currently active. If later purchases extended a term, remove only the refunded purchase's attributable entitlement where the underlying term model can prove it; otherwise route to review. Never shorten or cancel a later independently paid entitlement.

### Partner commission and payout policy

- A refund must be linked to the original `source_payment_id` and the exact commission row.
- If commission is still unpaid and available, a compensating adjustment may be designed against that commission only, with an immutable reason and idempotency key.
- If commission has moved to pending payout, paid, or a payout is in-flight, do not silently make the partner balance negative or rewrite historical payout rows. Create a review/receivable workflow and require a separately authorized settlement policy.
- Before implementation, inspect the installed `partner_mark_payout_paid`, `partner_reject_payout`, and payout-creation RPC definitions and their constraints in the correct staging database. Repository SQL alone is not proof of what is installed.

### Next implementation gate

Before wiring any refund path, require: (a) provider-supported authoritative cumulative refund evidence; (b) a persisted immutable refund-event identity and cumulative watermark; (c) a single transaction that locks the original order and writes the refund event/watermark/compensation together; (d) explicit subscription, token, and partner disposition states; (e) tests for duplicate, concurrent, stale, out-of-order, partial-to-full, post-payout, and later-subscription scenarios.

No runtime code, production code, schema, or database was changed by this audit.
## 9. Partner commission/payout code audit — repository evidence only

Read-only inspection of `app/services/partner_program.py` and `sql/20261216_partner_topup_idempotency_guard.sql` found:

1. Commission creation is keyed by `source_payment_id` through a unique constraint and `partner_apply_topup_commission_guarded` wrapper. This provides a duplicate barrier for the same source payment, but it is not a refund reversal mechanism.
2. The wrapper catches a unique violation on `partner_commissions_source_payment_id_key`, selects the existing commission by `source_payment_id`, and returns `duplicate=true`. The selected fields are `id`, `partner_user_id`, and `commission_amount_rub`; the wrapper does not compare the existing commission's referred user, payment amount, purchased tokens, or provider with the retry payload before returning success. A conflicting retry payload can therefore be mislabeled as a harmless duplicate. This must be resolved by comparing immutable business fields and returning a conflict/review result when they differ; do not silently treat every unique-key collision as equivalent.
3. The application exposes separate RPC calls for `partner_create_payout[_idempotent]`, `partner_mark_payout_paid`, and `partner_reject_payout`. The Python layer does not prove the database locking, balance movements, status transition guards, or atomicity of those RPCs.
4. The dashboard reads separate `earned_total_rub`, `available_balance_rub`, `pending_payout_balance_rub`, and `paid_total_rub` values. Any refund adjustment must reconcile these dimensions without rewriting paid payout history.
5. The visible application converts monetary values to Python `float` after Decimal quantization. This is presentation/application behavior, not a suitable source of truth for financial transaction arithmetic. New refund/commission calculations should use integer kopecks or PostgreSQL NUMERIC with explicit scale and rounding.

### Required partner refund cases before implementation

- Exact commission match: source payment, referred user, original payment amount, provider and commission basis all match.
- Duplicate same-payload commission event: return idempotent success.
- Duplicate source payment with different user/amount/provider/token count: reject as an identity conflict and require review; never report it as a valid duplicate.
- Commission available: create a separate immutable adjustment linked to the exact commission.
- Commission reserved in pending payout or payout in-flight: lock and reconcile payout state; otherwise mark review_required.
- Payout already paid: preserve payout and paid totals; record a separate receivable/offset only under an approved policy.
- Rejected payout: prove whether funds were returned to available balance and ensure a refund adjustment cannot reverse them twice.
- Concurrent refund and payout transition: serialize against the same commission/payout liabilities and prove no double release or double deduction.

### Remaining evidence gap

The actual installed SQL definitions for `partner_apply_topup_commission`, `partner_create_payout[_idempotent]`, `partner_mark_payout_paid`, and `partner_reject_payout`, plus constraints/triggers and status enum/check values, are not available in the repository snapshot inspected here. Do not infer their behavior or execute an adjustment until those exact definitions are inspected on a positively identified staging database with read-only access.

No runtime code, payout rows, balances, or database were changed by this audit.
## 10. Unified reconciliation state machine — proposal, not runtime behavior

Cash refund, token disposition, subscription entitlement and partner commission/payout are separate accounting dimensions. A single boolean such as `refunded=true` is insufficient because one dimension may be verified while another remains unresolved.

### Proposed aggregate reconciliation record

Use one reconciliation case keyed by the original `nabex_tbank_orders.id`, with immutable source references and independent dispositions:

| Dimension | Suggested states | Required reference/evidence |
|---|---|---|
| Provider cash | `unverified`, `partial`, `full`, `reversal_only`, `conflict`, `review_required` | Authenticated provider operation/event and verified cumulative kopecks |
| Token entitlement | `not_applicable`, `unchanged`, `review_required`, `adjustment_proposed`, `adjusted` | Original balance ledger source row; proven token-lot allocation if available |
| Subscription | `not_applicable`, `unchanged`, `review_required`, `adjustment_proposed`, `adjusted` | Exact `user_subscriptions.payment_id` and subscription event lineage |
| Partner commission | `not_applicable`, `not_created`, `available`, `reserved`, `paid`, `review_required`, `adjustment_proposed`, `adjusted` | Exact commission row and source payment identity |
| Overall case | `observed`, `verified`, `partially_applied`, `review_required`, `completed`, `failed_retryable` | All dimension states plus immutable audit trail |

Do not collapse `reversal_only` into a cash refund. Do not mark the overall case `completed` while any applicable dimension is unresolved or awaiting an approved policy.

### Transaction boundary

Within one database transaction, after authoritative provider evidence is verified outside the database:

1. Lock the original T-Bank order row.
2. Validate terminal/payment/user/currency/original amount identity and monotonic cumulative refund watermark.
3. Insert the immutable provider refund event using a database-enforced idempotency key.
4. Update the cumulative refund watermark and create the cash-refund accounting entry exactly once.
5. Write dimension dispositions. Apply a token, subscription or commission adjustment only if its lineage and approved policy are proven; otherwise persist `review_required` without guessing.
6. Insert an outbox event for notifications and downstream reporting; deliver only after commit with retry-safe deduplication.
7. Commit. A failure at any step rolls back every database write in this transaction.

External bank API calls, Telegram sends and partner notifications must not be made while holding the database transaction open. Their outcomes are reconciled through retryable outbox processing.

### Financial reporting rules

- Gross settled receipts remain visible as original immutable payment entries.
- Verified refunds are separate negative cash-flow/contra-revenue entries linked to the original payment; partial refunds reduce net receipts by the verified delta only.
- Authorization reversals do not reduce settled revenue if the sale never settled.
- Token compensation, subscription entitlement adjustment and partner commission adjustment are not cash refunds and must not be double-counted as cash expenses.
- Reports must expose unresolved `review_required` amounts separately; never silently treat them as zero or as completed adjustments.
- All money arithmetic uses integer kopecks or PostgreSQL `NUMERIC` with explicit scale; do not use Python float for accounting calculations.

### Partner commission duplicate conflict

The existing guarded commission RPC's duplicate branch must be tightened before refund integration. A same-`source_payment_id` collision is idempotent only when immutable business fields match the existing row: referred user, partner, payment amount, purchased tokens, provider, commission percentage/basis and resulting commission amount (where those fields are stored). If any field differs, return a stable conflict/review result and do not mutate balances. The installed base RPC and exact column set must be inspected before drafting a replacement function.

### Acceptance cases added

- Provider cash refund verified while token disposition remains `review_required` — cash report updates once; no token balance mutation.
- Provider refund verified while subscription lineage is ambiguous — no active subscription is canceled; case remains `partially_applied` / `review_required`.
- Provider refund verified while partner payout is pending or paid — no payout row or paid total is rewritten; case remains unresolved until a separately approved settlement policy exists.
- Exact same provider event replay — no second cash, token, subscription or commission mutation.
- Same provider identity with changed payload — conflict, not duplicate success.
- Crash after commit but before notification — outbox retry delivers once without repeating accounting.
- Crash before commit — no persisted event, watermark, ledger or disposition changes.

No runtime code, SQL migration, payout, balance, subscription, database, or deployment was changed by this design update.

## 11. Reporting anomaly visibility and staging-output handling

The disposable reporting lab now explicitly tests an over-refund snapshot. Reporting must not silently cap the provider-reported cumulative refund to the original payment amount: doing so would hide a provider/accounting discrepancy. Preserve the verified raw cumulative amount, calculate and expose the overage as a separate anomaly, and route the payment to review. A negative net-cash result for the affected aggregate is preferable to silently understating refunds; production reporting policy may separately suppress the affected payment from settled totals only if it also exposes the full anomaly and reason.

The staging preflight is metadata-only in its SQL reads, but pg_get_functiondef can reveal hard-coded literals embedded in stored function bodies. Before sharing or storing its output, redact credentials, signing keys, tokens, private URLs, and any sensitive literals. Do not query environment variables or application secrets. Prefer a least-privilege read-only database role limited to catalog visibility and confirm the target database identity out-of-band before execution.

No staging or production database was queried or changed as part of this documentation update.

## 12. Main-branch payment-handler audit: refund lifecycle is not implemented

Historical read-only review of the `main` baseline (before PR #96) found that `handle_notice()` omitted partial refund statuses. PR #96 now explicitly accepts `PARTIAL_REVERSED` and `PARTIAL_REFUNDED`, verifies the signed order, and returns HTTP 503 for these final states until durable reconciliation is implemented.

More importantly, reconcile() treats the CANCELED statuses as cancellation of a pending order. For an order already in state=applied, the current flow does not create a refund record, reverse or compensate token credits, restore/adjust subscription entitlement, or correct partner commission. The already-applied branch is concerned with delivery retries, not post-settlement refunds. Existing tests/test_tbank_payments.py cover confirmation, pending cancellation, partner delivery retry and signature validation, but do not cover a post-applied full or partial refund lifecycle.

Release blocker: do not claim end-to-end T-Bank refund support and do not merge or deploy a production refund handler based only on the isolated refund_lab. A separate implementation must first define an authenticated and verified provider refund event contract, distinguish authorization reversal from refund after settlement, persist immutable refund events and cumulative refund watermarks, compute only a verified positive delta, and atomically reconcile payment, token disposition, subscription entitlement and partner liability. Unknown, out-of-order, inconsistent, or already-paid partner cases must be review_required rather than auto-debited.

Required regression tests on disposable fixtures: PARTIAL_REFUNDED after applied; REFUNDED after applied; duplicate event; stale cumulative snapshot; same event ID with changed payload; amount/currency/order mismatch; out-of-order notifications; refund concurrent with payment delivery; refund when tokens have already been spent; old subscription refund while a newer subscription exists; partner commission available/reserved/paid. No live database, real payment or production call is permitted for these tests.

Evidence boundary: this finding is based on source code and offline tests on main, not a query against the real staging billing database or a live T-Bank terminal.

## 13. Official T-Bank documentation cross-check (2026-12-19)

The current T-Bank EACQ documentation distinguishes authorization cancellation from settled-money refund: `PARTIAL_REVERSED` / `REVERSED` are cancellation outcomes, while `PARTIAL_REFUNDED` / `REFUNDED` are refund outcomes. The Cancel method accepts `Amount` in kopecks for the particular cancellation/refund request; for a `NEW` payment it ignores `Amount` and cancels in full. Partial cancellation/refund with online cash register may require the corresponding `Receipt` items.

The Cancel API schema also documents `MerchRefundId` as a refund identifier that helps distinguish otherwise identical refund operations in notifications and may be set by the merchant. Treat it as a candidate stable operation identity only after confirming the exact notification payload and sandbox behavior for this terminal/API version. Do not assume it is populated for every historic or externally initiated refund.

Notification authentication must continue to verify the T-Bank signature before interpreting any status or refund identifier. The official notification guide describes hashing all scalar notification parameters except `Token` (and nested objects) plus the terminal password; preserve exact key/value and case semantics. Unknown or absent refund identity must fall back to serialized, independently verified cumulative reconciliation or manual review, never notification timestamps.

Sources checked: https://developer.tbank.ru/eacq/scenarios/cancel_confirm/ ; https://developer.tbank.ru/eacq/api/cancel ; https://developer.tbank.ru/eacq/intro/developer/notification/ . This is documentation review only; no bank API request or payment was made.

## 14. Clarification: refund identifiers and API idempotency scope

Further review of the current EACQ Cancel API schema confirms `MerchRefundId` is a merchant-supplied refund identifier intended to distinguish otherwise identical refund operations in notifications. The public schema describes it as a Cancel request field, but the reviewed notification parameter list does not guarantee its presence for every notification/version or for refunds initiated directly in the merchant cabinet. Therefore treat it as an optional correlation key when actually present and authenticated; do not make it the sole idempotency key and do not assume it is always echoed.

The same Cancel schema documents `ExternalRequestId` idempotency specifically for installment and Dolями operations (and some route-specific constraints). Do not generalize this guarantee to ordinary card EACQ refunds. For ordinary EACQ, merchant-side durable idempotency and reconciliation remain mandatory.

Notification signature validation must include all root scalar notification parameters except Token and nested objects, plus Password, sorted by key and SHA-256 hashed, per the current notification guide. Preserve the current handler's exact algorithm only with regression tests against the bank's published vector. A successful notification response requires HTTP 200 with plain-text `OK`; the bank retries when this acknowledgement is not received, so durable event acceptance must precede the acknowledgement.

Official sources: https://developer.tbank.ru/eacq/api/cancel ; https://developer.tbank.ru/eacq/scenarios/cancel_confirm/ ; https://developer.tbank.ru/eacq/intro/developer/notification/ . Documentation review only; no bank calls made.

## 15. Detailed audit of the deployed T-Bank order schema and webhook route

Read-only inspection of `main` files `sql/20261206_tbank_payments.sql`, `app/services/tbank_payments.py`, `app/routers/web_workspace_api.py`, and `tests/test_tbank_payments.py` confirms the following concrete contract:

- `public.nabex_tbank_orders` has only `pending`, `applied`, and `canceled` states. It has no refund event table, cumulative-refund watermark, refunded amount, or refund lifecycle state.
- `public.nabex_apply_tbank_order` atomically credits the purchase and creates the subscription/event records, then marks the order `applied`. It returns `newly_applied=false` for an already-applied order. There is no paired payment-refund RPC in this migration.
- `app/services/tbank_payments.py` defines `CANCELED` as `CANCELED`, `REJECTED`, `DEADLINE_EXPIRED`, `REVERSED`, `REFUNDED`; it does not include `PARTIAL_REVERSED` or `PARTIAL_REFUNDED`.
- `matches_order()` has a special amount rule for `REFUNDED` and `PARTIAL_REFUNDED`, but this does not make the latter processable: `handle_notice()` filters statuses against `CANCELED | {'CONFIRMED'}` before lookup, so both partial statuses are silently ignored.
- In PR #96, a `REFUNDED` or `REVERSED` notification for an already-applied order raises `RuntimeError` before `reconcile()`, which the route maps to HTTP 503. For a still-pending order, the existing cancellation path remains.
- In PR #96, partial final statuses are no longer silently ignored: after signature and order checks they raise `RuntimeError` and receive HTTP 503. The route returns HTTP 200 with plain-text `OK` only when `handle_notice()` completes normally. Intermediate `REFUNDING` / `REVERSING` states are handled separately as verified, non-final notifications with no financial mutation.
- Current `tests/test_tbank_payments.py` cover signature validation, payment confirmation, pending cancellation, and delivery retries; no tests assert the expected handling of `PARTIAL_REFUNDED`, `PARTIAL_REVERSED`, or `REFUNDED` after `applied`.

Implementation implication: do not simply add partial statuses to `CANCELED`. First persist every authenticated refund/reversal notification as an immutable event, validate order/payment/terminal/currency/amount, and route it to a dedicated state machine. `REVERSED` is only a pre-settlement authorization outcome; `REFUNDED` is a post-settlement cash event. A refund for an applied order must never be treated as a pending cancellation or as a delivery retry. Acknowledgement policy must distinguish durably accepted events from unsupported/malformed events; never return `OK` for a partial refund that was silently discarded.

Suggested additive schema contract for a future, separately reviewed migration (not executable SQL and not applied): refund event identity scoped to terminal + bank payment + merchant refund ID/event ID where available; immutable raw verified payload digest and normalized status; requested amount and verified cumulative watermark in kopecks; processing outcome (`accepted`, `duplicate`, `review_required`, `applied`, `rejected`); timestamps; FK to original order; unique idempotency constraint; separate append-only compensation ledger linked to original token ledger entries, subscription payment_id, and partner commission source_payment_id. Do not infer a cumulative amount from `GetState.Amount` without a provider guarantee.

Evidence boundary: this is a source-code/schema-file audit of repository `main`, not a live query of the paused staging billing database. No migrations, payment requests, deploys, or service resumes were performed.

## 16. Clarification of validation boundary

The latest PR #93 GitHub Actions run completed all five workflows successfully. This confirms:
- the pure refund-policy tests pass;
- the read-only catalog SQL parses and executes against empty and partial disposable PostgreSQL schemas;
- the synthetic refund, subscription/partner and reporting contract labs pass their included checks;
- the concurrent synthetic refund and commission tests pass.

It does **not** confirm:
- that the NABEX staging billing database was queried;
- that the currently inactive Supabase project is the correct staging target;
- that deployed staging columns, function definitions, grants, RLS policies or triggers match repository files;
- that the real T-Bank notification payload contains a unique refund operation identifier or a cumulative refunded amount;
- that any live refund, token, subscription or partner compensation is safe to automate.

No live database connection or provider request was made for this validation. The next infrastructure step remains blocked until the exact staging database identity and a least-privilege read-only connection are available. No Supabase project should be restored and no staging service should be resumed as part of this work without separate approval.

## 17. Refund inbox contract — identity and acknowledgement rules

The inbox must not assume that a webhook delivery is itself a unique refund operation. A provider may retry the same notification, while two legitimate partial refunds can have identical amounts and statuses. Therefore:

### Identity hierarchy
1. Prefer a bank-guaranteed immutable refund/operation identifier, scoped by terminal and PaymentId.
2. If the notification does not expose such an identifier, store each delivery attempt separately with a cryptographic digest of the normalized, signature-verified payload. Treat the digest only as a transport-duplicate hint, not proof that two equal-looking payloads are the same financial operation.
3. Reconcile the payment against an authoritative bank source that provides a verifiable cumulative refunded amount or a list of refund operations with stable identifiers.
4. If the bank contract cannot provide either, do not automatically calculate a refund delta from repeated webhook `Amount` values. Route the case to manual reconciliation.

### Suggested inbox fields (design only; not executable SQL)
- internal inbox UUID;
- terminal key and bank PaymentId;
- local order UUID, resolved only after matching the signed notification;
- provider status and currency;
- provider refund/operation ID, nullable until confirmed by contract;
- exact normalized payload digest;
- received and signature-verified timestamps;
- processing state: `received`, `accepted`, `processing`, `retry_wait`, `applied`, `review_required`, `rejected`;
- attempt count, last error code, next-attempt timestamp;
- authoritative reconciliation watermark and source reference, nullable until verified;
- immutable created/updated audit timestamps.

Do not store card numbers, card expiry, authentication secrets, full webhook Token, or unnecessary personal/payment data. Store only the minimum fields needed for signature verification evidence and reconciliation.

### Acknowledgement transaction
- Verify signature, terminal and payment/order identity.
- In one database transaction, insert the inbox record (or resolve a proven duplicate) and enqueue processing through an outbox/claimable state.
- Commit the durable record.
- Only then return HTTP 200 with plain-text `OK`.
- A worker claims rows using a lease/locking strategy, reconciles with the authoritative provider source, and applies the refund transaction atomically.
- Transient failures use bounded exponential backoff; permanent ambiguity becomes `review_required`; exhausted retries create an alert and an operator replay task.
- Duplicate deliveries must not create duplicate financial effects. A unique provider operation ID, when contractually guaranteed, is the strongest idempotency key.

### Critical unresolved provider-contract question
The current handler's visible notification fields include PaymentId, OrderId, Status, Amount, TerminalKey and Token. The repository does not yet prove that each refund notification includes a stable unique refund operation ID, nor that `Amount` is a cumulative total rather than the amount of an individual request. This must be confirmed from the exact T-Bank notification contract and sandbox examples before implementing the inbox's final unique key or applying token/partner compensation.

A payload digest alone cannot distinguish two legitimate partial refunds with identical fields. Never silently collapse those operations into one event.

## 18. Intermediate refund/reversal status handling

The current EACQ documentation distinguishes final refund/reversal outcomes from intermediate processing states. The ecosystem payment scenario documents that a payment can temporarily enter `REFUNDING` or `REVERSING` while the bank/payment system completes the operation, before moving to `REFUNDED` or `REVERSED`. These intermediate statuses are not proof that money has been returned or authorization released.

PR #96 now:
- accepts `REFUNDING` and `REVERSING` only after signature validation and matching the notification to the stored order;
- records an informational log and returns normally, allowing HTTP 200 / `OK`;
- does not call reconciliation, mutate the order, change token balances, alter subscriptions, or adjust partner commissions;
- waits for a final provider status before any financial decision.

The PR also allows a positive notification amount up to the original payment amount for these in-progress states solely for order correlation. It is not treated as a refund delta or cumulative refund watermark.

Final `REFUNDED`, `PARTIAL_REFUNDED`, `REVERSED`, and `PARTIAL_REVERSED` states remain blocked from automatic financial handling until a durable inbox and authoritative refund reconciliation are implemented.

Official reference: https://developer.tbank.ru/ecosystembundle/scenarios/payments/b-side/cancel_confirm/

## 19. Token provenance and spend-allocation design

### What the current code proves

The T-Bank purchase RPC in `sql/20261206_tbank_payments.sql` credits the shared balance through `nabex_balance_change` and writes payment metadata (`provider`, `payment_id`, `order_id`, `amount_rub`) to the corresponding `bot_balance_ledger` credit. The purchase row itself contains the purchased token quantity and is linked to the ledger by its UUID reference.

General balance changes in `billing_db.py:add_tokens()` also call `nabex_balance_change`, but the repository snapshot does not include that RPC's installed SQL definition. The visible application API does not allocate each debit to one or more originating purchases. A single aggregate balance plus append-only ledger is therefore insufficient to prove how many tokens from a particular purchase remain unspent.

### Proposed additive model (design only; no migration prepared or applied)

- `token_lots`: one immutable source lot per eligible positive purchase/credit ledger entry; fields include lot UUID, user ID, source ledger UUID, source type, original quantity, remaining quantity, created timestamp, and provenance state. Enforce one lot per source ledger entry.
- `token_lot_consumptions`: append-only allocation rows linking a negative debit ledger entry to one or more source lots; store positive allocated quantity, stable debit/lot identity, and timestamp. Enforce uniqueness for each debit-ledger/lot pair.
- `token_lot_adjustments`: append-only corrections/reversals linked to a verified refund event and source lot; never rewrite the original credit or debit.
- Use deterministic FIFO (oldest eligible lot first) as an explicit policy, unless product/accounting policy chooses another rule. The policy must be stable and covered by tests.

### Atomicity requirement

A token debit must update the aggregate balance, insert its normal ledger row, and allocate the debit across source lots in the same PostgreSQL transaction. A purchase credit must create the balance credit, source lot, and payment-to-ledger link in the same transaction. The current generic `nabex_balance_change` RPC is a critical dependency: do not introduce a separate application-side allocation call after it, because a crash between the balance debit and allocation would permanently lose provenance. Its installed definition and every caller/locking invariant must be inspected before implementation.

### Refund calculation

For a verified refund of a particular purchase, the maximum automatically attributable unspent quantity is the lot's verified remaining quantity, not the user's aggregate balance. Do not claw back tokens that were consumed from other purchase lots. If the refund policy requires accounting for already-consumed units, calculate that separately from immutable consumption allocations and an approved business rule; never create a negative balance or silently debit another lot.

### Historical data and unknown provenance

Do not backfill old debits using a guessed FIFO sequence. Legacy balances may include opening balances, bonuses, manual adjustments, merged Telegram/workspace accounts, and periods with incomplete ledger history. A lot is eligible for automatic compensation only if its source credit and all subsequent relevant debits can be reconciled without gaps or ambiguous account merges. Otherwise mark it `unknown_provenance` and require manual review. Preserve all original ledger rows.

### Required tests before implementation

1. One purchase followed by several debits crossing lot boundaries.
2. Multiple purchases and deterministic FIFO allocation.
3. Concurrent debits for the same user; no overspend or duplicate allocation.
4. Retry of the same debit; exactly one ledger debit and one allocation set.
5. Purchase credit and lot creation rollback together on failure.
6. Refund after some, all, or none of the lot was consumed.
7. Refund of an older purchase after a newer purchase and newer subscription.
8. Linked-account merge and legacy rows with missing source references.
9. Bonus/manual credits with an explicit non-refundable or separately classified source policy.
10. Allocation integrity: sum of allocations per debit equals absolute debit quantity; lot remaining never negative and never exceeds original quantity.

This section is an architectural contract only. Do not create or apply SQL, modify the generic billing RPC, or change Supabase until the exact installed schema/RPC definitions and all balance-write paths are confirmed on a positively identified staging database.

## 20. Generation refunds are not purchase refunds

A source-code audit of the current billing adapters shows two different financial events that must not be conflated:

1. **Purchase refund from T-Bank**: cash returned against a payment/order. This changes payment revenue and may require separate entitlement, partner-commission and token-lot adjustments.
2. **Generation refund**: tokens credited back after a failed/eligible generation. This reverses a prior token debit; it is not evidence that the underlying cash purchase was refunded.

Current model adapters (including HappyWan, Nano Banana 3, Seedance 2.5 and Wan 3.0) verify the original generation debit by user, reason, reference, amount and selected metadata before issuing an idempotent positive ledger entry through the shared refund RPC. The adapters use stable generation references. This is a useful safety boundary, but the visible application layer does not retain a source-lot allocation for the original debit.

### Required lot-accounting behavior for generation refunds

- At generation charge time, persist the exact source-lot allocation for that debit in the same transaction as the negative balance ledger row.
- At generation refund time, load the exact allocation set for the original debit and restore those same lots (up to the exact refunded debit amount); do not create an unclassified new purchase lot and do not allocate the refund to whichever lots happen to be newest/oldest at refund time.
- Make restoration idempotent by tying it to the original debit reference and refund ledger identity. A repeated provider callback must not restore the same lot quantity twice.
- If the original debit has no complete allocation record (legacy operation, partial migration, merged-account ambiguity), keep the existing aggregate refund behavior only if its current contract is independently valid, and mark provenance as unresolved. Do not fabricate a lot allocation.
- A partial generation refund must restore only the explicitly verified amount and a deterministic subset of the original allocation rows. The current visible wrappers primarily enforce exact full-charge refunds; do not assume partial generation refunds are supported.
- A T-Bank cash refund must never be implemented by calling a generation-refund RPC. It needs its own payment-level ledger and entitlement/partner reconciliation transaction.

### Verified code touchpoints (main snapshot)

- `billing_db.py:add_tokens()`: general balance change calls `nabex_balance_change`; application code does not allocate spend across source purchases.
- `sql/20261206_tbank_payments.sql`: T-Bank purchase credit calls `nabex_balance_change` and stores payment/order metadata on the positive ledger entry.
- `seedance25_billing.py:charge_seedance25_once()` and `refund_seedance25_once()`: generation debit/refund use dedicated atomic RPCs and verify exact ledger identity/amount.
- `happywan_billing.py` and `nano_banana_3_billing.py`: verify a generation debit before issuing a one-time refund against the same stable reference.
- `wan3_billing.py`: delegates Wan 3.0 refunds to the shared verified Seedance refund boundary.
- `billing_db.py:merge_user_balance_records()`: linked-account balance merge is a separate atomic operation; any future lot migration must move/merge provenance under the same lock discipline, not merely sum balances.

This is a source audit and design update only. The deployed definitions of the shared charge/refund/merge RPCs and the full set of callers still need confirmation from the positively identified staging database before a migration can be safely specified.

## 21. Audit of legacy balance mutation and retry safety

A further read-only review of `billing_db.py` found legacy balance paths that must be included in the eventual provenance migration. These findings are based on application code on `main`; the installed SQL definitions of the RPCs and indexes are not present in the repository snapshot, so database-level protections remain unverified.

### Confirmed application-level behaviors

- `add_tokens()` creates a fresh random `p_ledger_id` for every invocation, even when the caller supplies the same `reason` and `ref_id`. The code comment explicitly says legacy reason/ref semantics are preserved and only Marketplace uses unique operation keys.
- `charge_suno_generation()` and `refund_suno_generation()` both call `add_tokens()` directly. The refund wrapper has no application-level prior-refund check.
- `charge_photosession_generation()` and `refund_photosession_generation()` perform a read-before-write `ledger_ref_exists(reason, ref_id)` check, then call `add_tokens()`. This check and the credit/debit are separate requests, so concurrent callbacks can race unless the database RPC/schema enforces a unique operation key.
- `rollback_kling_job()` reads the job, updates its status to `failed`, then credits the original cost through `add_tokens()`. The visible code does not condition the state transition on the previous state or verify an existing rollback ledger row before crediting.
- `_maybe_merge_linked_balance()` is explicitly best-effort and suppresses merge failures so the primary billing action can continue. This means provenance/account-merge reconciliation cannot assume every alias merge succeeded.
- `grant_welcome_bonus_once()` uses a dedicated RPC against the raw Telegram ID, then attempts a best-effort merge to the canonical workspace account.

### Risk classification — requires DB contract verification

These application patterns create duplicate-credit / incomplete-provenance risks if the deployed `nabex_balance_change` RPC does not enforce a stable idempotency key or if the relevant unique constraints are absent. Do not claim that duplicate credits are currently exploitable until the installed function bodies, constraints, and concurrent behavior are inspected. Conversely, do not treat the application-level read-before-write checks as sufficient concurrency protection.

### Required remediation design

1. Introduce a stable operation UUID for each logical debit/refund/rollback, generated once at the job/payment boundary and reused on every retry.
2. Enforce idempotency in PostgreSQL under a unique constraint/index, not by a client-side existence check.
3. For Kling rollback, atomically transition `hold -> failed` only once and create the matching credit in the same transaction; repeated rollback calls must return the already-applied result without another credit.
4. For Suno and Photosession, pair each refund with one verified original debit and a one-time refund operation key. Do not credit solely because a provider callback says the task failed.
5. For linked-account merges, lock source and target balance/provenance rows in deterministic ID order and move ledger-lot ownership consistently; a failed merge must remain visibly pending rather than silently treated as complete.
6. Include all legacy paths (Suno, Photosession, Kling, welcome bonus, generic `add_tokens`, model-specific RPC adapters, and T-Bank top-ups) in the source-lot inventory and regression suite.

### Gate before implementation

Obtain and inspect the deployed definitions for `nabex_balance_change`, `nabex_balance_merge`, `grant_welcome_bonus`, `nabex_wan3_charge_once`, and `nabex_seedance25_refund_once`, plus unique indexes/constraints on `bot_balance_ledger`. Then run concurrent duplicate-operation tests on a positively identified isolated staging database. No SQL or runtime changes are authorized by this design update.

## 22. T-Bank notification and subscription/payout lifecycle audit

### T-Bank partial-refund status gap confirmed in application code

The current `app/services/tbank_payments.py` defines:

- `CANCELED = {CANCELED, REJECTED, DEADLINE_EXPIRED, REVERSED, REFUNDED}`
- `matches_order()` permits a reduced `Amount` for `REVERSED`, `REFUNDED`, and `PARTIAL_REFUNDED`.
- `handle_notice()` accepts only `CANCELED` plus `CONFIRMED`.

Consequences:
- `PARTIAL_REFUNDED` is allowed by the amount matcher but rejected by the notification status allow-list before reconciliation.
- `PARTIAL_REVERSED` is not present in the amount exceptions or notification allow-list.
- The reconciliation state machine only handles pending orders and confirmed payments; it has no payment-level refund reconciliation branch for an already-applied order.
- Therefore, the current visible webhook/reconciliation path does not yet account for partial cash refunds after a T-Bank order was applied. A full `REFUNDED` or `REVERSED` notification may be accepted syntactically, but for an already-applied order the state machine does not reverse token entitlements, subscriptions, partner commission, or revenue.

This is a confirmed application-code coverage gap. It is not evidence that a specific real payment was mishandled. The bank's authoritative event semantics and current GetState behavior must be validated against the official contract before changing status transitions.

### Subscription lifecycle atomicity gap

The T-Bank order-application SQL does place the top-up credit, subscription replacement/insert, subscription event, and order state transition in one transaction. However, the general application helpers in `subscriptions_db.py` (`cancel_user_subscription`, `set_user_subscription`, `extend_user_subscription`, and `merge_user_subscription_records`) perform multiple PostgREST operations. For example, plan replacement and new-row insertion are separate requests, and event insertion occurs separately. The visible application layer therefore cannot guarantee all-or-nothing behavior for those non-T-Bank administrative/account-merge paths.

A future consolidation should route paid subscription state changes through one idempotent database transaction, preserve already-paid time, and keep administrative actions separately audited. Do not silently cancel or shorten an independently paid term when reconciling a refund for an older payment.

### Partner payout idempotency is conditional

`create_partner_payout()` calls `partner_create_payout_idempotent` only when an idempotency key is supplied; without a key it falls back to `partner_create_payout`. The client validates a supplied key, but the deployed RPC definition and unique constraints are not present in this source snapshot. Thus the user-facing retry path is only demonstrably idempotent when the caller supplies the key and the installed RPC enforces it. The admin paid/rejected transitions are also RPC-backed and need their deployed definitions inspected for state-transition guards and audit atomicity.

### Required follow-up tests

1. Notification with `PARTIAL_REFUNDED` and `PARTIAL_REVERSED` is authenticated and routed to a refund reconciliation path, not mistaken for a pending cancellation.
2. Partial and full refund after order state `applied` create exactly one payment-level refund record per verified bank event.
3. Duplicate/out-of-order bank notifications cannot double-adjust tokens, subscriptions, partner commissions, or revenue.
4. Older purchase refund leaves newer independently paid subscription terms intact.
5. Partner payout creation with the same idempotency key returns the same payout; different keys create distinct requests only when policy allows.
6. Concurrent admin payout state transitions cannot mark the same payout paid and rejected or apply either transition twice.
7. Subscription cancel/set/extend/account-merge operations either commit their state and event together or roll back together.

No webhook behavior, RPC, database schema, subscription, partner payout, or payment record was changed by this audit.

## 23. Existing isolated SQL candidates and their scope

The repository already contains `docs/ATOMIC_REFUND_SOURCE_CANDIDATE.sql` and `tests/sql/atomic_refund_source_regression.sql`. The candidate is explicitly marked for disposable PostgreSQL CI only and includes a strict baseline guard over the existing refund RPC body and ACL before replacing it.

The candidate's application scope is limited to verified generation refunds for the listed model reasons (Seedance 2.5, Wan 3.0, HappyWan, Nano Banana 3, GPT Image 2.6 Flare/Sunburst). It:
- maps each refund reason to its exact original charge reason;
- serializes by generation reference with transaction-scoped advisory locks;
- locks and validates the original debit by user, model reason, exact amount and selected metadata;
- rejects missing, ambiguous, cross-user, cross-model or conflicting source debits;
- detects existing refund credits and legacy `workspace_video_refund` credits;
- updates the balance and inserts the refund ledger row in the same transaction;
- preserves the existing function signature and checks execution privileges.

The SQL regression fixture exercises valid one-time refunds and negative cases, including wrong amount/user/metadata, missing source, unsupported reason, cross-model source, duplicate ledger ID, legacy alias credit and ambiguous debit.

**Important boundary:** this candidate is not a T-Bank cash-refund implementation, does not create token-lot spend allocations, does not reconcile paid subscription terms or partner commissions, and does not prove that the candidate has been installed in any deployed database. It must remain a CI-only candidate until the actual staging function definition and ACL are captured and compared to its preflight baseline.

The partner top-up guard in `sql/20261216_partner_topup_idempotency_guard.sql` similarly depends on the deployed `partner_commissions_source_payment_id_key` unique constraint and existing RPC signature. Its PostgreSQL test creates a disposable database and fixture; this is useful evidence for the guard's concurrency design, but it does not establish that the same constraint and wrapper are installed in the live staging project.

No candidate SQL was applied by this audit.

## 24. Provider refund identity and payment-state contract

The current T-Bank application model stores one order row and only the original `PaymentId`. It has no separate refund-operation table or persisted refund-operation identifier. A payment status is therefore not a sufficient event identity for accounting multiple partial refunds.

The official T-Bank Cancel API documents `MerchRefundId` as a refund identifier that helps distinguish otherwise identical refund operations in notifications and may be supplied by the merchant. This is the preferred correlation key for a refund operation, subject to confirming the exact request/notification field behavior for the configured EACQ API version and terminal. Do not deduplicate all partial refunds by `PaymentId + status + Amount`: two legitimate partial refunds may have the same amount.

Official status contract:
- `PARTIAL_REFUNDED`: partial refund of a confirmed payment.
- `REFUNDED`: full refund of a confirmed payment.
- `PARTIAL_REVERSED`: partial cancellation/reversal of an authorized payment.
- `REVERSED`: full cancellation/reversal of an authorized payment.
- `REFUNDING` and `REVERSING`: intermediate states; they must not be booked as completed cash refunds.

The current handler's allow-list omits `PARTIAL_REFUNDED` and `PARTIAL_REVERSED`, and the reconciliation function has no refund branch for `applied` orders. The existing `nabex_tbank_orders` table permits only `pending`, `applied`, and `canceled` states and stores no refund history. Do not overload the order state with refund state: an order may remain applied while having zero, one, or several completed refund operations.

### Refund-operation ledger design (proposal, not executable SQL)

Introduce an append-only refund-operation record keyed by:
- terminal key and original bank payment ID;
- merchant refund identifier (`MerchRefundId`) as the stable external operation key;
- operation kind (`refund` for confirmed money or `reversal` for authorization cancellation);
- requested/confirmed amount in kopecks, currency, verified provider status, timestamps, and a minimal redacted metadata envelope.

Enforce a unique constraint on the provider refund identity within its payment/terminal scope. Persist the verified provider event before triggering downstream effects, using a transactional outbox or a single DB transaction to ensure that each accepted refund operation is applied exactly once. A repeated notification for the same `MerchRefundId` returns the previously recorded result; a different refund ID with the same amount is a distinct valid operation.

Do not infer a new refund amount from the difference between successive `GetState.Amount` values. Treat payment-level state as a cumulative snapshot only if the official contract for the configured API version explicitly defines it that way; use the verified operation-level amount and stable refund ID for the accounting entry.

### Separate accounting consequences

- A completed `PARTIAL_REFUNDED` / `REFUNDED` operation creates a cash-refund record and a negative revenue/settlement entry. It does not automatically imply a proportional token clawback.
- A completed `PARTIAL_REVERSED` / `REVERSED` operation cancels an authorization; it is not the same accounting event as refunding captured funds. For the current one-stage `PayType=O` flow, confirm whether these statuses are reachable before implementing their handling.
- Token entitlement correction must be calculated from purchase lots and spend allocations, not by subtracting a percentage from the current aggregate balance. If provenance is unavailable, create a review-required adjustment rather than a negative balance.
- Subscription correction must preserve separately paid terms and never revoke access attributable to a different payment.
- Partner commission correction must distinguish pending, available, reserved-for-payout, and already-paid amounts. Already-paid amounts require a separate receivable/recovery workflow, never silent balance mutation.
- Revenue reporting must preserve gross payment and record refunds as separate contra-revenue entries; never delete or rewrite the original payment.

### Verification gates

Before implementation, capture a signed/verified sample notification for a real test-terminal refund with sensitive fields redacted, confirm whether `MerchRefundId` is present and how it is signed, verify the response contract for `GetState` / order history, and test two same-amount partial refunds with distinct merchant refund IDs on an isolated database. No real refund request should be sent during these tests.

## 25. Safe token-entitlement correction for a cash refund

This section defines the decision model for a T-Bank cash refund. It is not a production policy and does not authorize token debits, negative balances, or automatic refund initiation.

### Separate the money amount from the token quantity

A bank refund is denominated in kopecks; a token entitlement is an integer quantity. Do not assume a universal conversion between them. The original order may include a token top-up, a subscription term, a promotion, a discount, or bundled benefits. Before converting a partial cash refund into a token adjustment, resolve the exact original order composition and the documented refund policy.

For a pure token-only order with a verified fixed unit price, the theoretical token-equivalent may be calculated from the original order ratio, but the rounding direction and minimum refundable unit must be explicitly specified by product/accounting policy. Do not choose floor/ceil behavior in code by intuition. For mixed token-plus-subscription orders, or orders with discounts/bonuses, require an explicit allocation of the paid amount to each entitlement; otherwise mark the token adjustment `review_required`.

### Per-purchase lot accounting

For each source purchase lot, preserve:
- `purchased_qty`: original tokens credited by that payment;
- `spent_qty`: tokens allocated to completed debits;
- `generation_refunded_qty`: tokens restored because a generation failed, linked to the exact original debit allocation;
- `cash_refund_reserved_qty`: unspent tokens reserved for a verified cash-refund adjustment but not yet removed;
- `cash_refunded_qty`: tokens actually removed from this lot after the refund adjustment commits;
- `remaining_qty`: currently spendable tokens in the lot.

The invariant is:

`remaining_qty = purchased_qty - allocated_spend_qty + generation_refunded_qty - cash_refunded_qty - other_explicit_adjustments`

All quantities must be non-negative; `remaining_qty` cannot exceed the lot's permitted entitlement after adjustments. The aggregate user balance must reconcile to the sum of all eligible lot balances plus explicitly classified legacy/bonus/manual buckets.

### Decision sequence for a verified cash refund

1. Verify the bank refund operation identity, payment, amount, currency and final status.
2. Resolve the original order and the exact entitlement components purchased by that payment.
3. Compute the token-equivalent only when the order composition and approved rounding/refund policy make it unambiguous.
4. Lock the source lot and the user's balance/provenance rows in one deterministic order.
5. Calculate the unspent quantity available in that source lot. Never use tokens from a different payment, bonus, or unrelated subscription.
6. Reserve only the verified unspent quantity for the refund adjustment. The reservation and refund operation must be idempotent and committed atomically with the refund ledger/outbox state.
7. If the refund policy implies more token revocation than the source lot still has unspent, do not debit the aggregate balance and do not create a negative balance. Record the spent portion as `consumed_entitlement_review_required`; require an approved policy decision for consumed benefits.
8. Commit the cash-refund accounting record independently from any unresolved entitlement correction, so the bank fact is not lost or falsely represented as fully reconciled.

### Worked cases (illustrative, not policy)

Assume one pure token purchase created a lot of 1,000 tokens. The values below demonstrate provenance arithmetic only; they do not prescribe how many tokens a particular ruble refund should revoke.

| Situation | Purchased | Spent | Generation restore | Unspent before cash refund |
|---|---:|---:|---:|---:|
| No usage | 1,000 | 0 | 0 | 1,000 |
| Partial usage | 1,000 | 300 | 0 | 700 |
| Failed generation restored | 1,000 | 300 | 100 | 800 |
| Fully consumed | 1,000 | 1,000 | 0 | 0 |

If a verified refund maps to 400 tokens:
- no usage: reserve/remove 400 from this lot;
- partial usage: reserve/remove at most 400 from the 700 unspent;
- restored generation: use the lot's restored balance, not a new unrelated credit;
- fully consumed: remove zero automatically and flag the consumed entitlement for policy review.

If the refund maps to more tokens than remain unspent, the excess is not taken from another lot. The system records an unresolved entitlement amount and does not fabricate a negative balance.

### Atomicity, concurrency and audit requirements

- The cash-refund event, unique refund-operation key, token reservation/removal, contra-revenue entry, and outbox event must be committed atomically where they share one database boundary.
- A worker must not call a generic `add_tokens()` or debit helper outside the transaction to complete the same refund.
- Concurrent partial refunds for one payment must serialize on the payment and lot rows; the sum of completed/reserved refund allocations cannot exceed the verified purchase entitlement or the bank-confirmed refund ceiling.
- Replays with the same `MerchRefundId` return the existing result. A distinct refund ID is a new operation and must be checked against cumulative provider-confirmed refunded amount.
- Generation refunds restore the original debit allocation and must not inflate the cash-refundable purchase lot beyond the original entitlement.
- Every manual decision records actor, reason, source payment/refund ID, before/after quantities, and timestamp.

### Required scenario matrix

1. Two same-amount partial cash refunds with different refund IDs.
2. Duplicate delivery of one refund ID.
3. Two concurrent refunds that together approach/exceed the original purchase amount.
4. Partial refund after some tokens were spent.
5. Full refund after all tokens were spent.
6. Generation refund followed by cash refund; no double restoration.
7. Multiple purchase lots and bonus tokens; no cross-lot clawback.
8. Token-only order versus subscription-only and mixed orders.
9. Discounted order and fractional token-equivalent rounding boundaries.
10. Legacy balance with incomplete lot history; no automatic clawback.
11. Refund for an older payment while a newer subscription remains active.
12. Failure between refund recording and outbox delivery; replay completes exactly once.

No token policy, SQL migration, live balance adjustment, or payment behavior was changed by this design section.

## 26. Subscription and partner payout consequences of refunding an older payment

### T-Bank paid subscription purchase behavior (verified in repository SQL)

The current `nabex_apply_tbank_order` transaction:
- locks the T-Bank order row and validates terminal, payment ID and exact amount;
- credits tokens and marks the order applied in the same SQL transaction;
- for a subscription purchase, finds the latest `expires_at` only among active rows with the same `plan_code`;
- marks every active subscription row for the user as `replaced`;
- creates a new active row whose expiry is `greatest(now, previous_end_for_same_plan) + duration`;
- writes the subscription event and order state in the same transaction.

This means repeated purchases of the same plan preserve the previous same-plan paid end date. A purchase of a different plan replaces the previous active row and does not carry its remaining time into the new plan. That may be the intended plan-change policy, but it must be made explicit before refund reversal is designed.

**Refund rule:** never reactivate or cancel subscriptions based only on "the refunded order was old" or "the user currently has an active subscription". Resolve the exact subscription row(s) whose `payment_id` references the refunded order. A refund for an older replaced subscription must not alter a newer active subscription created by a different payment. If the refunded purchase was the source of the current active term, calculate the remaining paid entitlement from that exact row and approved refund policy. If the row has since been superseded, preserve the newer row and route any consumed/overlapping entitlement question to review.

### General subscription helper risk (application code)

The general `set_user_subscription()` helper marks active rows as `replaced`, inserts a new active row, and writes the event through separate PostgREST operations. `cancel_user_subscription()` similarly updates rows and then writes an event separately. `extend_user_subscription()` updates the expiry and writes its event separately. A failure can therefore leave subscription state and audit events out of sync. These helpers are not equivalent to the atomic T-Bank SQL path.

Account subscription merge is also multi-step: it moves the winning row, replaces losing rows, then writes events. It has retry-aware ordering but is not a single all-or-nothing transaction. A cash refund must not be coupled to this best-effort merge path.

### Partner commission and payout states (verified application code)

- Top-up commissions are keyed to the source payment through `apply_topup_event()`; the guarded SQL wrapper relies on the unique `partner_commissions.source_payment_id` constraint to prevent duplicate commission rows under a race.
- A partner payout request is only routed through `partner_create_payout_idempotent` when the caller supplies an idempotency key. Without a key, the application deliberately falls back to `partner_create_payout`; do not assume every client retry is idempotent.
- Admin transitions use separate RPCs `partner_mark_payout_paid` and `partner_reject_payout`. Their deployed function bodies and state-transition constraints are not present in the repository snapshot, so atomicity, legal transition graph, and duplicate-transition behavior remain unverified.
- A commission may already be included in a payout request or paid to a partner. A payment refund must not blindly subtract from `partner_balances.available_balance_rub` or `paid_total_rub`.

### Required commission reversal model

Tie each commission to the original source payment and keep the original commission row immutable. On a verified cash refund, create a separate commission-adjustment record linked to the exact refund operation and commission row. Its policy decision must account for:
1. commission still pending/unavailable;
2. commission available but not reserved;
3. commission reserved in a pending payout;
4. payout rejected and funds returned to availability;
5. payout already marked paid;
6. multiple partial refunds against one source payment.

For pending/available commission, a transactional adjustment may reduce the eligible amount only after locking the commission and partner balance. For a commission reserved in a payout, coordinate the adjustment with that exact payout; do not mutate a payout amount after submission without an explicit state transition. For an already-paid payout, record a partner receivable/recovery case for manual handling; do not create a negative partner balance or silently rewrite paid history.

### Required scenario tests

1. Refund an older replaced subscription while a newer different-payment subscription is active; the newer subscription remains unchanged.
2. Refund the payment that created the current active subscription; only the linked entitlement is considered.
3. Two same-plan purchases extend the term; refund one source payment and verify the exact policy for the remaining term.
4. Different-plan purchase supersedes an old plan; test and document whether remaining old-plan time is forfeited or credited.
5. Failure between subscription row update and event insertion is detectable and recoverable.
6. Merge source and target subscriptions, then refund either source payment; preserve exact payment provenance.
7. Refund a payment whose partner commission is pending, available, reserved, rejected from payout, or already paid.
8. Duplicate/out-of-order refund notifications cannot create duplicate commission adjustments.
9. Payout request replay with the same idempotency key returns the same payout; clients without a key are not assumed retry-safe.
10. Concurrent paid/rejected admin transitions cannot both succeed; verify actual RPC locking and state guards on isolated PostgreSQL.

No subscription, commission, payout, payment, token balance, SQL migration, or deployed RPC was changed by this audit.

## 27. T-Bank partner outbox acknowledgement must validate business result

A further review of `app/services/tbank_payments.py` found a concrete delivery-acknowledgement bug:

- `deliver_partner()` called `apply_topup_event()` but ignored its returned JSON result.
- `apply_topup_event()` can return a business rejection such as `{ok: false, reason: ...}` without raising a transport exception.
- `reconcile()` treats any non-exceptional return as successful delivery. If the Telegram notification also succeeds, `finish_delivery()` clears `next_check_at`.
- That could permanently acknowledge the partner outbox item even though the commission RPC explicitly rejected the event.

### Remediation implemented in this PR branch

`deliver_partner()` now requires a dictionary result with `ok is True`. Any malformed or rejected result raises a bounded `RuntimeError` containing only the returned reason. This leaves the durable retry marker intact so the recovery loop can retry. Successful idempotent duplicate responses remain accepted.

A regression test covers both the accepted result and a business-level rejection. This change does not modify payment confirmation, token crediting, partner commission policy, database schema, RPC definitions, or any deployed environment.

### Remaining verification

- Confirm the new unit test and T-Bank preflight CI pass on the current PR head.
- Verify that the deployed partner RPC returns a stable `ok: true` shape for both newly created and duplicate commission events.
- Keep reconciliation pending when the partner RPC response is missing, malformed, or rejected.

## 28. YooKassa partner outbox enqueue failures must reach the webhook boundary

A cross-provider review found a second partner-delivery acknowledgement gap in the YooKassa path:

- `_yookassa_post_apply_side_effects()` attempted to enqueue the partner top-up event but swallowed all exceptions.
- `_enqueue_partner_topup_event()` also swallowed Redis/queue exceptions and returned no delivery result.
- YooKassa payment intent is already marked `applied` before post-apply partner enqueue. The periodic payment recovery query selects only `pending` and `processing` intents, so an applied intent is not independently revisited by that recovery loop.
- As a result, a transient queue failure after successful credit could be acknowledged to YooKassa with HTTP 200 and never retried by our own payment recovery path.

### Remediation implemented in this PR branch

- `_enqueue_partner_topup_event()` now returns a boolean delivery result and supports an explicit `raise_on_error=True` mode.
- Existing non-YooKassa callers retain best-effort behavior by default, avoiding a behavior change to Telegram Stars checkout.
- YooKassa post-apply explicitly opts into error propagation. A queue failure therefore escapes the webhook handler, producing a non-2xx response so YooKassa can retry the notification.
- The queue worker remains responsible for idempotent commission application using the stable source payment ID.
- Added offline tests proving queue errors propagate for YooKassa and legacy best-effort callers keep their previous non-raising contract.

### Remaining operational limitation

This improves provider-triggered retry signaling but is not a substitute for a database-backed partner outbox. If the provider exhausts webhook retries, or the webhook is not delivered again, an already-applied payment is not currently selected by the YooKassa payment recovery query. A future durable outbox should persist partner-delivery state independently of payment state and be drained by a worker. Do not mark the partner side effect complete solely because token credit is complete.

No payment, token, commission, subscription, database schema, or production setting was changed by this source update.

