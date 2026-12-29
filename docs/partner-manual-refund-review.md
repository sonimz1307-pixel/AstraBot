# Manual partner refund review

The candidate records review decisions after a reward receipt and refund
observation exist. It never changes token balances, creates debt, clears
refund evidence or authorizes another credit.

## API

`POST /api/partner/admin/refund-reviews/{event_id}` accepts a JSON body with
`request_id` (UUID), `decision` (`reviewed_no_adjustment` or `escalate`) and
`evidence_reference` (1–500 characters). Use an internal reference without
personal or payment details.

The `X-TG-INITDATA` header must contain signed Telegram data for an
administrator in `ADMIN_IDS`, at most five minutes old. The reviewer ID is
derived from the signature. Shared admin tokens and unsigned user IDs are
not accepted by this endpoint.

Reuse the same request ID and payload after an uncertain response. A different
payload with the same ID is rejected by the candidate RPC. The API reports
success only after receiving the matching receipt.

## Release boundary

The endpoint returns 404 unless `PARTNER_MANUAL_REVIEW_ENABLED=1`. The
candidate SQL requires the partner purchase, evidence and receipt schema.
Review the SQL ownership and grants in an isolated environment before any
deployment. The RPC is restricted to the service role. No reviewer UI or
automatic correction process is included.

The review decision is an audit record. Escalations and any subsequent
financial decisions require a separate approved process.
