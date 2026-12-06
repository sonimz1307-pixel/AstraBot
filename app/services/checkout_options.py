"""Nabex checkout providers offered to the authenticated buyer."""
import os

from app.services import tbank_payments
from yookassa_accounts import checkout_shop, get_shop, payment_methods


def checkout_options(user_id, *, authenticated):
    options = payment_methods(user_id, authenticated=authenticated)
    if authenticated and user_id > 0 and tbank_payments.checkout_available():
        for method in options["methods"]:
            method["label"] = "ЮKassa — " + method["label"]
        options["methods"].append({"id": "tbank", "label": "Т-Банк — карта / СБП"})
        if not options["default"]:
            options["default"] = "tbank"
    return options


def select_checkout_account(requested, user_id, *, authenticated):
    selected = requested or checkout_options(user_id, authenticated=authenticated)["default"]
    if selected == "tbank":
        if not authenticated or user_id <= 0 or not tbank_payments.checkout_available():
            raise ValueError("Оплата через Т-Банк сейчас недоступна.")
        return selected
    return checkout_shop(selected, user_id, authenticated=authenticated).account


def log_checkout_configuration():
    try:
        legacy = any(method["id"] == "legacy" for method in payment_methods(0)["methods"])
    except (ValueError, RuntimeError):
        legacy = "invalid_config"
    new_mode = os.getenv("YOOKASSA_NEW_MODE", "off").strip().lower()
    if not get_shop("new").configured or new_mode not in {"all", "testers"}:
        new_mode = "off"
    print(f"[checkout] yookassa_legacy={legacy} yookassa_new={new_mode} tbank={tbank_payments.checkout_available()}", flush=True)
