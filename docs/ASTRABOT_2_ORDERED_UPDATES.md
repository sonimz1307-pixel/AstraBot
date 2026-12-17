# AstraBot 2.0 — ordered updates: staging-only prototype

## Starting point

- Base: main at 2d2cb1c2b35eb4a451e10de564a630cd39d09b41.
- PR #40 is separate: update deduplication, atomic stale recovery, queue lease fencing and HTTP pooling. Its four CI workflows passed on 36932d39a2cc49aadd7e42256c7588852f551cb5.
- No live consumer, webhook, Redis namespace, database, billing, provider, or deployment is changed by this prototype.

## Why production concurrency is not enabled

The existing worker processes one update at a time. main.py still has process-local STATE keyed by (chat_id, user_id), _USER_BUSY keyed by user, and in-memory processed markers. app/services/tg_state.py has a Supabase-backed state accessor that catches errors and falls back to idle; this is not a sufficient generic fail-closed persistence mechanism. Seedance 2.5 already has specific shared Redis draft recovery and locking; preserve it rather than replace it. The reliable AI chat and partner queues are separate concerns and should not be rewritten.

## Prototype contract

telegram_update_ordering.py executes only a finite batch of explicitly classified independent actors. It preserves ingress order within an actor, bounds concurrent operations to 1–4 (default 2), and never starts a later item in a failed actor lane. Unknown or cross-actor operations use a global barrier. Results are aligned with original inputs; failed and blocked are not successful acknowledgements. Tests use synthetic handlers only.

This is not a durable queue consumer. It must not be used to drain a live queue or classify real payments. In-process ordering does not establish exactly-once Telegram messages, provider submissions, or accounting effects. Do not start a second worker or change service concurrency.

## Release prerequisites (separate reviewed changes)

1. Inventory draft state for all models, and distinguish small serializable settings from files, credentials, temporary URLs, or provider-specific state. Reuse existing shared draft mechanisms where possible.
2. Persist only bounded, versioned draft metadata with TTL, ownership checks and fail-closed restoration. No raw media bytes or sensitive payment data in generic draft state. Preserve explicit reset/cancel semantics.
3. Establish stable actor identity, ordering through retries and recovery across batches/process restarts, bounded admission, and ownership-aware finalization. A later update for a failed actor must not overtake its recovered predecessor. Payment, admin and unknown handlers remain serial until explicitly proven safe.
4. Verify all participating handler paths, including payment, refund and generation idempotency independently. A lost Redis lease cannot undo an already accepted external request.
5. Exercise isolated Redis and fake Telegram/provider adapters; compare p50/p95, event outcomes and per-actor ordering against baseline. Verify cancellation, restart, duplicate delivery, rate limits and overload.
6. Obtain explicit production authorization; deploy with a compatible worker handover and a rollback plan. Keep concurrency at one until acceptance checks pass. No database changes without separate approval.

## Current acceptance

Only the synthetic scheduler contract is under test. No production speed improvement is claimed, and no production configuration is changed.
