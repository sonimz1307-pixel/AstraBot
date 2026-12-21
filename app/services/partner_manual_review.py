"""Trusted-backend adapter for the optional manual refund review RPC."""
from uuid import UUID


def reviewer_identity(verified: dict, allowed_ids: set, now: int) -> int:
    """Accept only a verified Telegram identity with recent signed auth data."""
    try:
        uid = int(verified["user"]["id"])
        auth_date = int(verified["data"]["auth_date"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("Verified reviewer identity required") from None
    if uid <= 0 or uid not in allowed_ids or not 0 <= now - auth_date <= 300:
        raise ValueError("Verified reviewer identity required")
    return uid


def record_review(client, *, request_id: UUID, event_id: UUID, reviewer_id: int,
                  decision: str, evidence_reference: str) -> str:
    """Call only after reviewer authentication. Never adjust balances."""
    reference = evidence_reference.strip()
    if (client is None or not isinstance(request_id, UUID) or not isinstance(event_id, UUID)
            or type(reviewer_id) is not int or reviewer_id <= 0
            or decision not in {"reviewed_no_adjustment", "escalate"}
            or not 1 <= len(reference) <= 500):
        raise ValueError("Invalid manual review")
    response = client.rpc("nabex_record_partner_refund_review", {
        "p_request_id": str(request_id), "p_event_id": str(event_id),
        "p_reviewer_id": reviewer_id, "p_decision": decision,
        "p_evidence_reference": reference,
    }).execute()
    if str(response.data) != str(request_id):
        raise RuntimeError("Review receipt not confirmed")
    return str(request_id)
