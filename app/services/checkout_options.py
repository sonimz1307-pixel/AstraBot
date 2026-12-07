"""Availability of T-Bank for new customer checkouts."""
from app.services import tbank_payments


def checkout_options(user_id, *, authenticated):
    available = authenticated and user_id > 0 and tbank_payments.checkout_available()
    return {
        "ok": True,
        "methods": [{"id": "tbank", "label": "Т-Банк — карта / СБП"}] if available else [],
        "default": "tbank" if available else "",
        "user_id": int(user_id) if authenticated else None,
    }


def select_checkout_account(requested, user_id, *, authenticated):
    if requested not in (None, "", "tbank"):
        raise ValueError("Этот способ оплаты больше недоступен. Выберите пакет или тариф заново.")
    if not authenticated or user_id <= 0 or not tbank_payments.checkout_available():
        raise ValueError("Оплата через Т-Банк сейчас недоступна.")
    return "tbank"


def log_checkout_configuration():
    print(f"[checkout] tbank={tbank_payments.checkout_available()}", flush=True)
