# T-Bank refund lifecycle — design review

Status: design-only review. No database changes, Supabase calls, provider calls, deployment, or Production changes are authorized by this document.

## Confirmed current implementation

- `nabex_tbank_orders` currently has only `pending`, `applied`, and `canceled` states.
- `nabex_apply_tbank_order` atomically credits tokens, optionally creates a subscription, and marks the order `applied`.
- The order stores the payment amount, token amount, plan code, duration, and T-Bank PaymentId.
- The current webhook handler verifies the notification signature and matches terminal, order, payment ID, amount and currency.
- The current reconciliation path treats terminal states on pending orders as cancellation, but has no durable refund record or compensation operation for already-applied orders.
- Partner attribution is delivered separately through `apply_topup_event`, keyed by `tb-<order UUID>`; the current code does not show a corresponding reversal operation.
- The repository contains a separate review-candidate SQL function for selected generator refunds. It is not a T-Bank refund implementation and its SQL header explicitly forbids execution outside disposable CI.

## Provider contract verified from T-Bank documentation

The acquiring status reference distinguishes:
- `REFUNDING` and `REVERSING`: non-final processing statuses.
- `PARTIAL_REFUNDED` and `PARTIAL_REVERSED`: final partial refund/reversal statuses.
- `REFUNDED` and `REVERSED`: final full refund/reversal statuses.

T-Bank requires an HTTP 200 response with body `OK` after successful notification processing. If it does not receive `OK`, it retries hourly for 24 hours, then daily for a month; notifications are archived for 90 days. Therefore a retryable failure is a deliberate temporary safety measure, not durable refund handling. It must not be left as the permanent operational design.

## Required target architecture

### 1. Durable notification inbox

Persist each verified notification before acknowledging it. Use a stable event identity derived from the bank payment ID, status, amount, and any bank-provided operation/transaction identifier when available. Do not rely on status alone if a payment can have multiple partial refunds.

- Verify signature and match terminal/order/payment identity first.
- Store a redacted payload or normalized fields only; never persist PAN, expiry, secrets, or full payment tokens.
- Enforce idempotency with a database uniqueness constraint.
- Return `200 OK` only after the event is durably accepted.
- Process the inbox asynchronously with bounded retries and a dead-letter/manual-review state.
- Unknown statuses should be recorded as unclassified and surfaced, not silently discarded.

### 2. Refund accounting ledger

A refund must be a new compensating transaction, never an edit or deletion of the original top-up ledger entry.

- Store original order ID, bank PaymentId, event identity, refund amount in kopecks, currency, final bank status, timestamps, and reconciliation outcome.
- Lock the order and refund aggregate while applying a refund.
- Validate cumulative successful refunds do not exceed the captured payment amount.
- Make duplicate notifications and concurrent retries idempotent.
- Distinguish partial refund, full refund, reversal before capture, chargeback, and failed/processing refund states.
- Do not infer the token amount to reverse from a ruble amount without a reviewed allocation rule.

### 3. Token compensation policy — unresolved business rule

For a token top-up, the original ledger entry and current balance are not sufficient to determine whether purchased tokens remain unused. The implementation must not blindly subtract the full token package or permit an untracked negative balance.

Before implementation, select and document one policy:
- reject/refuse cash refunds once any purchased tokens have been spent;
- proportionally claw back remaining tokens and create an explicit recoverable token debt for the spent portion, with spending blocked and future credits offset until settled; or
- route any refund with insufficient remaining tokens to manual review.

Whichever policy is selected must be enforced atomically with the balance and ledger update. No silent balance flooring, direct balance overwrite, or synthetic positive credit is acceptable.

### 4. Subscription compensation

- Link every purchased subscription period to its originating T-Bank order/payment ID.
- On refund, target only the subscription period created by that payment.
- Do not cancel a newer active subscription or erase paid time from a later purchase.
- Define whether full refunds revoke the exact period immediately and whether partial refunds are allowed for subscription purchases.
- Preserve replaced/cancelled rows and append a subscription event for audit.

### 5. Partner commission reversal

- Find the commission using the immutable source payment identity `tb-<order UUID>`.
- Reverse only the commission attributable to the refunded portion, using an idempotent compensating record.
- If the commission is still unpaid, reduce the payable balance atomically.
- If already paid, create an explicit partner recovery balance/manual-review item; never silently mutate historical payouts.
- A refund must not be acknowledged as fully reconciled while the partner compensation outcome is unknown.

### 6. Reconciliation and operations

- Reconcile bank status independently from the notification body before applying financial compensation.
- Preserve raw bank amount in kopecks and compare exact integer values.
- Track requested, processing, completed, failed, and manual-review states separately.
- Expose counts/age of pending refunds, failed inbox items, unmatched bank events, and partner recovery liabilities in read-only analytics.
- Alert on repeated retries, archived notifications, duplicate events, cumulative refund overrun, and mismatched order/payment data.

## Release gates

1. Confirm the exact acquiring API operation and response contract for `Cancel` / refund and the bank's notification fields for repeated partial refunds.
2. Agree token-spend and subscription refund policies.
3. Design the schema and RPCs; preserve existing table/function ACLs and idempotency boundaries.
4. Add disposable PostgreSQL concurrency, duplicate-event, over-refund, wrong-user, and compensation-failure tests.
5. Add application tests for inbox retries, webhook acknowledgements, subscription targeting, and partner commission reversal.
6. Run staging-only tests on synthetic fixtures after explicit approval for any staging database migration.
7. Do not merge or deploy until all financial side effects are covered and reviewed.

## Explicit non-actions

This document does not authorize or perform Supabase migrations, changes to `main`, Production deployment, live T-Bank API calls, real refunds, token adjustments, subscription changes, or partner balance changes.
