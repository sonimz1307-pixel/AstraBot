## Fail-closed Telegram/workspace referral identity resolution

The Telegram-to-workspace resolver may use the raw Telegram ID only after a
successful lookup proves that no linked workspace account row exists. If the
Supabase client is unavailable or the lookup raises, the canonical identity is
unknown; return the unresolved sentinel and do not enqueue/acknowledge a
partner top-up. This prevents a transient lookup outage from being mistaken for
a legitimate `no_referral` result. Unit tests cover no client, successful
unlinked lookup, successful linked lookup, and lookup failure. No live database
was queried or modified.

## Partner commission no-referral outcome

A successfully paid T-Bank order may belong to a buyer who has no referral.
The partner RPC outcome `{"ok": false, "reason": "no_referral"}` is an explicit
business no-op and must not keep the T-Bank delivery marker retrying forever.
Only this exact outcome is acknowledged as a no-op. Transport errors,
malformed responses and other negative commission outcomes remain retryable.
This contract is covered by an isolated unit test; the live RPC response still
requires confirmation in an approved staging billing environment.

# T-Bank refund/reversal work — staging gate

## Current finding

The current T-Bank integration credits tokens and/or activates a subscription through
`nabex_apply_tbank_order` when the bank reports `CONFIRMED`. The order schema currently
allows only `pending`, `applied`, and `canceled`. The notification handler treats
`REVERSED` and `REFUNDED` as cancellation-like terminal statuses and does not create a
compensating ledger entry, reverse a subscription, or reconcile a partner commission.
It does not accept the partial states `PARTIAL_REVERSED` or `PARTIAL_REFUNDED`.

The official T-Bank EACQ documentation distinguishes:
- `REFUNDING` and `REVERSING`: in-progress operations; do not treat them as completed financial outcomes.
- `REVERSED`: full cancellation of an authorized, not yet confirmed payment;
- `PARTIAL_REVERSED`: partial cancellation of an authorized payment;
- `REFUNDED`: full refund after a confirmed payment;
- `PARTIAL_REFUNDED`: partial refund after a confirmed payment.

A partial operation is initiated through the EACQ `Cancel` method with an explicit
`Amount`; when fiscal receipts are enabled, partial refunds also require the relevant
receipt positions and amounts. These are different business events and must not be
collapsed into one generic cancellation path. The current `matches_order` allowance for
amounts less than or equal to the original amount is not sufficient proof of the bank's
cumulative-refund semantics and must not be used to calculate a refund delta.

Official references:
- [T-Bank: Cancel and refund payment](https://developer.tbank.ru/eacq/scenarios/cancel_confirm/)
- [T-Bank: Get payment state](https://developer.tbank.ru/eacq/api/get-state)
- [T-Bank: payment status reference](https://developer.tbank.ru/funding/intro/developer/operation-statuses)

This is a release blocker for refund/reversal correctness.

## Webhook acknowledgement and retry policy

The current notification route returns `200 OK` only when `handle_notice()` completes; unexpected processing failures become HTTP `503`. Signed `REFUNDING` / `REVERSING` notifications are informational: after validating the order identity they are acknowledged without mutating financial state. Unsupported final refund/reversal outcomes remain unacknowledged instead of returning a false success.

This is a temporary fail-safe, not a durable event-processing architecture. T-Bank's official EACQ notification documentation states that when it does not receive HTTP 200 with body `OK`, it retries hourly for 24 hours, then daily for a month; undelivered notifications are moved to an archive and retained for 90 days. Therefore, a persistent 503 can create a prolonged retry stream and eventually requires manual replay from the bank archive.

Required next step before production-grade refund handling:
1. Introduce a durable, idempotent notification inbox with verified event payload metadata.
2. Persist an event successfully before acknowledging it with HTTP 200 / `OK`.
3. Process accepted events asynchronously with bounded retries, dead-letter/manual-review state, and alerting.
4. Never acknowledge a refund event before it is durably recorded; never keep returning 503 indefinitely as the only recovery mechanism.
5. Keep the existing 503 behavior until durable acceptance exists; changing it to unconditional 200 would risk permanently discarding refund evidence.

Official notification retry semantics: https://developer.tbank.ru/eacq/intro/developer/notification/

## Confirmed application-level failure paths

The current `app/services/tbank_payments.py` implementation has three separate gaps:

1. `CANCELED` currently groups `REVERSED` and `REFUNDED` with pre-settlement terminal statuses.
   The reconciliation path then calls `cancel_pending`, which only changes rows whose local
   state is `pending`. It has no compensation path for an order already in `applied`.
2. The webhook status allowlist does not include `PARTIAL_REVERSED` or
   `PARTIAL_REFUNDED`. Those notifications are ignored rather than reconciled.
3. `matches_order` currently accepts an amount less than or equal to the original amount
   for selected refund statuses, based on an unverified assumption that `GetState.Amount`
   means the remaining amount. This is not a safe basis for a refund delta.

Do not fix these by simply adding the two partial statuses to `CANCELED`. That would
still conflate authorization release with refund of a settled payment, and could mark a
settled purchase as canceled without reversing its entitlement or partner accounting.

## Partner referral eligibility is not yet verified

Both payment paths pass a positive referred-user identifier to the partner
commission RPC. The shared Telegram-to-workspace resolver falls back to the
original positive Telegram user ID when no linked workspace account is found;
it does not establish that a partner referral exists.

The T-Bank delivery path and the YooKassa Redis worker now require an explicit
successful RPC result before considering partner delivery complete. This is
correct for genuine commission failures, but the live RPC's response for a
legitimate buyer with no partner referral has not been verified from an
approved staging billing database.

Before release, verify the exact no-referral result:
- successful no-op: acknowledge delivery without creating a commission;
- documented benign no-referral result: explicitly classify it as a successful
  no-op in both delivery paths;
- transport failure, malformed response or genuine commission rejection:
  retain retry state and eventually expose the event for manual review.

Do not infer referral eligibility from the account resolver, synthetic SQL
labs, or mocked unit tests. No Supabase or Production access is part of this
preflight, so this remains an explicit staging verification gate.

## Source payment identity constraint

The current partner commission table preflight requires a global unique
constraint on `source_payment_id`, not a composite unique constraint on
(`payment_provider`, `source_payment_id`). Existing payment paths currently
namespace some identities (for example T-Bank uses a `tb-` prefix and Telegram
Stars uses `stars:`), while YooKassa uses its provider payment ID directly.
This reduces practical collisions but is not equivalent to a database-enforced
provider-scoped identity.

Before a production schema change, choose and verify one canonical strategy:
1. migrate the commission uniqueness constraint to
   (`payment_provider`, `source_payment_id`) after auditing existing rows and
   all RPCs; or
2. formally guarantee a provider-prefixed canonical source ID in every caller
   and test that contract across YooKassa, T-Bank and Telegram Stars.

Do not claim provider-scoped uniqueness from the current global constraint.

## Provider status versus local financial state

Keep the provider's raw status and the application's financial disposition separate.
The provider status is evidence to reconcile; it is not itself permission to mutate a
balance. Proposed handling boundary:

| Provider status | Payment phase | Required application action |
| --- | --- | --- |
| `CONFIRMED` | Settled | Verify original payment identity and amount; apply the purchase exactly once. |
| `REVERSED` | Authorization not settled | Verify with `GetState`; do not create a token credit or a refund credit. |
| `PARTIAL_REVERSED` | Authorization not settled | Reconcile the remaining authorized/settled amount using documented provider semantics; do not infer a settled refund. |
| `REFUNDED` | Settled, fully refunded | Reconcile cumulative refund to the original payment; create one immutable compensation event. |
| `PARTIAL_REFUNDED` | Settled, partly refunded | Reconcile cumulative refund and apply only the newly verified delta, once. |
| Any unknown or contradictory status | Unknown | Preserve current accounting state, record a reviewable reconciliation failure, and do not mutate entitlements. |

This table is a conservative application contract, not a claim that `GetState` exposes
a particular amount field for every terminal/payment method. Exact provider amount semantics
must be confirmed before implementing any delta calculation.

The current EACQ GetState reference documents that the method returns a payment status,
but its rendered response schema does not establish a cumulative-refunded-amount field.
The Cancel reference documents Amount as the amount to cancel/refund in kopecks, and
documents the separate PARTIAL_REVERSED / PARTIAL_REFUNDED status outcomes. Therefore,
the requested Cancel amount must not be mistaken for a cumulative refund total, and the
existing GetState Amount assumption in the application must remain untrusted until
verified against the applicable terminal's sandbox response or a more specific official
response schema.

Official references checked:
- https://developer.tbank.ru/eacq/api/get-state
- https://developer.tbank.ru/eacq/api/cancel
- https://developer.tbank.ru/eacq/scenarios/cancel_confirm/


## Refund amount and event identity contract

- Preserve the original `Amount` and original `PaymentId` as immutable sale facts.
- Store refund amounts as integer kopecks. A refund request amount, a cumulative refunded
  amount, an outstanding/remaining amount, and an authorization amount are distinct values.
- Before implementation, prove which values the bank returns from `GetState` and the
  notification for full and partial refunds, using official documentation and sandbox
  fixtures. If cumulative refunded amount is not exposed, use a separately authenticated
  provider operation/history that provides it; do not guess by subtracting an ambiguous
  `Amount`.
- A stable event key must be derived from a provider-supplied unique operation identifier
  when available. If no unique refund operation identifier is supplied, serialize per
  payment and reconcile cumulative state before creating a delta event. Do not invent
  uniqueness from notification arrival time.
- Enforce `0 <= cumulative_refunded <= original_amount` and monotonicity under a row lock.
  A stale or out-of-order notification must never reduce the recorded cumulative amount.
- Reject currency, terminal, order, payment identity, amount, and state regressions before
  entering the compensation transaction.


## Why no executable migration is included yet

A safe refund implementation must be based on the exact staging schema and installed
function definitions. The current repository proves the application calls
`nabex_balance_change` and `partner_apply_topup_commission_guarded`, but does not
prove all deployed constraints, ledger uniqueness semantics, partner payout states,
or whether partner balances can be reduced/offset without corrupting paid-out history.
Inventing those contracts would risk changing user balances or partner liabilities.

## First step: metadata-only preflight

Run `sql/20261219_tbank_refund_staging_preflight.sql` against the explicitly identified
NABEX staging database using a read-only role. It returns catalog metadata only:
columns, constraints, indexes, RPC definitions/ACLs, RLS policies and triggers.
It does not select payment/customer rows and performs no DDL/DML.

Do not run it against Production. Do not apply a migration as part of this preflight.

## Required design after preflight

1. Preserve the original bank order and payment identity; store cumulative refunded amount
   in kopecks and a monotonic refund/reversal state.
2. Record each bank refund/reversal event under a stable provider event identity and
   serialize updates per order. Duplicate and out-of-order notifications must be no-ops
   or trigger a fresh authenticated `GetState` reconciliation.
3. Validate bank terminal, order ID, payment ID, currency and amount against the original
   order. Treat partial refund amount as a delta only after confirming T-Bank's documented
   `GetState` semantics; never infer a delta from an ambiguous remaining amount.
4. Reverse only the proportional token entitlement that remains attributable to the
   purchase. If some tokens were consumed, do not silently make the account balance
   negative or mint a compensating credit; create an auditable debt/chargeback state and
   block further paid entitlements only under an explicitly reviewed policy.
5. For subscriptions, calculate remaining paid time and overlapping purchases under a
   deterministic policy. Do not blindly deactivate a newer independently paid plan.
6. Reverse partner commission only for the actual original commission. If already paid
   out, create an offset/receivable for future commissions rather than rewriting payout
   history. Handle locked/in-flight payouts transactionally.
7. Keep immutable source and reversal ledger entries with links to the order and refund
   event; never edit/delete the original sale ledger row.
8. Add sequential, concurrent, duplicate, out-of-order, full, partial, already-spent-token,
   active-subscription, overlapping-subscription, unpaid-commission and already-paid-out
   partner tests.

## Release gate

No merge or deployment until:
- staging schema and RPCs are inspected;
- the migration is reviewed against the actual staging definitions;
- disposable PostgreSQL tests pass, including concurrency;
- the migration is applied and verified on the confirmed staging database;
- end-to-end bank notifications are tested with provider sandbox fixtures only.

Production, `main`, real payment attempts, and paid generations remain untouched.

## Pure policy prototype (no payment integration)

The isolated module `app/services/tbank_refund_policy.py` defines only deterministic,
side-effect-free rules:
- authorization reversals are distinct from refunds after settlement;
- only REFUNDED / PARTIAL_REFUNDED can enter refund-delta calculation;
- the caller must provide an independently verified cumulative refund in integer kopecks;
- duplicate cumulative snapshots produce a zero delta;
- stale snapshots, amounts above the original payment, malformed amounts, and status /
  amount contradictions are rejected.

This prototype does not call T-Bank, read the database, mutate balances, update orders,
or handle webhook notifications. It is not wired into the payment path. Its purpose is
to prove the pure accounting boundary before the provider amount source and staging
schema are established.
