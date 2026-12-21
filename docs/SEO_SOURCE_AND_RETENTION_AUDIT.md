# SEO financial source and retention audit

Status: read-only design review. No live data was read and no production behavior is authorized.

## Current synthetic source bridge
- T-Bank applied receipts call the existing `analytics.tbank_receipts` verifier and use exact integer kopecks.
- T-Bank cash refunds call the existing cash-outflow reconciler and require confirmed refund evidence, original order, bank payment reference, and effective timestamp.
- Payment fees reuse the existing fee reconciliation and require account-scoped payment references and explicit fee evidence.
- Provider generation costs reuse the existing provider-cost reconciler and FX conversion, then verify exact RUB amounts and generation references.
- Owner mappings are supplied as explicit synthetic evidence; unknown owners remain unattributed.
- Missing input is represented as unavailable (`None`), not a verified zero-row result.
- The adapter does not prove complete coverage of live bank statements, provider invoices, refunds, partner reversals, or operating expenses.

## Existing Telegram tagged-start counters (main branch source review)

The existing `main` branch already contains a separate, non-financial Telegram
start counter. Source review of `main.py`, `telegram_seo_attribution.py`,
`telegram_seo_counters.py`, `app/routers/admin_top.py`, and the related
unit tests found:

- The bot calls the aggregate counter only after `record_seo_start` accepts
  the event. Therefore both `NABEX_SEO_START_LOGGING=1` and
  `NABEX_SEO_COUNTERS_ENABLED=1` are required for Redis counter writes.
- The accepted event is a private-chat `/start seo_<allowlisted-source>`
  message; edited messages and ordinary referral payloads are excluded.
- The Redis deduplication key stores SHA-256 of Telegram `update_id`, not a
  customer/chat identifier. This digest is still deterministic pseudonymous
  event metadata and must be included in privacy/retention review.
- Deduplication keys expire 9 days after the event's UTC day; daily aggregate
  hashes expire 91 days after that day. The admin endpoint reads a rolling
  30-day window and calls the existing admin authorization guard.
- These are source-code facts. Runtime environment values, actual Redis
  activation, live counts, and Production behavior were not inspected.

The existing `nabex_seo_links.py` is a dry-run preview utility, not a publisher.
Its current allowlist maps ten non-blog entry pages and one blog article
(`video_calc`). It rewrites only existing plain bot links; it does not add
missing article CTAs or write files. The current connected GitHub repositories
do not contain the NABEX public blog source tree, so complete article-by-article
CTA coverage cannot be verified or changed from this repository review.

Integration rule: do not create a second counter or duplicate Redis namespace.
Any future blog attribution should extend the existing allowlisted source
contract and retain the current separation between non-financial start counts
and the synthetic financial conversion prototype. Do not enable either
feature flag or alter live settings as part of this offline work.

## Retention policy discrepancy — release blocker
The repository currently contains multiple different retention concepts:
- Source contract proposes up to 60 days for prospective touch records.
- Live preflight describes a 7-day + 1-second replay cutoff for pseudonym/deletion-time metadata.
- Synthetic Redis release fixture uses a 365-day review-history constant.
- Release policy says 365 days is fixture-only and not an approved live retention period.

These periods apply to different data classes and must not be conflated. There is no approved unified live retention schedule. No live capture, storage, release-history ledger, or production reporting may be enabled until the privacy owner approves a data-class-specific schedule, purpose, legal basis, deletion process, and backup handling. The 365-day value must remain fixture-only.

## Infrastructure read-only observations (2026-12-18)
- Existing Render Key Value `astrabot-queue` is available on Starter, Frankfurt, with journal-snapshot persistence and `volatile_ttl` eviction policy. It is shared infrastructure; no keyspace or values were inspected.
- Render staging PostgreSQL `nabex-analytics-mcp-staging-db` is available on the Free plan and reports expiry 2027-01-07. Capacity, backup retention, and restore guarantees were not established by this metadata.
- `nabex-backend-stage` is suspended. It was not resumed.
- `nabex-analytics-mcp-staging-niin` is configured on the Free plan, branch `feature/nabex-analytics`, auto-deploy disabled, and publicly reachable at the service layer. Its effective OAuth enforcement and route authorization were not verified in this review; treat this as a security verification gate, not evidence of exposure or vulnerability.
- No production database, Supabase rows, payment rows, Redis keys, values, secrets, or personal records were read.

## Required next checks
1. Confirm actual MCP OAuth enforcement and endpoint authorization using non-sensitive unauthenticated/authorized metadata probes only.
2. Confirm staging PostgreSQL backup/restore and expiry implications without changing service state.
3. Reconcile retention by data class with the privacy owner; do not choose a period in code.
4. Obtain authoritative coverage manifests for T-Bank receipts/refunds/fees, provider costs, partner reversals, and operating expenses before any live profitability statement.
5. Keep missing/unmatched amounts explicit and keep `profit_available=false` until completeness is proven.

## Decision
Synthetic prototype only. No real-person collection, financial-row access, live report, merge, or production deployment is authorized by this audit.


## Public NABEX blog review — 2026-12-19

A public search-index review found several content and conversion patterns worth
addressing before publishing more articles:

- The indexed video how-to pages (prompt writing, image-to-video, video model
  selection, product video) all show a three-minute reading estimate and the
  same "Кратко" summary pattern. This is not proof of duplicate content by
  itself, but it is a strong editorial signal to add distinct original examples,
  screenshots, model-specific settings, limitations, and result comparisons.
- Multiple articles repeat a near-identical generic NABEX/Workspace/Telegram
  explanation and conclude with a generic workspace action. Replace this with
  task-specific next steps: video articles should link to the video studio;
  image articles to the image studio; prompt articles to the prompt library or
  AI chat. Preserve a clear fallback to the main workspace.
- The indexed pages inspected show "Обновлено: 15 июня 2026". Refresh dates only
  after substantive factual edits; never change dates merely to look current.
- Build topic clusters around (1) video workflows, (2) marketplace/product
  creative, (3) image generation/editing, (4) prompt craft, and (5) access,
  pricing and payment. Each cluster should have one primary guide and supporting
  articles with non-competing search intent.
- The page "Где пользоваться нейросетями без VPN и зарубежной карты" is a broad
  category/solution page. Avoid publishing several near-synonyms targeting the
  same intent; strengthen one canonical guide and link supporting task-specific
  guides to it.
- Article-to-studio links and CTA clicks must be instrumented through the
  existing SEO attribution contract; do not introduce a parallel counter
  namespace. Separate article views, CTA clicks, Telegram starts, studio
  starts, and confirmed purchases as distinct events.

Limitations: this is a search-indexed public-content review, not a crawl of the
full origin HTML, analytics, Search Console, or deployed source. It cannot
confirm actual impressions, rankings, click-through rate, bounce/engagement,
indexability directives, canonical tags, sitemap coverage, or conversion rates.
The public blog source tree was not present in the connected GitHub repositories
reviewed, so no article HTML was changed or deployed.

Immediate editorial priority: upgrade the existing product-video and
image-to-video guides with original step-by-step examples, real NABEX UI
screenshots, accurate model selection notes, and a direct relevant studio CTA.
Then review prompt guides for intent overlap before creating new pages.
