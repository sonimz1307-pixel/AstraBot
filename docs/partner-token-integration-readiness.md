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

## Release boundary

Only after a separate token purchase/event table and preparation/credit RPC are validated against the actual Timeweb staging schema, and all provider + site + Telegram tests pass, can the two payment adapters be integrated. Production, historical cash liabilities and real payouts remain untouched until separately approved.
