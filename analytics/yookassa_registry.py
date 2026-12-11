"""Read YooKassa operation registries and match independently evidenced settlements."""

import csv
import io
import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from analytics.calendar_cash_statement import _moscow_posted_day, _nonnegative_rub

_MOSCOW = ZoneInfo("Europe/Moscow")
_PAYMENT_ID = "Идентификатор платежа"
_NET = "Сумма за вычетом комиссии и НДС"
_NET_TOTAL = "Сумма принятых платежей за вычетом комиссии и НДС"
_FORMAT = {
    "payments": ("ПЛАТЕЖЕЙ", "Дата платежей", _PAYMENT_ID, "Сумма платежа", "Валюта платежа",
                 "Время платежа", "Сумма принятых платежей", "Число платежей"),
    "refunds": ("ВОЗВРАТОВ", "Дата возвратов", "Идентификатор возврата", "Сумма возврата",
                "Валюта возврата", "Время возврата", "Сумма возвратов", "Число возвратов"),
}


def parse_yookassa_registry(content, *, shop_id, kind):
    """Read the documented Russian CSV registry without inferring settlement dates."""
    if not isinstance(kind, str) or kind not in _FORMAT or not isinstance(shop_id, str) or not re.fullmatch(r"[0-9]+", shop_id):
        raise ValueError("A registry kind and numeric YooKassa shop ID are required")
    if not isinstance(content, str):
        raise ValueError("YooKassa registry must be text")
    title, date_label, id_col, amount_col, currency_col, time_col, sum_label, count_label = _FORMAT[kind]
    reader = csv.reader(io.StringIO(content.lstrip("\ufeff")), delimiter=";", strict=True)
    rows = (list(map(str.strip, row)) for row in reader if any(field.strip() for field in row))
    heading, period, headers = (next(rows, []) for _ in range(3))
    if len(heading) != 1 or not re.fullmatch(rf"РЕЕСТР {title} ПО ДОГОВОРУ .+ \({shop_id}\)", heading[0]):
        raise ValueError("Registry header does not match the requested kind and shop")
    if len(period) != 1 or not period[0].startswith(f"{date_label}:") or not period[0].split(":", 1)[1].strip():
        raise ValueError("Registry period is missing")
    required = {_PAYMENT_ID, id_col, amount_col, currency_col, time_col}
    if kind == "payments":
        required.add(_NET)
    if len(headers) != len(set(headers)) or not required.issubset(headers):
        raise ValueError("Registry header is missing required columns or contains duplicates")

    records, summary, seen = [], {}, set()
    in_footer = False
    for fields in rows:
        if len(fields) == 1 and fields[0].startswith(("Сумма ", "Число ", "По договору ")):
            in_footer = True
            key, _, value = fields[0].partition(":")
            if key in (sum_label, count_label) or (kind == "payments" and key == _NET_TOTAL):
                if key in summary:
                    raise ValueError("Registry contains a duplicate total")
                summary[key] = value.strip()
            continue
        if in_footer or len(fields) != len(headers):
            raise ValueError("Unexpected operation row in the YooKassa registry")
        raw = dict(zip(headers, fields))
        operation_id, payment_id = raw[id_col], raw[_PAYMENT_ID]
        if not operation_id or not payment_id or operation_id in seen:
            raise ValueError("Registry operation identifiers are missing or duplicated")
        if raw[currency_col] != "RUB":
            raise ValueError("YooKassa registry supports RUB operations only")
        seen.add(operation_id)
        try:
            operation_at = datetime.strptime(raw[time_col], "%d.%m.%Y %H:%M:%S").replace(tzinfo=_MOSCOW)
        except ValueError:
            raise ValueError("Invalid YooKassa operation timestamp") from None
        amount = _registry_money(raw[amount_col])
        if amount <= 0:
            raise ValueError("YooKassa operation amount must be positive")
        record = dict(operation_id=operation_id, payment_id=payment_id, amount_rub=amount,
                      operation_at=operation_at)
        if kind == "payments":
            net = _registry_money(raw[_NET])
            if net > amount:
                raise ValueError("Registry net amount exceeds the gross payment")
            record.update(net_rub=net, withheld_rub=amount - net)
        records.append(record)

    if not re.fullmatch(r"[0-9]+", summary.get(count_label, "")):
        raise ValueError("Registry requires the documented RUB total and operation count")
    if (_declared_rub(summary, sum_label) != sum(row["amount_rub"] for row in records)
            or int(summary[count_label]) != len(records)):
        raise ValueError("Registry totals disagree with the operation rows")
    if kind == "payments" and _declared_rub(summary, _NET_TOTAL) != sum(row["net_rub"] for row in records):
        raise ValueError("Registry net total disagrees with the payment rows")
    return dict(shop_id=shop_id, kind=kind, report_period=period[0].split(":", 1)[1].strip(), operations=records)


def build_yookassa_settlement_entries(registry, verified_postings):
    """Build calendar entries only when every amount and date is independently matched."""
    shop = registry["shop_id"]
    payments = registry["kind"] == "payments"
    expected = {}
    for row in registry["operations"]:
        for event_id, category, amount in _operation_events(shop, registry["kind"], row):
            expected[event_id] = (category, amount)

    grouped = {"receipts": [], "payment_fees": []} if payments else {"cash_refunds": []}
    if not isinstance(verified_postings, dict) or verified_postings.keys() != expected.keys():
        raise ValueError("Settlement evidence does not cover the registry operations")
    for event_id, (category, amount) in expected.items():
        posting = verified_postings[event_id]
        source = posting.get("source_ref") if isinstance(posting, dict) else None
        if not isinstance(source, str) or not source.strip() or _nonnegative_rub(posting.get("amount_rub")) != amount:
            raise ValueError("Verified settlement source or amount does not match the registry")
        posted_day = _moscow_posted_day(posting)
        grouped[category].append(dict(event_id=event_id, amount_rub=amount,
                                      posted_date_msk=posted_day.isoformat(), source_ref=source))
    return grouped


def _operation_events(shop, kind, row):
    operation_id = row["operation_id"]
    if kind == "payments":
        yield f"yookassa:{shop}:payment:{operation_id}", "receipts", row["amount_rub"]
        if row["withheld_rub"]:
            yield f"yookassa:{shop}:withheld:{operation_id}", "payment_fees", row["withheld_rub"]
    else:
        yield f"yookassa:{shop}:refund:{operation_id}", "cash_refunds", row["amount_rub"]


def _registry_money(value):
    if not re.fullmatch(r"[0-9]+(?:[.,][0-9]{2})?", value):
        raise ValueError("YooKassa registry requires a nonnegative RUB amount")
    return Decimal(value.replace(",", "."))


def _declared_rub(summary, label):
    amount = summary.get(label, "")
    if not amount.endswith(" RUB"):
        raise ValueError("Registry is missing a documented RUB total")
    return _registry_money(amount.removesuffix(" RUB"))
