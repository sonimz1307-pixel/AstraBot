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

The existing PR preflight queries the columns, constraints, indexes, RPC definitions/ACLs, RLS policies and triggers for:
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