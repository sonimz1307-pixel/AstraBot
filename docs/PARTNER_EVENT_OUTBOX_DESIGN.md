# Partner Event Outbox — design and release gates

## Scope

This is a design/contract exercise only. It does not add a production migration,
change payment handlers, touch Supabase, or deploy workers. The accompanying SQL
runs only in a disposable PostgreSQL schema created by CI.

## Verified current failure mode

The YooKassa payment flow commits token/subscription application and marks the
payment intent `applied` before the partner event is sent to Redis. The periodic
YooKassa recovery query selects only `pending` and `processing` intents.
Therefore an applied payment whose partner enqueue fails can fall outside that
recovery query. Webhook retry is a useful second chance, not a durable delivery
record.

## Additional verified queue acknowledgement gap

The Redis Streams partner worker already has lease heartbeats, retry handling,
terminal-state tracking and a dead-letter queue. However, the top-up dispatcher
previously treated every normal return from `apply_topup_event` as successful.
That service can return a structured `{ok: false, reason: ...}` response for
rejected/invalid commission requests without raising an exception. The worker
would then mark the event completed and ACK it.

The separate worker change in this PR now requires an explicit
`result.ok is True` for partner top-up events. A negative or malformed response
raises, so the existing reliable queue retry/dead-letter path can handle it.
Regression tests cover negative and malformed responses as well as RPC
exceptions. This closes a queue-consumer acknowledgement bug, but does not
replace a durable PostgreSQL outbox for the earlier payment-to-Redis gap.

## Referral eligibility remains a release gate

The payment dispatcher resolves a workspace account ID when a Telegram account
is linked, but otherwise falls back to the original positive Telegram user ID.
That resolver does **not** prove that the buyer has a partner referral.

The worker now requires an explicit `{ok: true}` response before ACK. Before
release, the actual `partner_apply_topup_commission_guarded` RPC contract must
be verified for a legitimate payment by a buyer with no partner referral:
- if the RPC returns an explicit successful no-op, the worker may ACK it;
- if it returns exactly `{"ok": false, "reason": "no_referral"}`, the worker
  treats that specific outcome as a successful no-op; no other negative result
  is accepted;
- transport errors, malformed responses and genuine commission failures must
  remain retryable and eventually visible in dead-letter.

Offline worker tests now cover successful commission application, the exact
no-referral no-op, other negative RPC responses, malformed responses and raised
RPC exceptions. They do not prove the live no-referral RPC response. Do not infer this behavior from the resolver
or from the disposable SQL contract lab. Confirm it only against an approved
staging billing schema/RPC, without querying or changing Production.

## Strict workspace-account identity resolution for YooKassa events

A further caller audit found that `_resolve_partner_referred_user_id()`
logged and suppressed workspace-account lookup failures, then fell back to the
raw Telegram user ID. That fallback is retained for legacy best-effort callers,
but is unsafe for a required paid-event enqueue: if the buyer's referral is
keyed by `workspace_accounts.id`, a transient lookup outage could enqueue the
wrong identity and later be misclassified as `no_referral`.

The resolver now accepts `raise_on_error`. Required YooKassa partner delivery
uses strict mode: a missing database client or lookup exception propagates and
the webhook can request provider retry. Non-required legacy callers retain
the prior fallback. Added offline tests for strict lookup failure, missing
client, and legacy fallback.

This does not prove that the live referral RPC emits `no_referral`; that
contract still requires approved staging verification. It also does not
replace a durable PostgreSQL outbox.

## T-Bank partner acknowledgement gap found during recovery audit

The T-Bank `deliver_partner()` caller previously ignored the return value from
`apply_topup_event()`. A transport exception already prevented the delivery
acknowledgement, but a structured negative or malformed RPC response could
return normally. The caller could then be treated as delivered and
`next_check_at` cleared, losing the retry signal.

The caller now accepts only:
- `{"ok": true, ...}` as confirmed commission handling; or
- the exact documented business no-op `{"ok": false, "reason": "no_referral"}`.

Any other negative/malformed result raises, so `reconcile()` leaves the order
eligible for its scheduled recovery. Added offline tests for accepted
no-referral, negative/malformed response, and transport exception.

The live partner RPC's no-referral response remains unverified because its
deployed definition is not present in this repository and no staging database
was queried. The worker and T-Bank caller support that exact result, but do not
assume the RPC emits it until checked against an approved staging schema.
No Supabase or Production changes were made.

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

## Provider-specific recovery coverage verified in code

The provider paths are not equivalent today and must not be described as one
shared durable outbox:

- **YooKassa:** the payment intent is marked `applied` after the token credit
  and subscription application. The partner event is enqueued afterward.
  A webhook retry can retry delivery, but the normal recovery scan for
  `pending/processing` intents does not by itself recover an already-applied
  intent whose Redis enqueue failed. The new durable outbox is not yet wired
  into the authoritative YooKassa credit/subscription RPC transaction.
- **T-Bank:** `nabex_apply_tbank_order` commits the payment application and
  leaves `next_check_at` due. The reconciliation path attempts partner
  delivery and clears that marker only after the partner and Telegram delivery
  calls complete. This is a useful durable retry marker, but it is not the
  same as an atomic provider-scoped outbox row; the commission RPC remains
  idempotent by the current global source-payment key.
- **Telegram Stars:** token credit is applied before the partner enqueue.
  The current caller does not require the enqueue to succeed and does not
  persist a separate durable partner-delivery marker. A Redis failure can
  therefore leave the Stars token credit complete while the partner event is
  absent. Recovery needs an authoritative ledger-to-partner reconciliation
  using the Stars charge identity and the original token-pack price mapping.

These are static code-path findings, not observations from live transactions.
No provider credentials, payment data, or billing database were accessed.

### Telegram Stars: duplicate-credit risk is separate from lost partner events

The current successful-payment handler calls `add_tokens(..., reason="stars_topup")`
without passing a stable `ref_id`. The balance RPC therefore receives a newly
generated ledger identity for each invocation. The in-memory message duplicate
cache is reached after the successful-payment branch, and the update-ID cache
is not used as a durable payment idempotency boundary. Consequently, a repeated
delivery or concurrent processing of the same Stars charge is not proven
idempotent and can potentially credit the same purchase more than once.

The handler then attempts the partner enqueue without `raise_on_error=True`,
so a Redis enqueue failure can also leave the token credit committed while the
partner event is absent. These are two distinct failure modes:
1. duplicate provider charge delivery can cause duplicate token credit;
2. a successful single credit can outlive a failed partner-event enqueue.

Do not fix this by merely returning a webhook error after credit: Telegram may
redeliver the update and the current credit path has no stable deduplication
key. The correct fix is to use the immutable
`telegram_payment_charge_id` as a provider-scoped payment identity and make
the balance/ledger effect plus the partner outbox row atomic and idempotent
inside one authoritative database transaction. A replay with the same charge
ID and identical amount/tokens must be a no-op; a changed payload under the
same charge ID must be a hard conflict. If the charge ID is missing, fail
closed for financial processing and raise an operator-visible reconciliation
case rather than falling back to a non-unique payload string.

The disposable SQL contract lab already models provider-scoped payment
identity and duplicate-application no-ops, but this is not yet integrated with
the live Stars handler or its Supabase RPC. No database changes have been made.

### Critical implementation gate: a stable ref_id alone is not idempotency

A static review of `billing_db.add_tokens()` shows that it generates a fresh
`ledger_id = uuid4()` for every call, then passes that new ID to
`nabex_balance_change`. A caller-supplied UUID `ref_id` is stored separately;
it is not used as the ledger primary identity by this Python function.
Therefore, merely adding a deterministic Stars `ref_id` or calling
`ledger_ref_exists()` before `add_tokens()` would not prove atomic
idempotency under concurrent webhook deliveries. The read-before-write check
can race, and the balance RPC implementation/unique constraints are not
present in this repository checkout for verification.

Required safe implementation:
1. Add a dedicated database RPC that accepts provider, immutable charge ID,
   user, token quantity, pack price snapshot and referral identity.
2. Enforce a unique key on (provider, charge_id) inside the same database
   transaction that changes the balance and writes the partner outbox event.
3. On an identical replay, return the original result without another balance
   mutation; on a payload mismatch, return a hard conflict.
4. Only acknowledge the Telegram update after the RPC confirms committed or
   previously committed state.
5. Keep missing charge IDs and unknown pack-price mappings in a review state;
   never synthesize identity from invoice payload alone.

This RPC and its constraints require a reviewed Supabase database change. Under
the current no-Supabase-change restriction, do not claim the Stars duplicate
credit risk is fixed and do not deploy a Python-only workaround. The disposable
PostgreSQL contract lab remains the place to validate the transaction contract
until explicit database-change approval is given.


The disposable contract lab also fences lease expiry itself: an owner/token pair
cannot ACK or schedule a retry after `lease_until`, even if no replacement
worker has claimed the row yet. Partner-eligible payment fixtures require a
non-NULL positive referred-user identity; SQL CHECK expressions that evaluate
to NULL are not sufficient to enforce this invariant in PostgreSQL.

## YooKassa webhook partner-enqueue acknowledgement

A cross-check of the open PR #93 and the PR #100 branch found that PR #93
contains the intended `raise_on_error` behavior, but it is still Draft and
has not been merged into `main`. The PR #100 branch was based on `main` and
did not contain that behavior: its queue helper suppressed Redis errors and
the post-apply side-effect wrapper suppressed them again. Thus a successful
financial application could still be followed by an HTTP success response
without a partner event being accepted by the queue.

PR #100 now carries the same fail-closed enqueue contract: invalid event
identity is rejected when delivery is required; enqueue success returns
explicit success; queue errors propagate through the YooKassa post-apply
handler so the webhook can return a retryable failure. Existing non-required
callers retain best-effort behavior. Added offline tests cover queue failure,
invalid identity, and the required propagation setting.

This improves retry signaling but is not a permanent event journal. It still
depends on YooKassa retry behavior and the partner worker's payment-ID
idempotency; a PostgreSQL outbox remains the stronger delivery guarantee and
is still a separate future database change.

## Refund reconciliation contract (disposable lab only)

The PostgreSQL contract lab now models provider-scoped refund identities and
partial refunds. Refund IDs are unique per provider; an identical replay is a
no-op, a changed payload under the same refund ID is a hard conflict, and
cumulative refunds cannot exceed the captured payment amount. The function
locks the source payment row while checking the cumulative total so concurrent
partial refunds for one payment are serialized.

This contract deliberately covers the monetary refund register only. It does
not infer token clawbacks, restore spent tokens, reverse subscription time, or
reverse partner commissions. Those effects have distinct business rules and
must be reconciled against the actual provider refund status and the original
payment before any separate reversal transaction is designed. No real refund
records or billing database were accessed.

The lab now exposes a read-only `refund_followup_reconciliation` view. It
classifies partial/full/over refunds and explicitly marks token and (when
applicable) partner-commission follow-up as requiring review. It does not
perform token clawbacks or commission reversals: the current payment lab does
not attribute later token consumption to an individual purchased pack, and
the authoritative partner commission calculation/reversal rules have not
been validated against live billing data. This prevents a cash refund from
being incorrectly translated into a blind balance debit or commission change.

## Subscription payment idempotency audit (static source review)

### Clarification after tracing actual payment handlers

The preceding generic `subscriptions_db.py` review was too broad to describe
the provider payment path. The paid YooKassa and T-Bank handlers do not call
those generic `set_user_subscription()` / `extend_user_subscription()`
helpers for payment application:

- YooKassa uses `apply_yookassa_subscription_once()`, a dedicated database
  RPC, plus a payment-level claim and a cross-provider per-user subscription
  lease. The source documents the subscription mutation and idempotency marker
  as one PostgreSQL transaction.
- T-Bank uses `nabex_apply_tbank_order`, whose checked-in SQL locks the order
  row, returns without applying again when the order is already applied, and
  commits token credit, subscription mutation, subscription event, and order
  marker in one transaction. The caller also shares the per-user subscription
  lease with YooKassa.
- The generic subscription helpers remain relevant to manual/admin flows and
  their audit-event helper suppresses logging errors. That is not evidence that
  paid webhook replays currently extend subscriptions twice.

Existing YooKassa tests include a partial-failure retry case asserting the
subscription mutation occurs once, and T-Bank tests cover stable payment
identity and retrying partner delivery without a second credit. These are
offline tests/mocks; the YooKassa RPC implementation and its deployed database
constraints were not independently inspected in this repository, and no live
subscription rows were read.

Therefore, do not report a confirmed duplicate-paid-subscription defect. The
remaining verification gap is database-level contract coverage for the
YooKassa subscription RPC and its uniqueness/payload-conflict semantics, plus
an end-to-end T-Bank SQL test. No Python-only subscription patch is justified
by the current evidence. The no-Supabase-change restriction remains in force.

## Required staging validation before any live reconciliation

The repository's application billing paths use Supabase tables and RPCs
including `yookassa_payment_intents`, `bot_balance_ledger`,
`nabex_tbank_orders`, `workspace_accounts`, and
`partner_apply_topup_commission_guarded`. The Analytics staging service is
not evidence of the application billing database. The correct application
staging project and its read-only credentials must be positively identified
before inspecting actual schema, RLS, RPC definitions, or financial rows.
Until then, work remains static/offline and no real payment rows are queried.

## Required production architecture

1. **Atomic source transaction.** The authoritative payment-application RPC must
   write its payment/ledger effect and an outbox row in the same PostgreSQL
   transaction. A later HTTP/Redis enqueue is not the durable source of truth.
2. **Stable identity.** Unique key is provider + immutable provider payment ID.
   Replays with identical immutable financial payload are no-ops; mismatched
   payload under the same identity is a hard reconciliation conflict.
3. **Immutable event payload.** Store provider, source payment ID, canonical
   referred-user ID, amount in integer kopecks, purchased token count, payload
   version and creation time. Do not recalculate commission from mutable tariff
   settings during retry.
4. **Leased delivery.** Workers claim due rows with row-level locking and
   `SKIP LOCKED`, a bounded lease and a fresh lease token. Expired leases are
   reclaimable after process death.
5. **Fenced acknowledgement.** Only the current worker and lease token may mark
   an event delivered or schedule its retry. A stale worker cannot acknowledge
   a later worker's claim.
6. **Idempotent commission RPC.** Commission creation must remain unique by
   source payment identity. The outbox gives at-least-once delivery; the
   commission ledger's unique key gives exactly-once financial effect.
7. **Retry and dead letter.** Bounded exponential backoff, capped attempts,
   sanitized error codes, operator-visible dead-letter state and a controlled
   replay operation that retains the original event identity.
8. **Reconciliation.** Periodically compare applied payments that qualify for
   referrals with outbox rows, and outbox rows with commission rows. Missing,
   rejected and conflicting events must be reported separately.

## Important integration boundary

The current YooKassa implementation uses `nabex_credit_tokens_once` for token
credit and separate subscription RPCs. The T-Bank implementation uses
`nabex_apply_tbank_order`. A production outbox must be written inside the
actual authoritative transaction(s), not by adding a best-effort insert after
the payment has already committed. This requires inspecting the exact installed
RPC definitions, grants, RLS, triggers and schema in a positively identified
staging application database.

The currently available NABEX Analytics staging database is a separate
read-only analytics service and is not evidence of the billing database.
No Supabase project has been identified as the application staging database.
Until that identity and schema are verified, do not write a migration or claim
that the contract lab is a production-ready migration.

## Legacy-payment reconciliation boundary

The atomic outbox transaction protects payments applied after the outbox is
wired into the authoritative payment RPC. It does not repair historical
payments already marked applied before rollout, including payments whose
Redis enqueue was lost. A separate read-only reconciliation must compare
eligible applied payments with ledger and outbox identities, classify missing
ledger rows, missing outbox rows and immutable-payload mismatches, and produce
a reviewable backfill candidate list. It must not create commissions or replay
historical events automatically until referral eligibility and source payloads
are verified. The disposable contract lab now includes a synthetic pre-outbox
payment and asserts that it is surfaced as missing_outbox.

The reconciliation view is bidirectional: it identifies eligible payments
missing an outbox event, outbox rows without a source payment, events attached
to payments explicitly marked ineligible, missing token-ledger rows and
immutable amount/token payload mismatches. These classifications are review
signals only; the lab does not automatically create or reverse commissions.

## Contract lab coverage

The disposable PostgreSQL lab is intended to verify:

- unique payment and outbox identity;
- immutable-payload conflict detection;
- atomic payment + ledger + outbox transaction;
- rollback of all effects on an injected transaction failure;
- worker leases, lease expiry and stale-token fencing;
- safe retry and bounded dead-letter transition;
- concurrent claims without two workers receiving the same active lease;
- idempotent downstream commission application.

## Release gates

- No production/Supabase migration from this PR.
- No payment handler wiring until staging schema and transaction boundaries are
  confirmed.
- No merge to `main` or deployment without explicit authorization.
- No new services, paid infrastructure or paid generation.

## Concurrent duplicate payload-conflict gate for the existing commission wrapper

A further static review of `sql/20261216_partner_topup_idempotency_guard.sql`
found an important limitation in its unique-violation recovery branch. After
catching a conflict on the global `source_payment_id` unique constraint, the
wrapper selects the existing commission's ID, partner ID and commission amount
and returns `ok: true, duplicate: true`. That branch does not itself compare
the existing row's referred-user identity, payment amount, provider, purchased
token count or immutable metadata with the retry payload.

The normal path may perform its own duplicate pre-check, but that is not enough
to prove safety under a concurrent race: two calls with the same source ID and
different immutable payloads can both pass a pre-check before one loses at the
unique constraint. The catch branch must therefore distinguish an identical
replay from a payload conflict using the persisted immutable source fields.
If the commission table does not retain enough source fields to make that
comparison, the wrapper must not silently return successful duplicate status;
the contract needs a durable payment-identity record or another verified
immutable payload fingerprint.

Required offline regression cases before this wrapper is considered release
ready:
- concurrent identical calls: one commission effect and one successful no-op;
- concurrent calls with the same source ID but different referred user;
- concurrent calls with the same source ID but different amount;
- concurrent calls with the same source ID but different provider;
- concurrent calls with the same source ID but different token quantity;
- every mismatched replay must return a conflict and leave balances unchanged.

This is a static finding from the checked-in wrapper and its disposable test
fixture, not evidence that any live commission row is affected. No database was
queried or changed. Keep this as a release blocker; do not merge or deploy the
wrapper on the strength of the current identical-retry test alone.

## Telegram Stars credit idempotency and charge identity release gate

A read-only review of the successful-payment handler in `main.py` found that
the customer `stars_topup` path calls `add_tokens(..., reason="stars_topup")`
without passing a stable `ref_id`. The Telegram charge ID is only included in
metadata and in the partner-event payment ID. The inspected `billing_db.add_tokens`
implementation generates a fresh UUID ledger ID for each invocation. Therefore,
the checked-in Python path does not demonstrate atomic duplicate-credit
protection for a replayed successful-payment update.

The handler also constructs the partner event identity as
`stars:{tg_charge_id or payload}`. If the charge ID is absent, invoice payload
is used as a fallback; invoice payloads can be reused across separate purchases
and are not a safe payment identity.

Release requirements:
- reject or quarantine a successful Stars payment with a missing
  `telegram_payment_charge_id`; never substitute invoice payload as a payment ID;
- bind the exact charge ID to a durable payment-intent record;
- make token credit idempotent atomically at the database boundary, using the
  charge ID as the unique provider payment identity;
- persist partner-event intent in the same transaction as the credit, then let
  the worker retry independently of Telegram webhook redelivery;
- test sequential and concurrent replay of one charge ID, plus two distinct
  charge IDs sharing the same invoice payload.

Do not implement this by adding a non-atomic `ledger_ref_exists` pre-check
around `add_tokens`: concurrent webhook deliveries can race between the check
and the credit. The required uniqueness/transaction contract must be verified
against the actual deployed billing RPC and database schema first. This review
did not query or change Supabase or any live database.

## Refined Stars audit: deterministic helper exists but customer top-up does not use it

A follow-up read-only inspection found `_payment_ledger_ref()` in `main.py`.
It creates a stable UUIDv5 from provider plus charge ID (or payload fallback)
because `bot_balance_ledger.ref_id` is UUID-typed. The admin-only Stars package
uses this helper and passes the result as `ref_id`.

The regular customer `stars_topup` path does not call the helper and does not
pass `ref_id` to `billing_db.add_tokens()`. It therefore receives a fresh
ledger UUID on each webhook invocation. The partner event also still falls
back to invoice payload when Telegram Charge ID is empty.

This narrows the finding: a deterministic identity helper is already present,
but its existence alone does not establish atomic idempotency. Before wiring it
into the customer path, verify the deployed `nabex_balance_change` function's
behavior for repeated `p_ref_id` values and whether the ledger has an enforced
unique constraint on the intended idempotency key. A Python-side existence
check is not sufficient for concurrent deliveries.

No live Supabase schema or function was queried or changed in this audit.

## Release gate — Stars atomic credit and refund candidate scope (2026-12-19)

Repository review confirms that `billing_db.add_tokens()` forwards `p_ref_id`
to `nabex_balance_change`, but the repository does not contain the deployed
function definition or a schema-level uniqueness contract for repeated
`(reason, ref_id)`. The ordinary customer Stars top-up still omits
`ref_id`; the admin-only Stars path uses a deterministic UUIDv5 helper but
also performs a Python-side `ledger_ref_exists` pre-check. Neither path is
sufficient evidence of atomic replay protection under concurrent webhook
delivery.

Release gate: do not wire deterministic Stars references into customer
payments until the exact deployed RPC definition and unique/idempotency
constraint are reviewed in the authorized staging environment. Require
concurrent duplicate-charge tests proving one balance credit and one durable
partner event. A missing Telegram charge ID must not be replaced with a
reusable invoice payload as the payment identity.

The repository also contains `docs/ATOMIC_REFUND_SOURCE_CANDIDATE.sql`
and a disposable PostgreSQL regression fixture. They are review candidates,
not approved migrations. They cover six refund reasons and reject mismatched
source user, amount, reason, metadata, ambiguous debit rows, and conflicting
historical credits. They must remain unapplied until their advisory-lock
namespace is verified against the exact existing charge RPCs and the tests
exercise concurrent charge/refund races. No Supabase or live database was
queried or changed during this review.

## New Stars failure-acknowledgement finding (read-only audit)

The regular customer Stars successful-payment handler wraps token credit and
partner enqueue in one broad exception handler. On any exception it notifies
the user/admin where possible, then returns `{"ok": true}` from the update
handler. Therefore an enqueue failure after a successful token credit is not
signalled as retryable to the Telegram update transport. A credit failure is
also converted to a handled response without a durable retry record.

This is separate from the missing atomic `ref_id` issue. It means the current
Stars path has no demonstrated durable recovery for either the token-credit
step or the subsequent partner-event delivery. Do not merely change the return
value to an error: that could cause Telegram to redeliver the update and
duplicate a non-idempotent credit. First implement a durable payment-intent /
settlement state machine keyed by Telegram's immutable charge ID, with atomic
credit plus partner outbox persistence, then acknowledge the update only
after the database confirms committed or safely replayed state. Missing charge
IDs must be quarantined for reconciliation, never replaced by invoice payload.

No Stars handler, live database, or Supabase object was changed in this audit.

## Implementation blueprint — payment settlement boundary (review-only)

The repository audit establishes three distinct boundaries; they must not be
collapsed into a Python pre-check:

1. **Buyer credit:** `billing_db.add_tokens()` forwards `p_ref_id` to
   `nabex_balance_change`, but assigns a fresh ledger UUID per call and does
   not itself enforce uniqueness. The deployed RPC and ledger constraints are
   not present in this repository.
2. **Partner commission:** YooKassa, T-Bank and Stars currently call the partner
   RPC/Redis path after the buyer credit. These are separate effects today.
3. **Transport acknowledgement:** webhook/update handlers can acknowledge
   after the buyer credit even if partner delivery did not become durable.

Required target contract for a future, explicitly approved database change:

- A payment-intent row is keyed by a provider-scoped immutable identity:
  `(provider, provider_charge_id)`. Keep provider namespaces distinct; do not
  silently assume charge IDs are globally unique across providers.
- Persist an immutable payload fingerprint over buyer identity, amount/currency,
  token quantity, product/pack identifier, and referral/workspace identity.
  A replay with a changed fingerprint is a hard conflict, not a duplicate.
- One database RPC performs, in a single transaction: insert-or-validate the
  payment intent; credit buyer balance once; append the ledger row; append the
  partner outbox event (including explicit no-referral outcome); and mark the
  intent settled. A transaction rollback must undo all these effects.
- The RPC returns a typed result: `applied`, `duplicate_same_payload`,
  `payload_conflict`, or `quarantined_missing_identity`. Only the first two
  are safely acknowledgeable. Do not convert an unknown/malformed response
  into success.
- Outbox delivery uses a stable event ID and independent lease/attempt state.
  Worker ACK occurs only after the commission RPC confirms either a committed
  commission or an explicit successful no-referral no-op. Transport errors and
  negative/malformed results remain retryable; terminal failures remain
  inspectable and must not be silently discarded.
- Refunds have their own provider-scoped immutable refund identity and source
  payment reference. Partial refunds accumulate against the original paid
  amount and token grant; cumulative refunds cannot exceed either. Replays
  with identical payloads are no-ops; changed payloads conflict.

Required disposable-PostgreSQL tests before requesting approval:
- concurrent same-charge replay: exactly one buyer credit, ledger row and outbox row;
- same charge ID with changed buyer, amount, currency, pack/tokens or referral: hard conflict and no balance mutation;
- same raw charge ID under two providers: distinct identities;
- missing Stars charge ID: quarantined, no credit, no invoice-payload fallback;
- worker crash after DB commit but before queue ACK: one eventual commission;
- no-referral explicit success versus unknown RPC response;
- two concurrent partial refunds plus replay: cumulative caps remain enforced;
- charge/refund race and refund of an already-refunded or ambiguous source.

Deployment order after separate permission:
1. inspect and snapshot exact staging RPC definitions, table constraints and
   current ledger/refund rows (read-only);
2. adapt migration to observed schema and prove rollback on disposable PostgreSQL;
3. apply only to authorized staging, verify balances and outbox rows;
4. run non-monetary contract tests and replay tests;
5. only then request separate approval for production rollout.

Until those prerequisites are met, keep the current payment handlers unchanged.
This blueprint is not a migration and does not authorize any database access or
deployment. No Production, `main`, Supabase, or paid generation changes were
made while preparing it.

## Provider-scoped identity consistency finding (2026-12-19)

A deeper review found an inconsistency in the disposable contract lab: payment
and outbox tables used `(provider, payment_id)`, but the commission table used
a globally unique `source_payment_id`. That would incorrectly reject two
different providers that happen to issue the same opaque charge string.

Corrected the lab to use `UNIQUE(provider, source_payment_id)`, with matching
conflict handling and a regression proving that the same raw ID under
YooKassa and T-Bank creates two independent commissions while replay within
one provider remains a no-op.

Important: the current guarded commission migration still targets the
existing global `partner_commissions_source_payment_id_key` constraint.
Do not apply it unchanged as the final multi-provider design. A production
migration must inspect historical rows, preserve current duplicate protection,
and deliberately migrate to provider-scoped identity (including collision
detection/backfill) before relying on the composite key. This lab correction
does not alter the real schema or current payment handlers.

## Refund concurrency boundary — verified in code, not yet concurrency-tested

The disposable lab's `apply_refund()` locks the source payment row with
`SELECT ... FOR UPDATE` before checking/inserting refund identity and
calculating the cumulative refunded amount. This serializes refund attempts
for one payment and prevents two different partial refunds from both observing
the same stale remaining balance, provided every refund writer uses this same
transactional boundary.

The current SQL regression covers sequential partial refunds, exact replay,
changed-payload replay, over-refund rejection, and missing source payment. It
does **not** yet prove concurrent behavior with separate database sessions.
Add a two-session race test where two distinct partial refunds individually
fit but together exceed the captured amount; exactly one must commit and the
other must fail, with no over-refund persisted. Also test concurrent identical
refund replay and provider-scoped reuse of a raw refund ID.

This is a contract-lab property only. Do not treat it as evidence that current
YooKassa/T-Bank production refund handlers use this locking/RPC boundary.

## Provider refund reconciliation audit — current handlers are not the lab contract

Read-only review of the payment handlers found a gap that must remain a release
blocker:

- YooKassa recovery maps provider status `canceled` to an order state and
  updates the provider status. The reviewed recovery path does not create a
  provider-scoped refund record or reconcile a confirmed cash refund against
  the original token grant and partner commission.
- T-Bank recognizes `REVERSED`, `REFUNDED`, and `PARTIAL_REFUNDED` as
  terminal/canceled provider states. The reviewed status path updates/cancels
  the pending order; it does not demonstrate a durable partial-refund ledger
  or a linked token/commission reconciliation.

A canceled payment is not necessarily a settled refund. A reversed payment,
full refund, partial refund and rejected/expired authorization are distinct
financial outcomes and must not be collapsed into one `canceled` status.

Before implementing any automatic token or commission reversal, build a
read-only provider status adapter that preserves the raw provider status,
provider refund ID, original payment ID, amount/currency, effective timestamp,
and confirmed/unknown state. Only a confirmed refund may enter the refund
ledger. Unknown, incomplete, or contradictory statuses must be quarantined
for reconciliation. Token clawback and commission reversal remain separate
decisions; never debit already-spent tokens or silently rewrite historical
commission records.

The new workflow concurrency test exercises only the disposable PostgreSQL
contract. It is not evidence that YooKassa/T-Bank handlers are connected to
that contract. No provider API, live payment, Supabase or Production state was
queried or changed in this audit.

## Balance-ledger idempotency clarification — critical integration blocker

A fresh source review of `billing_db.add_tokens()` confirms:

- Each invocation creates a new `ledger_id = uuid4()`.
- A caller-provided `ref_id` is passed separately as `p_ref_id` to
  `nabex_balance_change`.
- If a non-UUID reference is supplied, it is moved to metadata as `ref_tag`
  and a fresh UUID is generated.
- The Python helper `ledger_ref_exists(reason, ref_id)` is a read-before-write
  check, not a concurrency-safe idempotency boundary.

Therefore, the caller-provided `ref_id` must not be described as the ledger
primary identity, and a stable reference alone does not prove that repeated
credits are rejected. The deployed `nabex_balance_change` implementation and
the actual unique constraints/indexes on `bot_balance_ledger` are absent from
this repository snapshot and remain unverified.

Release gate for all top-ups (including YooKassa, T-Bank and Stars): inspect
the exact installed RPC definition and ledger constraints read-only in the
authorized staging environment. Then prove, with two independent concurrent
sessions, that the same provider-scoped payment identity creates exactly one
balance mutation and one ledger row. A Python-side existence check or a
disposable lab function is not sufficient evidence.

The new PostgreSQL CI proves only the lab contract. It does not prove live
Supabase RPC semantics or provider integration. Do not change payment handlers
to rely on `ref_id` until this gate is closed.

## Staging inspection checklist — prepared, not executed

Because the live Supabase project is explicitly out of scope, the following
queries are a review checklist only. Run them only after the owner separately
authorizes read-only staging inspection and supplies/identifies the intended
staging project. They are not migration statements.

```sql
-- 1) Locate the installed balance RPC and inspect its exact definition.
SELECT n.nspname AS schema_name, p.proname,
       pg_get_function_identity_arguments(p.oid) AS arguments,
       pg_get_functiondef(p.oid) AS definition
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.proname = 'nabex_balance_change';

-- 2) Inspect actual ledger columns and unique indexes/constraints.
SELECT table_schema, column_name, data_type, is_nullable
FROM information_schema.columns
WHERE table_name = 'bot_balance_ledger'
ORDER BY table_schema, ordinal_position;

SELECT schemaname, tablename, indexname, indexdef
FROM pg_indexes
WHERE tablename = 'bot_balance_ledger'
ORDER BY schemaname, indexname;

SELECT tc.table_schema, tc.constraint_name, tc.constraint_type,
       kcu.column_name, kcu.ordinal_position
FROM information_schema.table_constraints tc
LEFT JOIN information_schema.key_column_usage kcu
  ON kcu.constraint_schema=tc.constraint_schema
 AND kcu.constraint_name=tc.constraint_name
 AND kcu.table_name=tc.table_name
WHERE tc.table_name='bot_balance_ledger'
ORDER BY tc.table_schema, tc.constraint_name, kcu.ordinal_position;

-- 3) Inspect payment-intent and provider-specific settlement RPC contracts.
SELECT n.nspname AS schema_name, p.proname,
       pg_get_function_identity_arguments(p.oid) AS arguments,
       pg_get_functiondef(p.oid) AS definition
FROM pg_proc p
JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE p.proname ILIKE '%yookassa%'
   OR p.proname ILIKE '%tbank%'
   OR p.proname ILIKE '%payment%';
```

Before any test that mutates a balance, use a disposable database or an
explicitly approved staging fixture with a dedicated test user and rollback /
cleanup plan. Do not execute concurrency probes against production payment
records or real customer balances.

## Correct acceptance criterion for duplicate top-ups

A provider event is idempotent only if the database transaction itself
serializes and enforces the immutable identity, not merely because the Python
caller checked for a prior ledger row. For two concurrent requests carrying
the same `(provider, provider_payment_id)` and the same immutable payload:

- exactly one token balance delta is committed;
- exactly one authoritative ledger entry is committed;
- exactly one payment intent is settled;
- exactly one partner outbox event is committed when referral-eligible;
- the other request receives a typed duplicate result and cannot mutate
  balance, ledger or outbox.

If the same identity arrives with a different user, amount, currency, token
quantity, product, or referral identity, the transaction must return a
conflict/quarantine result without changing any financial state.

The disposable lab covers a synthetic transaction with these properties. It
does not establish that the deployed `nabex_balance_change` RPC has them.
No live database was inspected or modified for this checklist.

## Source-line revalidation — customer Stars settlement remains unsafe to retry

Re-read the current branch source rather than relying on earlier summaries.
The current customer Stars success path in `main.py`:

- Parses the product and buyer from `invoice_payload`.
- Returns `{"ok": true}` for unrecognized or malformed payloads and for
  buyer-ID mismatch, after notifying the user/admin.
- Calls `add_tokens(..., reason="stars_topup")` without a `ref_id`.
- Stores `telegram_payment_charge_id` only in metadata.
- Enqueues the partner event using `stars:{charge_id or payload}`, so a missing
  immutable charge ID falls back to the reusable invoice payload.
- Catches credit/enqueue exceptions and still returns `{"ok": true}`.

The current `billing_db.add_tokens()` creates a fresh `p_ledger_id=uuid4()`
for each invocation and passes caller `ref_id` separately as `p_ref_id`.
It only normalizes UUID-shaped references; non-UUID references are moved to
metadata and replaced with another fresh UUID. This confirms that Stars is not
currently passing a stable reference into the balance RPC at all.

Do not solve this by simply passing a deterministic `ref_id` and returning an
HTTP error on enqueue failure. That still leaves a non-atomic gap between
balance credit and partner-event persistence, and Telegram retries could
duplicate credit unless the database enforces the immutable payment identity.

Release blocker: Stars must first validate a non-empty
`telegram_payment_charge_id`, resolve and verify the invoice identity against
the paid product and buyer, then call a database settlement contract that
atomically records the payment, balance delta, ledger row and partner outbox.
Malformed payloads, buyer mismatch, missing charge ID and immutable-payload
conflicts must be quarantined for reconciliation rather than silently ACKed as
successful settlement. Only a committed or safely replayed settlement may be
acknowledged. No handler code was changed by this audit.

## Reconciliation coverage correction (2026-12-19)

The reconciliation view previously detected a missing balance-ledger row but did
not compare an existing ledger row's `user_id` and `token_delta` to the source
payment. A ledger row could therefore exist with the wrong beneficiary or token
quantity and be classified as `matched` (provided the partner outbox also
matched).

Corrected the disposable contract view to emit
`ledger_payload_mismatch` when either field differs, and added a regression
fixture with a wrong ledger beneficiary and token delta. This is a read-only
classification: it must never auto-adjust a balance or rewrite the ledger.

The reconciliation acceptance matrix now includes missing ledger, wrong
ledger beneficiary, wrong token delta, missing outbox, unexpected outbox,
orphan outbox, and immutable outbox payload mismatch. CI for the new commit
must pass before treating the lab correction as verified. This remains a
synthetic lab, not a check of live historical NABEX records.

## Signed token-ledger scope and reconciliation boundary

A further read of `billing_db.py` confirms that `add_tokens()` accepts both
positive and negative deltas and delegates the balance change plus ledger
insert to `nabex_balance_change`. It generates a fresh UUID ledger ID on each
function invocation. Therefore the UUID is not a stable payment or operation
identity across separately invoked webhook retries.

The helper `ledger_ref_exists(reason, ref_id)` is a read-before-write query.
Callers that use it as their only duplicate guard remain vulnerable to a race
unless the database RPC and a unique constraint independently enforce the
operation identity.

The current disposable payment reconciliation lab is intentionally scoped to
top-up credits. It now detects a missing ledger row and a mismatched beneficiary
or positive token quantity, but it does not yet model the complete signed
history of generation debits, generation refunds, welcome bonuses, balance
merges, manual adjustments, or current balance snapshots. It must not be
presented as a completed historical balance reconciliation.

Next lab scope: model signed non-zero ledger deltas and operation categories;
verify per-user opening balance + sum(signed deltas) = closing balance; detect
duplicate operation identities and orphan ledger rows; reconcile generation
debits/refunds and bonus/merge operations separately from payment top-ups.
Do not infer missing rows from balance snapshots alone, and do not auto-repair
any user's balance. All unmatched rows remain report-only exceptions pending
source evidence and owner-approved remediation.

The deployed RPC definition, actual indexes, and live historical records
remain uninspected because no Supabase access or production mutation is
authorized in this task.

## Signed balance reconciliation lab added

Added a disposable signed-ledger model with explicit operation categories:
top-up, generation debit, generation refund, welcome bonus, balance merge and
manual adjustment. The lab separates expected source operations from observed
ledger rows so it can classify missing, duplicate, mismatched and orphaned
entries without mutating any balance.

Added opening/closing balance snapshots and the invariant:

`opening_balance + SUM(signed ledger deltas) = closing_balance`.

Regression fixtures cover a valid mixed credit/debit/refund sequence, a
closing-balance mismatch, a duplicate operation identity, a mismatched
operation amount, and an orphan ledger row. This is synthetic disposable
PostgreSQL coverage only; it does not reconcile actual NABEX users or prove
the live Supabase RPC/index contract. CI must pass before this lab is treated
as verified.

## Signed-ledger fixture correction after first CI run

The first CI execution of the signed-ledger lab failed, correctly exposing a
fixture interaction: duplicate-operation test rows were assigned to the same
account used for the balanced opening/closing snapshot. Those intentionally
duplicated rows therefore changed that account's signed delta total and made
the balance assertion fail before the dedicated duplicate assertion ran.

Moved the duplicate-operation fixture to a separate synthetic account (704),
isolating the test dimensions. This is a test-fixture correction, not a change
to balance logic. The corrected lab must pass a fresh PostgreSQL CI before
being marked successful.

## Partner commission reconciliation lab added

Added a separate read-only reconciliation view comparing independently expected
partner commissions with the recorded commission ledger, keyed by
`(provider, payment_id)`. It classifies matched, missing, payload-mismatched
and orphan commissions. Synthetic fixtures cover all four outcomes.

This closes a gap in the disposable lab only. Expected commission facts must
come from verified payment/referral eligibility and the applicable commission
policy; an Outbox delivery or an existing commission row alone is not proof
that a commission was owed. The lab does not connect to live partner balances,
reverse commissions, or inspect actual historical NABEX records. CI is
required before considering this contract verified.

## Generation cost attribution lab added

Added synthetic generation-cost evidence tables separating:
- customer token debit/refund ledger;
- generation request and model identity;
- each individual provider attempt, including retries;
- provider cost amount, currency and evidence basis (actual, estimated,
  unknown).

The reconciliation classifies missing provider attempts, unknown provider
outcomes, unknown/estimated costs, missing customer token debits and missing
refund credits. Retries remain separate attempts so a failed provider call
that incurred cost is not silently discarded.

No conversion across currencies is performed. USD, RUB and other provider
costs must not be summed until a dated, sourced FX rate and conversion policy
are available. Customer token revenue is also not a proxy for provider cost.
The lab uses synthetic fixtures only and does not read actual provider invoices
or generation histories. CI must pass before treating this model as verified.

## Currency-safe model profitability lab added

Added synthetic revenue facts per generation request: gross customer revenue,
cash refunds, partner commission and currency. Added model-level aggregation
that groups provider attempts by the same currency and includes all attempts,
including failed retries with billable provider cost.

The view exposes actual and estimated provider cost separately, counts
unknown/estimated attempts, and reports a provisional contribution:
gross revenue - refunds - partner commission - actual provider cost.
It deliberately does not subtract estimated/unknown amounts as if they were
actual, and does not combine currencies or infer FX rates. The result is not
final net profit: payment processing fees, taxes, fixed operating costs and
unreconciled provider invoices are outside this lab.

Synthetic assertions cover retry cost aggregation, commission deduction,
and refund deduction. No real revenue, provider invoice, FX rate, or customer
record was accessed. The new CI run must pass before this model is considered
verified.
