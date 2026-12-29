# SEO attribution — production readiness audit

Reviewed feature head 854aa871a2473b6491aeb212f5f6bbe8d80579dd.
CI run 50188959664: 45 calculation + 16 HTTP/dashboard + 20 disposable
Redis tests passed. All five workflows successful; branch synchronized to
main 03d9286189c7e9bbb447ec6017ad943665062602 at review time.

Decision: synthetic prototype verified; live collection and financial
attribution NOT ready. Prior authorization covers synthetic development and
disposable staging tests only, not processing real personal data.

## Verified / not verified

| Gate | Review outcome |
|---|---|
| Isolation | Fixture modules not wired into runtime; synthetic subject syntax, injected test clients, disposable Redis; no live credentials needed. |
| Retention | Exact millisecond expiry and no extension on retries covered. Live backups/persistence, restore and erasure policy not verified. |
| Erasure | Fixture deletion tested. Delayed or replayed starts can recreate erased records; live deletion/replay suppression policy required. |
| Redis | Separate fixture namespace, atomic update and bounded operation timeout. Production memory headroom, eviction policy, durability, cardinality cap and queue isolation not verified. A timeout does not establish whether a write happened. |
| HMAC | Fixture uses keyed SHA-256. Production secret custody, scope, rotation and deletion across key versions not designed/tested. Pseudonyms remain personal data. |
| Telegram | Existing start hook in main is before welcome bonus and partner handling; private/un-edited tagged starts supported by existing aggregate logger. New capture must validate sender and event independently and fail open for normal bot operation; not yet wired or exercised. |
| Identity | Synthetic explicit time-valid proofs only. Current account mapping/fallback cannot prove historical ownership; authoritative registration and verified ownership source required. |
| Financial sources | Existing analytics branch reconciliation code identified. Live coverage, order/fee/refund/cost references, corrections and evidence completeness not verified. Do not mix token refunds with bank cash refunds. |
| Report | Fixture ASGI denies by default, allowlists aggregate schema and disables caching. Existing admin_auth.require_admin_request is the intended future auth boundary; no production route installed. |
| Privacy | Existing analytics policy k>=5 for each visible financial subgroup. Fixture deliberately does not implement live subgroup protection or complementary suppression. Small cohort totals and repeated reports may reveal individual amounts; release policy needs separate review. |
| Completeness | Current Redis bridge is bounded and labels snapshot coverage unverified. Missing/expired records and unmatched amounts cannot be treated as zero. API/dashboard currently exclude unmatched financial amounts from totals; live report requires explicit reconciliation and coverage status. |
| Accounting | Provisional cohort cash contribution only. No verified net profit, tax/overhead allocation, or complete expense reversal feed. |

## Next safe work

Before requesting live activation, implement and test in synthetic isolation:
- Fixed bounded reporting policy with fail-closed subgroup/total release;
  separate independently supported customer counts for each financial metric.
  Do not assume that five visits mean five purchasers or refund recipients.
  Avoid complementary disclosure and arbitrary overlapping period queries.
- Evidence availability/coverage indicators, including unmatched financial
  totals kept separate; no complete margin or profit claim.
- Explicit erasure/replay semantics and failure isolation tests. Do not add a
  longer-lived per-user tombstone without approval of its retention purpose.
- Review proposed live deployment plan including no new paid services,
  resource headroom, deletion/backup behavior, key custody, consent/legal
  basis, and authoritative read-only financial access.

No new storage or live data processing, main merge, database change or
Production deployment authorized by this audit.
