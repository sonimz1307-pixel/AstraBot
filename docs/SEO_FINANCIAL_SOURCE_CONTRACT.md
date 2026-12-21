# SEO conversion integration: source contract and rollout gates

Issue #47 / draft PR #48. Offline only; this document authorizes no runtime
change, new customer data storage, database migration or production release.

## Verified source code, not verified live coverage

Reviewed analytics branch commit `632102406f1cfcc79e265f69d762a711ee03dfb2`.
That branch's existing financial reconciliation should be reused, not duplicated
or merged wholesale with this PR. Existence in Git does not prove a migration
is applied or a data feed is complete in production.

| Input | Existing code/source | Required evidence before use |
|---|---|---|
| Tagged starts | `telegram_seo_counters.py` (main) | Current Redis daily aggregates have update-digest deduplication but no customer link. No historical per-customer backfill. Tags indicate entry pages, not proven organic search traffic. |
| Identity | `billing_db.resolve_billing_user_id`, analytics/sql/011_customer_cohort_views.sql | Existing exact/linked account resolution; namespace collisions, ambiguous ownership, missing records and failures must remain unknown. Current snapshot is not historical link proof. |
| Registration | `db_supabase.track_user_activity` | Upsert / last_seen is not registration proof. Need authoritative first registration evidence with explicit timestamp and ownership; otherwise unknown. |
| T-Bank payment | `analytics/tbank_receipts.py`, analytics/sql/015_tbank_receipts.sql | Applied timestamp, original order, provider payment ID, exact positive integer kopecks, exactly one matching token credit and consistent owner/amount/provider/order metadata. Daily aggregate view alone cannot join to a cohort. |
| Cash refunds | `analytics/sql/004_yookassa_refunds.sql`, existing cash reconciliation | Confirmed actual monetary refund, original order/provider/account, distinct refund reference and timestamp. T-Bank reversals/partial refunds need authoritative evidence separately; token refunds are not cash refunds. |
| Payment fees | `analytics/payment_fee_import.py` | Stable fee ID, verified payment reference, matching account, converted RUB amount with evidence and effective date. Do not infer commissions from posted tariffs. |
| Provider costs | `analytics/provider_cost_import.py`, provider evidence / model profitability readiness | Stable cost entry and verified generation reference/owner, actual usage and paid unit cost / FX evidence. KIE credits are not rubles; catalogue price and ledger estimates are not actual cost. Include non-paying users' evidenced costs. |
| Partner rewards | Existing partner event flow | Verified financial reward, distinct event ID, original order, effective timestamp; corrections/reversals must be reconciled, not counted as new positive rewards. |
| Operating expenses / taxes | `analytics/financial_statement.py` | Complete reconciled amounts and explicit allocation basis; no arbitrary distribution by source. |

Use exact integer kopecks for final RUB amounts. Reject fractional kopecks
without an approved deterministic reconciliation/rounding policy. Provider and
ledger identities must be account-scoped to prevent collisions across merchant
accounts. Do not import raw payment identifiers into a public report.

## Reporting boundary

Existing MCP aggregate views must stay aggregate-only. They omit customer and
order identifiers deliberately; joining independent daily totals or distinct
counts cannot produce valid conversion or revenue attribution. Do not relax
MCP permissions or reconstruct identities from small cohorts. Existing
analytics/sql/013_metric_subgroup_privacy.sql specifies independent k>=5
suppression for financial subgroups; preserve the current privacy budget and
review total/subtotal differencing before exposing any new metric.

Offline calculation is first observed tagged touch within supplied history,
30-day conversion window, UTC timestamps. Existing financial daily views use
Moscow dates; do not join dates as if they were the same event time. Late
refunds and order-bound fees/rewards follow original purchases as of cutoff.
Cohort cash contribution (receipts less observed refunds and direct expenses)
is not accrued revenue, realized token-consumption revenue, net profit or
complete margin. Existing FIFO model-revenue calculation is a separate metric.
Missing feeds, incomplete evidence and unmatched amounts remain explicit.

## Proposed minimal future data path — approval required

1. Confirm purpose, privacy basis, retention and deletion mechanism before any
   new user-level processing. Use existing infrastructure only after capacity
   and durability checks. No change to payment paths or Supabase schema.
2. Consider a separate, opt-in, bounded Redis namespace on existing approved
   infrastructure, storing only a keyed pseudonymous Telegram subject digest,
   allowlisted source and event UTC time; no raw user/chat ID, email, name,
   prompts, or payment IDs. A keyed digest is still pseudonymous personal data,
   not anonymous. Secret supplied outside Git, distinct namespace/key purpose,
   documented rotation/erasure. Do not use unsalted ID hashes.
3. Proposed initial retention: at most 60 days for the new touch records,
   no sliding expiry on duplicates; enough for a bounded prospective 30-day
   observation and 30-day outcome window, subject to approval. Old observations
   expire, so late outcomes beyond retention are not attributable unless an
   independently approved retention/aggregate adjustment design exists.
   Do not claim lifetime first touch or reconstruct deleted histories.
4. Use only a verified Telegram start path. Idempotent event handling, atomic
   first-touch handling (including ties), bounded latency, no billing or
   partner side effects. Redis unavailability must fail open for normal bot
   operation, but analytics must mark evidence incomplete.
5. Any live identity/financial reconciliation runs only inside an approved
   restricted service boundary using existing authoritative sources with
   read-only access. Resolve account ownership and historical validity before
   matching; never export row-level data to ChatGPT/MCP or logs. Current mapping
   alone does not establish historical ownership. Avoid a new privileged
   database role unless separately reviewed and approved.
6. Start with synthetic staging tests. Evaluate Redis memory, eviction,
   retention, recovery, authorization, duplicate and ambiguous links,
   clock/cutoff boundaries, missing feeds, suppression/differencing, and
   failure isolation. Only then seek explicit approval for real data
   processing, any schema change, merge into main and controlled release.

## Current blockers

- No approved customer-to-source record exists; past aggregate counters cannot
  be converted into unique customers, registrations or attributed purchases.
- No verified live source completeness, registration history, T-Bank monetary
  refund feed or full cost/reversal evidence established by this review.
- No new storage or live financial data access approved by this draft.
- No dashboard numbers until approved prospective collection and reconciliation
  are working; do not present unknown as zero.

## Acceptance

Keep #48 draft until source/privacy review. Confirm test success on current
head. No additional paid services, paid generations, Supabase changes, main
merge or production deployment without separate authorization.
