# SEO financial report release policy (pre-production)

Status: DESIGN ONLY. This policy is not wired to an application route and does not authorize live financial reporting.

## Current guarantees
- The Redis fixture guard atomically rejects overlapping contributor sets while active claims or deletion tombstones exist.
- Claims and tombstones have a hard maximum TTL of 60 days.
- AOF recovery and fail-closed behavior are covered by disposable Redis CI tests.
- Expiry intentionally removes the technical replay barrier. It is not evidence that a later release is safe.

## Required policy for any future live release
1. No live report until a privacy owner approves the data inventory, lawful purpose, retention schedule, access roles, and deletion procedure.
2. Publish only fixed, predeclared reporting periods and a fixed source taxonomy. Do not expose arbitrary date ranges, filters, drill-downs, or cross-source totals.
3. Enforce k >= 5 independently verified contributors for every released cell and complementary suppression so hidden cells cannot be reconstructed by subtraction.
4. Add a dominance rule: suppress a cell if one contributor or a small number of contributors can determine or materially dominate its value. The exact threshold must be approved and tested against the real distribution before release.
5. Apply a release budget to each overlapping cohort and reporting period. A repeated or overlapping query must not become eligible merely because a Redis key expired.
6. Treat 60-day Redis TTL markers as a short-lived operational replay guard only. A separate pseudonymous release-history ledger must outlive the operational marker. The synthetic fixture currently models a 365-day review horizon; this is a test constant, not an approved live retention period. After the operational marker expires, the release coordinator must deny by default while history exists, and must never silently auto-authorize. Any live retention horizon requires privacy-owner approval and a documented deletion/legal basis.
7. Keep an auditable, access-controlled release decision record containing only the minimum pseudonymous metadata needed for governance. Define its retention and deletion separately; do not retain raw customer identifiers or event-level financial records for this purpose.
8. Any Redis, ledger, or authorization failure must fail closed. No report is served on timeout, partial deletion, missing history, or uncertain state.
9. Revalidate suppression, dominance, differencing, repeated-release, authorization, and deletion behavior before every production enablement.

## Current release decision
DENY. Synthetic fixtures only. No live customer or financial data, no production route, no production Redis, and no Supabase changes.
