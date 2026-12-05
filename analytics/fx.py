"""Explicit, auditable currency conversion for financial analytics.

Rates are RUB per one unit of source currency and must come from a
caller-supplied authoritative source. This module never fetches or guesses FX.
"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def convert_to_rub(amount, currency, rate_to_rub, rate_date, rate_source):
    if isinstance(amount, bool) or isinstance(rate_to_rub, bool):
        raise ValueError("Invalid monetary amount or exchange rate")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Currency must be an uppercase ISO-style code")
    if type(rate_date) is not date:
        raise ValueError("An explicit exchange-rate date is required")
    if not isinstance(rate_source, str) or not rate_source.strip():
        raise ValueError("An exchange-rate source is required")

    try:
        original = Decimal(str(amount))
        rate = Decimal(str(rate_to_rub))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid monetary amount or exchange rate") from None

    if not original.is_finite() or original < 0:
        raise ValueError("Amount must be finite and nonnegative")
    if not rate.is_finite() or rate <= 0:
        raise ValueError("Exchange rate must be finite and positive")

    converted = (original * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "amount": original,
        "currency": currency,
        "rate_to_rub": rate,
        "rate_date": rate_date,
        "rate_source": rate_source.strip(),
        "amount_rub": converted,
    }
