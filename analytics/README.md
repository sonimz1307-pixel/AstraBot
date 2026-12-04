# NABEX analytics MVP

Isolated prototype, not connected to main.py or deployed. Requires Python 3.10+ and psycopg 3. No ADMIN_TOKEN or Supabase service key.

## Metrics
- Current unique client counts using Telegram linkage.
- Daily positive YooKassa ledger entries and credited tokens (not revenue or deduplicated payment count).
- Daily completed free usage events (not all AI launches).

Dates are Moscow calendar dates, with exclusive end. SQL assumes created_at is timestamptz; verify actual schema before applying.

## Staging checklist
1. Verify source columns/types and view owner privileges. Apply SQL only on staging first.
2. Provision dedicated NOINHERIT, non-superuser, NOBYPASSRLS login with a secret stored outside Git. Grant only schema usage and SELECT on the three views. Audit inherited/PUBLIC grants, base-table access, other schemas and executable functions; revoke unintended access before use.
3. Compare client totals and daily counts with existing admin statistics. Investigate discrepancies, duplicates and payment semantics.
4. Test that the reader role cannot read raw customer rows or perform writes. Test timeout, invalid dates and unknown metrics.
5. Add paid-generation classification, actual ruble revenue and provider balances after validating definitions and sources.
6. Add authenticated MCP transport separately; do not expose database credentials to clients.

No migration has been applied. No production deployment is authorized by this draft.
