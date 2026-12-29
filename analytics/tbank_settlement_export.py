"""Reconcile completed payments from the T-Bank settlement register."""

import csv
import io
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from analytics.authenticated_financial_source_coverage import verify_authenticated_financial_source_coverage
from analytics.financial_manifest_authenticity import load_trusted_financial_manifest_public_keys
from analytics.tbank_receipts import _canonical_order_id, _read_verified_tbank_orders

_TRANSFER_DATE = "Дата перечисления"
_MONEY_COLUMNS = {
    "gross_receipts_rub": "Сумма операции (руб.)",
    "bank_fees_rub": "Комиссия Банка (руб.)",
    "fiscalization_agent_fees_rub": "Комиссия за фискализацию/услуги Агента ТСП (руб.)",
    "listed_transfer_rub": "К перечислению (руб.)",
}
_REQUIRED_HEADERS = {"Номер заказа", "Payment ID", "Тип операции", _TRANSFER_DATE, *_MONEY_COLUMNS.values()}


_VAT_HEADER = "НДС (руб.)"
_TRANSACTION_HEADER = "Номер транзакции"
_DETAILED_MONEY_COLUMNS = {
    "gross_receipts_rub": "Сумма операции(руб.)",
    "bank_fees_rub": "Комиссия Банка(руб.)",
    "fiscalization_agent_fees_rub": "Комиссия за фискализацию (руб.)",
    "listed_transfer_rub": "К перечислению(руб.)",
}
_DETAILED_HEADERS = {
    "Номер заказа", _TRANSACTION_HEADER, "Тип операции", _TRANSFER_DATE,
    _VAT_HEADER, *_DETAILED_MONEY_COLUMNS.values(),
}


def parse_tbank_settlement_debits(content):
    """Read Debit rows from a semicolon-delimited UTF-8 or Windows-1251 register."""
    try:
        source = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        source = content.decode("cp1251")

    reader = csv.reader(io.StringIO(source, newline=""), delimiter=";", strict=True)
    headers = next(reader, [])
    if len(headers) == 5:
        # The register's preamble contains merchant details and report metadata.
        headers = next(reader, [])
    headers = [header.strip() for header in headers]
    header_set = set(headers)
    detailed = _DETAILED_HEADERS <= header_set
    required = _DETAILED_HEADERS if detailed else _REQUIRED_HEADERS
    if not required <= header_set or len(headers) != len(header_set):
        raise ValueError("Invalid T-Bank settlement register headers")
    positions = {header: index for index, header in enumerate(headers) if header in required}
    payment_id_header = _TRANSACTION_HEADER if detailed else "Payment ID"
    date_format = "%Y-%m-%d" if detailed else "%d.%m.%Y"
    money_columns = _DETAILED_MONEY_COLUMNS if detailed else _MONEY_COLUMNS

    payments = {}
    for row in reader:
        if not any(value.strip() for value in row):
            continue
        if len(row) != len(headers):
            raise ValueError(f"T-Bank register row {reader.line_num} has an unexpected number of columns")
        values = {header: row[index].strip() for header, index in positions.items()}
        if values["Тип операции"] != "Debit":
            raise ValueError(f"T-Bank register row {reader.line_num} uses an unsupported operation type")
        order_reference = values["Номер заказа"]
        bank_payment_id = values[payment_id_header]
        if not re.fullmatch(r"nbx-[0-9a-f]{32}", order_reference) or not re.fullmatch(r"[0-9]{1,20}", bank_payment_id):
            raise ValueError(f"T-Bank register row {reader.line_num} requires a NABEX order and Payment ID")
        order_id = _canonical_order_id(order_reference)
        if order_id in payments:
            raise ValueError("Duplicate NABEX order in T-Bank settlement register")

        try:
            transfer_date = datetime.strptime(values[_TRANSFER_DATE], date_format).date()
        except ValueError:
            raise ValueError(f"T-Bank register row {reader.line_num} requires a valid transfer date") from None
        amounts = {
            key: _rub(values[header], reader.line_num, allow_whole=detailed)
            for key, header in money_columns.items()
        }
        if detailed:
            # The original register reports this tax within the bank fee.
            amounts["bank_fees_rub"] += _rub(values[_VAT_HEADER], reader.line_num, allow_whole=True)
        gross = amounts["gross_receipts_rub"]
        fees = amounts["bank_fees_rub"] + amounts["fiscalization_agent_fees_rub"]
        if gross <= 0 or gross - fees != amounts["listed_transfer_rub"]:
            raise ValueError(f"T-Bank register row {reader.line_num} does not reconcile to the listed transfer")
        payments[order_id] = dict(bank_payment_id=bank_payment_id, transfer_date=transfer_date, **amounts)
    return payments


def load_tbank_settlement_debits(connection, export_paths):
    """Match register payments to credited NABEX orders and return aggregate RUB totals."""
    if not isinstance(export_paths, (list, tuple)) or not export_paths:
        raise ValueError("At least one T-Bank settlement register is required")
    documents = {}
    for path in export_paths:
        name = Path(path).name
        if name in documents:
            raise ValueError("Duplicate NABEX order across T-Bank registers: duplicate source document name")
        documents[name] = Path(path).read_bytes()
    return load_tbank_settlement_debits_from_contents(connection, documents)


def load_tbank_settlement_debits_from_contents(connection, documents):
    """Reconcile the exact original bytes supplied by a caller."""
    if not isinstance(documents, dict) or not documents:
        raise ValueError("At least one T-Bank settlement document is required")
    payments = {}
    for name, content in documents.items():
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError("T-Bank source document names must be canonical")
        batch = parse_tbank_settlement_debits(content)
        if payments.keys() & batch.keys():
            raise ValueError("Duplicate NABEX order across T-Bank settlement registers")
        payments.update(batch)
    if not payments:
        raise ValueError("T-Bank settlement registers contain no payments")

    orders = _read_verified_tbank_orders(connection, list(payments))
    totals = dict.fromkeys(_MONEY_COLUMNS, Decimal("0.00"))
    by_day = {}
    for order_id, payment in payments.items():
        order = orders[order_id]
        if (payment["bank_payment_id"] != order["bank_payment_id"]
                or payment["gross_receipts_rub"] != Decimal(order["amount_kopecks"]).scaleb(-2)):
            raise ValueError("T-Bank register payment disagrees with the verified NABEX order")
        subtotal = by_day.setdefault(payment["transfer_date"], {
            "payment_count": 0, **dict.fromkeys(_MONEY_COLUMNS, Decimal("0.00")),
        })
        subtotal["payment_count"] += 1
        for field in totals:
            totals[field] += payment[field]
            subtotal[field] += payment[field]
    return dict(
        payment_count=len(payments),
        **totals,
        by_transfer_date=[
            dict(transfer_date=day.isoformat(), **by_day[day]) for day in sorted(by_day)
        ],
        source_authenticity_verified=False,
        source_coverage_verified=False,
        verification_status="unsigned_original_register",
    )


def load_authenticated_tbank_settlement_debits(
    connection, documents, *, manifest, source_system, account_id,
    period_start, period_end, scope_attestation=None,
):
    """Verify signed provenance and coverage over the exact bytes being reconciled."""
    if not isinstance(documents, dict) or not documents:
        raise ValueError("At least one original T-Bank document is required")
    parsed = []
    for name, content in documents.items():
        rows = parse_tbank_settlement_debits(content)
        for payment in rows.values():
            parsed.append({
                "payment_id": payment["bank_payment_id"],
                "source_document": name,
                "transfer_date": payment["transfer_date"].isoformat(),
                "currency": "RUB",
                "amount": payment["gross_receipts_rub"],
            })
    coverage = verify_authenticated_financial_source_coverage(
        parsed, manifest=manifest, document_contents=documents,
        trusted_public_keys=load_trusted_financial_manifest_public_keys(),
        source_kind="tbank_settlement", source_system=source_system,
        account_id=account_id, period_start=period_start, period_end=period_end,
        scope_attestation=scope_attestation,
    )
    if not coverage["manifest_authenticity_verified"] or not coverage["is_complete"]:
        raise ValueError("Authenticated T-Bank settlement authenticity or coverage is incomplete")
    result = load_tbank_settlement_debits_from_contents(connection, documents)
    return {
        **result,
        "source_authenticity_verified": True,
        "source_coverage_verified": True,
        "release_eligible": bool(coverage["release_eligible"]),
        "verification_status": (
            "signed_manifest_and_scope_authority_verified"
            if coverage["release_eligible"] else "signed_manifest_verified_staging_only"
        ),
        "manifest_id": coverage["manifest_id"],
        "signing_key_id": coverage["signing_key_id"],
        "source_account_id": coverage["source_account_id"],
        "coverage": coverage,
    }


def _rub(value, line_number, *, allow_whole=False):
    pattern = r"[0-9]{1,17}(?:[.,][0-9]{1,2})?" if allow_whole else r"[0-9]{1,17}[.,][0-9]{2}"
    if not re.fullmatch(pattern, value):
        raise ValueError(f"T-Bank register row {line_number} requires an exact RUB amount")
    return Decimal(value.replace(",", "."))
