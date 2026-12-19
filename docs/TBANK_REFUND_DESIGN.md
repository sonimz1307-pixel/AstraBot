# T-Bank refund/reversal work — staging gate

## Current finding

The current T-Bank integration credits tokens and/or activates a subscription through
`nabex_apply_tbank_order` when the bank reports `CONFIRMED`. The order schema currently
allows only `pending`, `applied`, and `canceled`. The notification handler treats
`REVERSED` and `REFUNDED` as cancellation-like terminal statuses and does not create a
compensating ledger entry, reverse a subscription, or reconcile a partner commission.
It does not accept the partial states `PARTIAL_REVERSED` or `PARTIAL_REFUNDED`.

The official T-Bank EACQ documentation distinguishes:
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
