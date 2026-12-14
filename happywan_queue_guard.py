"""Isolation guard for the dedicated HappyWan reliable queue."""
from wan3_queue_guard import wan3_reserved_queues

def happywan_queue_conflicts(queue_name: str):
    target = str(queue_name or "").strip()
    if not target:
        return ["HAPPYWAN_QUEUE_NAME(empty)"]
    return [
        label for label, value in wan3_reserved_queues().items()
        if label != "HAPPYWAN_QUEUE_NAME" and target == value
    ]

def assert_happywan_queue_isolated(queue_name: str):
    conflicts = happywan_queue_conflicts(queue_name)
    if conflicts:
        raise RuntimeError(
            f"HAPPYWAN_QUEUE_NAME={str(queue_name)!r} overlaps reserved queue(s): "
            + ", ".join(conflicts)
            + ". HappyWan must use its dedicated reliable queue."
        )
