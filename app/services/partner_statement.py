"""Read-only partner statement. Values come from commission records only."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape

PAGE = 50
FIELDS = ("id,created_at,referred_user_id,payment_provider,source_payment_id,"
          "payment_amount_rub,commission_percent,commission_amount_rub,status")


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
               "payment_amount_rub", "commission_percent", "commission_amount_rub", "status")
    labels = ("Дата", "ID клиента", "Провайдер", "ID платежа", "База, ₽",
              "Ставка, %", "Начисление, ₽", "Статус", "Проверка")
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>Комиссии партнёра</title><style>body{font:16px system-ui;margin:4%;'
             'color:#202631;background:#faf9f6}div{overflow:auto}table{border-collapse:collapse;'
             'background:white}th,td{text-align:left;padding:12px;border-bottom:1px solid #ddd}'
             'th{background:#242730;color:white}a{margin-right:2em}mark{background:#ffe0ac}</style>',
             f'<h1>Комиссии партнёра № {partner_id}</h1>',
             f'<p>Записей за всё время: {total}. Страница {page}.</p>',
             '<p>Сравнение с 10% по каждой записи. База указана в журнале комиссий. '
             'Поступления, возвраты и повторные начисления требуют отдельной сверки.</p>']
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
