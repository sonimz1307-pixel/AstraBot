"""Read-only partner statement. Values come from commission records only."""
from collections import Counter
from uuid import UUID
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape

PAGE = 50
FIELDS = ("id,created_at,referred_user_id,payment_provider,source_payment_id,"
          "payment_amount_rub,commission_percent,commission_amount_rub,status")



SOURCES = {
    "tbank": ("nabex_tbank_orders", "id", "amount_kopecks", "tb-", 100),
    "yookassa": ("yookassa_payment_intents", "payment_id", "amount_rub", "", 1),
}


def _payment_key(row):
    provider = str(row.get("payment_provider") or "").lower()
    source = str(row.get("source_payment_id") or "")
    if provider not in SOURCES:
        return None
    prefix = SOURCES[provider][3]
    if not source.startswith(prefix):
        return None
    raw = source[len(prefix):]
    try:
        if str(UUID(raw)) != raw:
            return None
    except ValueError:
        return None
    return provider, source


def _complete(query):
    response = query.execute()
    if not isinstance(response.data, list) or response.count != len(response.data):
        raise ValueError("Incomplete reconciliation")
    return response.data


def _compare(row, order, amount_field, divisor):
    if order is None:
        return "Заказ не найден"
    if not order.get("user_id") or str(order["user_id"]) != str(row.get("referred_user_id")):
        return "Проверить ID плательщика"
    if order.get("state") != "applied":
        return "Нет статуса applied"
    try:
        amount = Decimal(str(order.get(amount_field))) / divisor
        if not amount.is_finite() or amount <= 0 or amount != Decimal(str(row.get("payment_amount_rub"))):
            return "Проверить сумму заказа"
    except (InvalidOperation, ValueError):
        return "Сумма неизвестна"
    return "Заказ applied, ID и сумма совпали"


def reconcile(db, partner_id, rows):
    # Check references against all pages for this partner, never other partners.
    keys = {_payment_key(row) for row in rows} - {None}
    notes = {}
    for provider, (table, field, amount, prefix, divisor) in SOURCES.items():
        refs = sorted(source for name, source in keys if name == provider)
        if not refs:
            continue
        try:
            hits = _complete(db.table("partner_commissions")
                             .select("source_payment_id", count="exact")
                             .eq("partner_user_id", partner_id).in_("source_payment_id", refs))
            counts = Counter(hit["source_payment_id"] for hit in hits)
            orders = _complete(db.table(table).select(
                f"{field},user_id,state,{amount}", count="exact"
            ).in_(field, [ref[len(prefix):] for ref in refs]))
            lookup = {prefix + str(item[field]): item for item in orders}
            if len(lookup) != len(orders):
                raise ValueError("Ambiguous order")
        except Exception:
            for ref in refs:
                notes[(provider, ref)] = (None, None)
            continue
        for ref in refs:
            notes[(provider, ref)] = (counts[ref], lookup.get(ref))
    for row in rows:
        key = _payment_key(row)
        if not key:
            row["_audit"] = "Неподдерживаемый источник или формат ID"
            continue
        count, order = notes[key]
        if not count:
            row["_audit"] = "Сверка недоступна"
            continue
        _, _, amount, _, divisor = SOURCES[key[0]]
        label = "Одна запись" if count == 1 else f"Повтор ID: {count} записей"
        row["_audit"] = label + ". " + _compare(row, order, amount, divisor)


def read_page(db, partner_id, page):
    start = (page - 1) * PAGE
    result = (db.table("partner_commissions").select(FIELDS, count="exact")
              .eq("partner_user_id", partner_id)
              .order("created_at", desc=True).order("id", desc=True)
              .range(start, start + PAGE - 1).execute())
    if result.count is None or not isinstance(result.data, list):
        raise ValueError("Incomplete commission response")
    if len(result.data) != min(PAGE, max(0, result.count - start)):
        raise ValueError("Incomplete page")
    reconcile(db, partner_id, result.data)
    return result.data, result.count


def checks(row, partner_id):
    flags = []
    if not str(row.get("source_payment_id") or "").strip():
        flags.append("Нет ID платежа")
    if str(row.get("referred_user_id")) == str(partner_id):
        flags.append("Совпадают ID")
    try:
        base, rate, actual = (Decimal(str(row.get(k))) for k in (
            "payment_amount_rub", "commission_percent", "commission_amount_rub"))
        if not all(v.is_finite() for v in (base, rate, actual)):
            raise ValueError
        if rate != 10:
            flags.append("Ставка отличается от 10%")
        if base <= 0 or actual < 0:
            flags.append("Проверить корректировку")
        if actual != (base / 10).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
            flags.append("Сумма отличается от 10%")
    except (InvalidOperation, ValueError):
        flags.append("Неполные суммы или ставка")
    return ", ".join(flags) or "Совпадает с 10%"


def render(partner_id, rows, total, page):
    columns = ("created_at", "referred_user_id", "payment_provider", "source_payment_id",
               "payment_amount_rub", "commission_percent", "commission_amount_rub", "status", "_audit")
    labels = ("Дата", "ID клиента", "Провайдер", "ID платежа", "База, ₽",
              "Ставка, %", "Начисление, ₽", "Статус", "Сверка с заказом", "Проверка")
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>Комиссии партнёра</title><style>body{font:16px system-ui;margin:4%;'
             'color:#202631;background:#faf9f6}div{overflow:auto}table{border-collapse:collapse;'
             'background:white}th,td{text-align:left;padding:12px;border-bottom:1px solid #ddd}'
             'th{background:#242730;color:white}a{margin-right:2em}mark{background:#ffe0ac}</style>',
             f'<h1>Комиссии партнёра № {partner_id}</h1>',
             f'<p>Записей за всё время: {total}. Страница {page}.</p>',
             '<p>Сравнение с 10% по каждой записи. База указана в журнале комиссий. '
             'Повторы ID проверяются по всем страницам партнёра. Повтор может быть корректировкой. '
             'Статус applied отражает обработку в NABEX. Поступления и возвраты у банка не проверены.</p>']
    if rows:
        parts.append('<p>От новых к старым. Даты в формате источника.</p><div><table><thead><tr>')
        parts.extend(f'<th>{label}</th>' for label in labels)
        parts.append('</tr></thead><tbody>')
        for row in rows:
            parts.append('<tr>')
            for key in columns:
                value = row.get(key)
                parts.append('<td>' + escape(str(value) if value is not None else '—') + '</td>')
            note = checks(row, partner_id)
            if note != "Совпадает с 10%":
                note = f'<mark>{note}</mark>'
            parts.append(f'<td>{note}</td></tr>')
        parts.append('</tbody></table></div>')
    else:
        parts.append('<p>На этой странице записей нет.</p>')
    parts.append('<p>')
    if page > 1:
        parts.append(f'<a href="?page={page-1}">Назад</a>')
    if page * PAGE < total:
        parts.append(f'<a href="?page={page+1}">Далее</a>')
    return ''.join(parts) + '</p></html>'
