"""Privacy-minimised, non-financial Telegram SEO start attribution."""
import os
import re

SEO_SOURCES = frozenset({
    "home", "models", "video", "animate", "marketplace",
    "product_photo", "ads", "music", "voice", "business", "video_calc",
})


def seo_start_source(text):
    """Return an allowlisted label only; never treat a referral as SEO."""
    if not isinstance(text, str) or len(text) > 80:
        return None
    match = re.fullmatch(r"/start[ \t]+seo_([a-z_]+)", text)
    if not match:
        return None
    source = match.group(1)
    return source if source in SEO_SOURCES else None


def record_seo_start(text, *, chat_type, is_edited, logger):
    """Opt-in aggregate start event; no user IDs, raw text or payments."""
    if os.getenv("NABEX_SEO_START_LOGGING", "").strip() != "1":
        return False
    if chat_type != "private" or is_edited:
        return False
    source = seo_start_source(text)
    if source is None:
        return False
    try:
        logger.info("nabex_seo_start source=%s", source)
    except Exception:
        return False
    return True
