# Generation center: read-only first slice

This draft introduces a metadata adapter for existing Workspace image, video,
music and voice generation tables. It is connected to an opt-in Telegram preview handler, with no HTTP route. No production query, new database table, migration or write is
part of this change.

The existing history endpoints use user_id and exclude deleted records. Reuse
that ownership boundary, require a trusted Telegram actor from the bot, and
return minimal metadata. Never use a client-supplied user ID. Missing sources
are reported separately; do not describe an unavailable source as empty.

Coverage is incomplete: Telegram-specific queues, legacy generation workers
and Kling 4 combined history need separate mapping and ownership verification.
Do not infer generation status from payment transactions or enqueue success.
The opt-in preview uses a three-second response deadline and at most two in-flight reads per process. Timed-out synchronous queries retain their slots until finished. It renders metadata only. Real schema and latency verification are required before enabling the flag.
The UI must label this initial view as Workspace history, not all generations.
No extra infrastructure or paid generation tests are required for this slice.

Feature flag: NABEX_TG_GENERATION_CENTER=1 (default off). The private-chat command /generations and exact menu label are read-only and preserve the current mode. No live database query was executed during development.

## Optional Telegram image queue index

A second flag NABEX_TG_GENERATION_CENTER_INDEX=1 (both flags must be on) adds a bounded 30-entry, seven-day per-private-user sorted set on existing Redis. Writes are best-effort only after confirmed enqueue for NB3 and GPT Image 2.6; failures never reach refund or submission logic. Reads use known existing submission keys. Terminal is not proof of success, failure is not proof of refund. No provider task IDs, prompts, URLs or financial data are rendered. No backfill or scan of global queues; older jobs and other models remain outside this index. Workspace and Telegram sections can overlap. No production flags or services changed.

Video extension: HappyWan, Wan 3.0 and Seedance 2.5 share the bounded owner index. Index writes follow confirmed enqueue only, not billing. HappyWan/Wan use the existing queue-aware state reader (including isolated HappyWan Redis); Seedance records only confirmed queue acceptance, not provider completion. Wan deletes state after ACK, so missing state must remain unknown. No delivery or refund success is inferred. No backfill or recovery-path coverage. No queue or worker changes.
