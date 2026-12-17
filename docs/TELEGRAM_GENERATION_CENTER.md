# Generation center: read-only first slice

This draft introduces a metadata adapter for existing Workspace image, video,
music and voice generation tables. It is not connected to a Telegram handler
or HTTP route. No production query, new database table, migration or write is
part of this change.

The existing history endpoints use user_id and exclude deleted records. Reuse
that ownership boundary, require a trusted Telegram actor from the bot, and
return minimal metadata. Never use a client-supplied user ID. Missing sources
are reported separately; do not describe an unavailable source as empty.

Coverage is incomplete: Telegram-specific queues, legacy generation workers
and Kling 4 combined history need separate mapping and ownership verification.
Do not infer generation status from payment transactions or enqueue success.
A later integration must add bounded timeouts, Telegram-safe rendering and
navigation tests; it must not expose prompts, file URLs or raw provider errors.
The UI must label this initial view as Workspace history, not all generations.
No extra infrastructure or paid generation tests are required for this slice.
