"""Payment routing and reliable handoff for recovered purchases."""
from datetime import datetime


def reward_route(applied_at: str, cutover_at: str) -> str:
    """Use the persisted payment application time, never queue arrival time."""
    def parse(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Missing payment timestamp")
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.utcoffset() is None:
            raise ValueError("Payment timestamp must include timezone")
        return result

    try:
        applied = parse(applied_at)
        cutover = parse(cutover_at)
    except (ValueError, TypeError, OverflowError):
        return "review"
    return "rub" if applied < cutover else "tokens"



async def enqueue_recovered_purchase(payment_id: str) -> None:
    """Persist before marking applied. The consumer retries until applied_at exists."""
    import os
    from queue_redis import enqueue_reliable_job

    if not isinstance(payment_id, str) or not payment_id or payment_id.strip() != payment_id:
        raise ValueError("Invalid YooKassa payment ID")
    queue = os.getenv("PARTNER_EVENTS_QUEUE_NAME", "").strip() or "partner_events"
    job_id = "partner:recovery:yookassa:" + payment_id
    receipt = await enqueue_reliable_job({
        "kind": "partner_topup",
        "job_id": job_id,
        "payment_provider": "yookassa",
        "source_payment_id": payment_id,
        "requires_token_routing": True,
    }, queue_name=queue)
    if receipt != job_id:
        raise RuntimeError("Partner event enqueue not confirmed")
