"""Pure routing policy; not yet connected to production payment handlers."""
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
