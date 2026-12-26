"""Read-only Workshop entry points shared by the main and staging Telegram bots."""

from urllib.parse import urlsplit

MENU_LABEL = "🎨 Мастерская трендов"


def configured_url(value: str) -> str:
    value = value.strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except ValueError:
        pass
    return ""


def is_workshop_entry(text: str) -> bool:
    parts = text.strip().lower().split(maxsplit=1)
    return bool(parts) and (
        parts[0].split("@", 1)[0] == "/trends"
        or text.strip().casefold() in {MENU_LABEL.casefold(), "мастерская трендов"}
    )


def workshop_markup(url: str) -> dict:
    return {"inline_keyboard": [[{
        "text": "Открыть Мастерскую трендов",
        "web_app": {"url": url},
    }]]}
