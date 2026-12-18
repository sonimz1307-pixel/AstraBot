# SEO attribution: live preflight checklist (not authorization)

Scope: draft PR #48 and issue #47. All current implementations and tests are
synthetic only. No live capture, data export, new Redis configuration, or
database changes are authorized by this document.

## Decision gates before a real-data pilot

1. Obtain explicit approval of the proposed read-only operational preflight.
   From the existing authorized infrastructure, collect aggregate Redis
   INFO memory/stats/persistence and configured maxmemory/eviction policy
   only (no keys, values, secrets, customer records, or configuration changes).
   Check workload baseline and spare capacity, persistence/backup retention,
   restore semantics and whether queues share the same Redis. Do not use
   KEYS, MONITOR, FLUSH*, CONFIG SET, or load-test the shared live Redis.
   The 16 MiB disposable test is not a measurement of production capacity.
2. Confirm privacy purpose/basis and notice, consent or applicable opt-out,
   subject access/deletion process, keyed digest secret custody and
   rotation, and backups/restore. The synthetic erasure cutoff prevents
   accepted stale events from recreating a touch; it is not permanent opt-out.
   Proposed live touch retention remains at most 60 days; replay cutoff
   retains only pseudonym and deletion time for at most 7 days + 1 second.
   Explicitly approve any real-person storage and deletion policy before use.
3. Establish an authoritative, least-privilege financial/identity data path
   inside the existing protected service. No Supabase migration, new grants,
   personal data export, or payment calls during preflight. Existing aggregate
   MCP views cannot be joined to identify individual customers. Verify
   registration history, identity validity, T-Bank orders and refund/fee
   evidence, generation costs and partner reversals independently.
4. Production implementation requires a hard cardinality/resource cap and
   safe fail-open behavior for the normal bot, with explicit analytics
   coverage gaps. Test saturation and eviction/restore behavior in isolated
   environment before any live capture. Use only a verified Telegram event
   path. Default OFF; no historical backfill and no raw identifiers in logs.
5. The current privacy projection is synthetic and separate from the fixture
   API/dashboard. Live report must apply one common protected projection
   before either representation, with independently supported contributor
   counts, complementary suppression, dominance and repeated-release review.
   Unmatched and missing financial evidence must remain explicit; do not
   publish a profit number from incomplete cash contributions.
6. Only after these gates, propose a bounded prospective pilot and separately
   request approval for code merge/deployment and real-data collection.
   Document rollback: disable capture, stop exposure, honor approved
   retention/deletion policy. Do not change payment or generation behavior.

## Preflight scope proposed for approval

Read-only aggregate infrastructure diagnostics and inspection of existing
financial source schemas/contracts (not rows identifying real customers).
No writes, migrations, new paid services, paid generations, changes to main
or production configuration. If access is unavailable, report the blocker;
do not infer production resources from CI measurements.
