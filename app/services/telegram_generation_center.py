"""Read-only Workspace history preview for the future Telegram generation center.

Caller must supply a trusted, authenticated Telegram user ID, never a request
parameter. This is intentionally not a complete Telegram job inventory.
No media URLs, prompts, provider task IDs, or billing records are returned.
"""
from datetime import datetime, timezone
import logging
from time import monotonic
from httpx import ReadError

logger = logging.getLogger(__name__)

SOURCES = {
    "image": ("workspace_image_generations", "model"),
    "video": ("workspace_video_generations", "model"),
    "music": ("workspace_music_generations", "ai"),
    "voice": ("workspace_voice_generations", "model"),
}
MAX_ITEMS = 20
CATEGORY_TITLES = {"image": "Фото", "video": "Видео", "music": "Музыка", "voice": "Озвучка"}
STATUS_TITLES = {
    "queued": "В очереди", "pending": "Ожидает", "processing": "В обработке",
    "running": "В обработке", "completed": "Готово", "success": "Готово",
    "failed": "Ошибка", "cancelled": "Отменено", "canceled": "Отменено",
}
ENTRY_TEXTS = frozenset({"мои генерации", "📂 мои генерации", "/generations"})


def is_generation_center_entry(text):
    return isinstance(text, str) and text.strip().lower() in ENTRY_TEXTS


def format_workspace_generation_preview(result, category_filter="all"):
    category_title = CATEGORY_TITLES.get(category_filter)
    heading = f"📂 История {category_title.lower()} — Workspace" if category_title else "📂 Мои генерации — история Workspace"
    scope = (f"Показаны записи сайта в категории «{category_title}». История задач Telegram в этой категории пока неполная."
             if category_title else "Показаны записи сайта. История задач Telegram пока неполная.")
    lines = [heading, "", scope, ""]
    for item in result["items"][:MAX_ITEMS]:
        title = CATEGORY_TITLES.get(item["category"], "Генерация")
        model = _label(item.get("model"), 72) or "Модель не указана"
        # Do not render arbitrary raw statuses or origin labels.
        status = STATUS_TITLES.get(str(item.get("status", "")).lower(), "Статус не подтверждён")
        date = _time(item.get("created_at"))
        stamp = date.strftime("%d.%m %H:%M UTC") if date else "Дата неизвестна"
        lines.append(f"{title} · {model} — {status} · {stamp}")
    if not result["items"]:
        if result["partial"]:
            lines.append("Не удалось получить полную историю Workspace для выбранного раздела.")
        elif category_title:
            lines.append(f"В истории Workspace пока нет записей в категории «{category_title}».")
        else:
            lines.append("В истории Workspace пока нет записей.")
    if result["unavailable_categories"]:
        unavailable = ", ".join(CATEGORY_TITLES.get(key, "Раздел") for key in result["unavailable_categories"])
        lines.extend(["", f"Не удалось загрузить: {unavailable}."])
    lines.extend(["", "Текущий режим и черновики не сброшены."])
    return "\n".join(lines)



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


def read_workspace_generation_preview(client, user_id: int, limit: int = 10, *, category_filter: str = "all") -> dict:
    """Bounded SELECT-only adapter; missing sources never imply empty history."""
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("trusted positive user ID required")
    if type(limit) is not int or not 1 <= limit <= MAX_ITEMS:
        raise ValueError("limit out of range")
    if not isinstance(category_filter, str) or (category_filter != "all" and category_filter not in SOURCES):
        raise ValueError("invalid category filter")
    started = monotonic()
    retry_used = False
    items, unavailable = [], []
    owner = str(user_id)
    sources = SOURCES if category_filter == "all" else {category_filter: SOURCES[category_filter]}
    for category, (table, model_field) in sources.items():
        try:
            if client is None:
                raise RuntimeError("source unavailable")
            def select_rows():
                return (
                    client.table(table)
                    .select(f"id,user_id,{model_field},status,origin,created_at")
                    .eq("user_id", owner)
                    .is_("deleted_at", "null")
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )

            try:
                response = select_rows()
            except ReadError:
                # A single retry per preview, only early in the existing time budget.
                if retry_used or monotonic() - started >= 1.5:
                    raise
                retry_used = True
                response = select_rows()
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
        except Exception as exc:
            # Log only the category and exception class, never payloads or IDs.
            logger.warning("Generation center source unavailable: category=%s error_type=%s", category, type(exc).__name__)
            unavailable.append(category)
    items.sort(key=lambda item: (item["created_at"], item["category"], item["id"]), reverse=True)
    return {
        "scope": "workspace_records_only",
        "items": items[:limit],
        "unavailable_categories": unavailable,
        "partial": bool(unavailable),
        "telegram_coverage_complete": False,
    }
