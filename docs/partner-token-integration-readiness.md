# Partner token rewards: integration readiness gate

Status: implementation preparation only. Do not enable token mode or change production payment handlers until the gates below are closed.

## Confirmed runtime state

- T-Bank `deliver_partner(order)` calls `apply_topup_event()`.
- YooKassa recovery calls `apply_topup_event()`.
- `apply_topup_event()` intentionally refuses modes other than `rub`; it does not call `credit_verified()`.
- The new provider evidence reconciler can fetch current T-Bank GetState and YooKassa payment/refund state and write normalized evidence.
- The candidate SQL credit path requires a prepared settlement and fresh full-payment/no-refund evidence.
- No live provider route currently calls the token credit bridge.

## Critical design gap found before integration

The current candidate `partner_rewards_private.prepare_settlement()` starts from an existing `public.partner_commissions` row. In the current legacy flow, that row is created by `partner_apply_topup_commission_guarded`. But in `PARTNER_REWARDS_MODE=tokens`, `apply_topup_event()` deliberately returns a fail-closed result and does not create that legacy cash commission row.

Therefore the candidate flow cannot prepare rewards for new token-mode payments as currently designed. Do not solve this by calling the legacy cash RPC in token mode: that would recreate cash commissions and may mutate RUB balances.

## Additional pre-integration blockers

- The candidate `prepare_settlement()` also requires a row in `public.partner_balances` with zero available and pending RUB balance. The token-mode profile path was deliberately changed not to create legacy RUB balance rows. A brand-new token-mode partner therefore has no row and is rejected as `cash_balance_not_cleared`. The future design needs a separately reviewed cash-liability/exclusion record that can explicitly prove either (a) no legacy cash history exists or (b) all legacy liabilities were reconciled, without manufacturing a RUB balance row.
- The candidate currently rejects any non-rejected payout history, including already-paid historical payouts. That is intentionally conservative because the legacy payout schema has no per-commission allocation key, but it means existing partners with payout history require manual allocation/reconciliation and cannot be auto-migrated.
- Current top-up catalogue values inspected in `main.py` are 5/65, 20/210, 60/580, 100/940 and 200/1800 (tokens/RUB). The wholesale acquisition ratio 275,000/115,880 is a cost proxy, not the customer token-to-RUB ratio. The corrected unit economics are documented separately. Top-up pack definitions currently do not expose a distinct bonus-token field; verify the authoritative sale/bonus split across all payment creation paths before relying on a token quantity.

## Offline candidate now implemented

The branch now contains `scripts/partner_token_purchase_events.sql`, a separate candidate pipeline that removes the legacy `partner_commissions` dependency:
- unique token purchase events keyed by provider + native payment ID;
- preparation from applied T-Bank orders / YooKassa intents, immutable referral binding and reviewed partner identity;
- per-partner cash-exclusion review, with zero-balance/no-history handling for new partners;
- verified credit with fresh provider evidence, source re-checks, idempotent receipt and fractional carry;
- the existing `nabex_partner_reward_summary` RPC contract updated to read token purchase events for website and Telegram;
- dashboard totals switch to review when the latest stored provider evidence reports a refund;
- no writes to legacy RUB commission, balance or payout tables.

The disposable PostgreSQL CI harness now exercises both providers through prepare + credit + replay, checks no RUB rows are created, checks post-credit refund evidence blocks replay and changes the summary to review, and checks uncleared RUB liabilities block preparation. This is offline fixture coverage only, not a deployment to Timeweb.

## Required architecture before provider integration

Create a separate token reward purchase/event record, isolated from the legacy cash commission and payout tables. Its unique business key is the provider + provider-native payment ID and its immutable source facts must include:
- provider and provider-native payment ID;
- authoritative buyer/referred-user identity and canonical account mapping;
- the one-time referral partner binding;
- paid token quantity excluding promotional bonuses;
- gross amount in integer kopecks and currency;
- purchase type (standalone top-up only; subscriptions excluded);
- immutable source order/intent reference;
- idempotency and audit metadata.

The trusted settlement preparation step must derive these facts from existing payment order/intent rows and the referral binding, not webhook metadata or client input. It must not create or update `partner_commissions`, `partner_balances`, or `partner_payouts`.

Then the existing verified-credit principles can be reused:
1. verify current provider state directly;
2. persist normalized, fresh refund evidence;
3. reject partial/full refunds, reversals, amount/currency/user mismatches;
4. credit 10% of paid tokens using per-partner fractional carry;
5. write one idempotent token ledger receipt;
6. re-check provider evidence on replay;
7. expose only verified totals to the website and Telegram.

## Required tests before integration

- T-Bank and YooKassa each create exactly one token purchase event for a confirmed top-up.
- Duplicate webhook, concurrent recovery and lost acknowledgement create one reward only.
- Subscription bundles and promotional bonus tokens are excluded.
- Referral cannot be rebound after the purchase.
- Partial/full refunds and reversals block credit; a refund after a previous credit enters a separate review/reversal workflow.
- Payment amount, currency, buyer, provider account and native payment ID must match durable source records.
- A failure to persist the token reward event must not acknowledge/clear the payment outbox.
- Token mode never calls legacy cash commission RPC and never mutates RUB partner balances or payout rows.
- Workspace and Telegram show the same verified total, fractional carry and pending/review status.

## Recurring refund audit candidate now implemented

The provider evidence model was hardened after a further contract review: a partial T-Bank refund is now recorded with an explicit monotonic `refund_detected` flag. The pipeline does not infer an exact refund amount from the GetState status response. Once any refund/reversal is observed, a later clean response cannot erase that flag; the reward remains in review. This avoids fabricating a monetary amount while still failing closed.

The branch now also contains:
- `public.nabex_list_partner_token_payments_for_refund_audit()`: bounded service-role-only queue that selects token purchase events with missing or older-than-two-minute provider evidence.
- `refresh_due_partner_token_evidence()`: refreshes T-Bank GetState and YooKassa payment/refund state; one failed provider lookup does not prevent other rows from being checked.
- Existing `worker_chat.py` now runs the opt-in audit loop under a Redis distributed lease, so multiple chat-worker replicas do not duplicate provider status requests. It is inert unless both `PARTNER_REWARDS_MODE=tokens` and `PARTNER_TOKEN_REFUND_AUDIT_ENABLED=1` are explicitly set. It only refreshes evidence; it never credits tokens or changes balances.
- PostgreSQL tests for the stale-evidence queue, and unit tests for worker opt-in, Redis lease protection and provider failures.

This is source/CI preparation only. The updated chat worker has not been deployed with token mode enabled. The summary requires evidence no older than five minutes; if the audit worker falls behind or provider access fails, the UI fails closed to review rather than displaying stale verified totals.

## Remaining checks before integration

- Run the read-only schema audit on the actual Timeweb staging database and reconcile every table/column/type/constraint/index/trigger against the candidate SQL.
- Verify the production-like staging role ownership and PostgREST grants for the private functions and public service-role bridges.
- Deploy and observe the opt-in refund audit worker in staging after the schema audit and candidate migration are approved; verify its schedule, provider rate limits, lag, failures and alerting. It is not deployed or enabled yet.
- Decide and implement the accounting policy for a refund that arrives after partner tokens were already credited (and possibly spent). Current candidate behavior blocks replay and hides totals in review, but deliberately does **not** debit partner tokens automatically. A safe reversal/debt/manual-review process is still required before live integration.
- Confirm actual paid token quantities for all payment creation paths, including any promotions or admin-only top-ups. Current public `TOPUP_PACKS` contain no separate bonus field, but all paths must be checked.
- Then integrate the T-Bank and YooKassa adapters to call refresh provider evidence -> prepare token event -> refresh provider evidence again immediately before verified credit, preserving durable outbox retry and never acknowledging a failed token event.
- Run end-to-end website + Telegram tests and verify no duplicate rewards, no RUB ledger mutations, and no loss of existing cash liabilities.

## Release boundary

Only after a separate token purchase/event table and preparation/credit RPC are validated against the actual Timeweb staging schema, and all provider + site + Telegram tests pass, can the two payment adapters be integrated. Production, historical cash liabilities and real payouts remain untouched until separately approved.

### Manual review of post-credit refunds

On an isolated database with the candidate schema installed, run
`scripts/partner_token_refund_review.sql` as an authorized internal reader.
The report joins recorded reward receipts to provider observations and checks
the ledger entry. It does not expose buyer identities or bank payment IDs.
Use the event UUID for internal reconciliation. A missing amount is unknown,
and the largest observed refund is not necessarily the final provider total.
Check current provider records before resolving a case. Flagged events leave
the automatic refresh queue. Read all three result sets from the same snapshot.
The second lists purchase events missing a receipt, provider evidence or both.
A refund observation without a receipt appears there. An absent observation
does not rule out a refund. Check for in-flight work before investigating.
The third counts applied top-up source rows with a nonblank payment ID and
no corresponding event, grouped by provider and reviewed partner with a unique
referral. It includes historical purchases, duplicates and deliberate holds
such as unpaid cash obligations. It cannot establish a right to payment.
Never backfill or credit from these counts.

Never treat the credited column as debt. Review fractional carry, subsequent
spending and any ledger discrepancy separately. The query creates no database
objects, changes no balance and does not resolve or clear review flags.

### Workspace payout retries in RUB mode

The web client now requires the existing keyed payout RPC. Verify its deployed
signature, grants, ownership and atomic reservation on staging before release.
Check simultaneous identical requests, conflicting payloads and key isolation
between partners. A missing RPC must block submission without an unkeyed retry.
A timeout retains a random request key in localStorage scoped to the partner
profile ID. Web Locks serialize submissions between tabs on the same origin
and browser profile. A confirmed response clears the key. After uncertainty,
check history and retry only with the original details. Escalate unresolved
conflicts for review. Browser data deletion, another browser or another device
cannot share this protection. Missing locks or unavailable storage prevent
submission. No payment card data is persisted for retries.

### Disposable payout concurrency model

The offline PostgreSQL runner exercises a test-only schema and synthetic
destination labels. This is a reference for staging acceptance, not the
deployed payout function. Four same-key callers must receive one ID. Key
reuse with a changed amount or destination must fail. Separate partners
can use the same key. Failure before commit must release the reservation.
Independent keys must not overdraw the available balance. The proposed rule
groups matching partner, amount and synthetic destination while a request
is pending or processing. Each additional key binds to the original payout,
including after payment or rejection. A new key may start another matching
request only after the previous one leaves those states. This also delays
intentional identical concurrent requests. Different destinations remain
independent. Before adoption, agree on the business rule and verify a reliable
destination identifier. Never use card last-four digits alone. The fixture
does not define the deployed RPC or its response for a rejected replay.

## Additional payment-path audit: Telegram Stars

A source-level audit of `main.py` found a separate Telegram Stars top-up path. Ordinary Stars purchases call `_enqueue_partner_topup_event()` with provider `telegram_stars`; the current token-mode consumer allow-list accepts only `tbank` and `yookassa`, and the candidate token purchase table also accepts only those two providers. Therefore Stars partner rewards fail closed in token mode and are not integrated into the candidate token reward pipeline. Do not silently treat this provider as T-Bank or YooKassa, or infer refund evidence from Telegram metadata. Before enabling token mode globally, either add a provider-authenticated Stars charge/refund evidence adapter and a distinct immutable payment source, or explicitly keep Stars purchases on a separately supported legacy RUB route until migration is reviewed.

The admin-only `telegram_stars_admin_200` invoice is deliberately excluded from partner/referral analytics and must remain excluded.

Current public `TOPUP_PACKS` contain paid token quantities only and no separate bonus-token field. This confirms the public catalogue split, not every possible admin/manual grant path. Continue excluding admin grants, promotional grants and subscription bundles from partner-paid-token calculations.
