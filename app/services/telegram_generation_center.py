"""Read-only Workspace history preview for the future Telegram generation center.

Caller must supply a trusted, authenticated Telegram user ID, never a request
parameter. This is intentionally not a complete Telegram job inventory.
No media URLs, prompts, provider task IDs, or billing records are returned.
"""
from datetime import datetime, timezone

SOURCES = {
    "image": ("workspace_image_generations", "model"),
    "video": ("workspace_video_generations", "model"),
    "music": ("workspace_music_generations", "ai"),
    "voice": ("workspace_voice_generations", "model"),
}
MAX_ITEMS = 20


def _time(value):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _label(value, limit=100):
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable())[:limit]


def read_workspace_generation_preview(client, user_id: int, limit: int = 10) -> dict:
    """Bounded SELECT-only adapter; missing sources never imply empty history."""
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("trusted positive user ID required")
    if type(limit) is not int or not 1 <= limit <= MAX_ITEMS:
        raise ValueError("limit out of range")
    items, unavailable = [], []
    owner = str(user_id)
    for category, (table, model_field) in SOURCES.items():
        try:
            if client is None:
                raise RuntimeError("source unavailable")
            response = (
                client.table(table)
                .select(f"id,user_id,{model_field},status,origin,created_at")
                .eq("user_id", owner)
                .is_("deleted_at", "null")
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            rows = response.data
            if not isinstance(rows, list) or len(rows) > limit:
                raise ValueError("unexpected source response")
            local_items = []
            seen = set()
            for row in rows:
                if not isinstance(row, dict) or str(row.get("user_id")) != owner:
                    raise ValueError("invalid row owner")
                item_id = _label(row.get("id"), 80)
                created = _time(row.get("created_at"))
                if not item_id or created is None or item_id in seen:
                    raise ValueError("invalid history row")
                seen.add(item_id)
                local_items.append({
                    "id": item_id,
                    "category": category,
                    "model": _label(row.get(model_field)),
                    "status": _label(row.get("status"), 32),
                    "origin": _label(row.get("origin"), 40),
                    "created_at": created.isoformat(),
                })
            items.extend(local_items)
        except Exception:
            # Do not leak database errors, query details, or partial foreign rows.
            unavailable.append(category)
    items.sort(key=lambda item: (item["created_at"], item["category"], item["id"]), reverse=True)
    return {
        "scope": "workspace_records_only",
        "items": items[:limit],
        "unavailable_categories": unavailable,
        "partial": bool(unavailable),
        "telegram_coverage_complete": False,
    }
