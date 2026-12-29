"""Server-rendered visual prototype; synthetic reports only, no browser scripts."""
from html import escape

from seo_conversion_report_fixture import project_fixture_report

LABELS = {
    "home": "Главная", "models": "Каталог моделей", "video": "AI-видео",
    "animate": "Оживление фото", "marketplace": "Маркетплейсы",
    "product_photo": "Фото товаров", "ads": "Рекламное видео",
    "music": "AI-музыка", "voice": "Озвучка", "business": "AI для бизнеса",
    "video_calc": "Статья о видео",
}


def money(value):
    if value is None:
        return "Нет данных"
    sign = "−" if value < 0 else ""
    rubles, kopecks = divmod(abs(value), 100)
    return sign + f"{rubles:,}".replace(",", " ") + f",{kopecks:02d} ₽"


def count(value):
    return f"{value:,}".replace(",", " ")


def rate(row):
    users = row["observed_users"]
    return f'{row["buyers"] * 100 / users:.1f}%'.replace(".", ",") if users else "—"


def render_fixture_report(raw):
    report = project_fixture_report(raw)
    totals = report["totals"]
    def cells(row):
        return [
            count(row["observed_users"]), count(row["verified_new_registrations"]),
            count(row["buyers"]), rate(row), money(row["gross_confirmed_kopecks"]),
            money(row.get("observed_refund_kopecks")),
            money(row.get("observed_expenses_kopecks")),
            money(row.get("provisional_cash_contribution_kopecks")),
        ]
    def row(label, values, tag="td"):
        return '<tr><th scope="row">' + escape(label) + "</th>" + "".join(
            f"<{tag}>" + escape(v) + f"</{tag}>" for v in values
        ) + "</tr>"
    rows = "".join(row(LABELS[s], cells(report["sources"][s])) for s in LABELS)
    cards = [
        ("Пользователи", count(totals["observed_users"])),
        ("Покупатели", count(totals["buyers"])),
        ("Конверсия в покупку", rate(totals)),
        ("Подтверждённые поступления", money(totals["gross_confirmed_kopecks"])),
        ("Учтённые возвраты", money(totals.get("observed_refund_kopecks"))),
        ("Учтённые прямые расходы", money(totals.get("observed_expenses_kopecks"))),
        ("Остаток после учтённых расходов", money(totals.get("provisional_cash_contribution_kopecks"))),
        ("Чистая прибыль", "Нет данных"),
    ]
    blocks = "".join('<div class="metric"><span>' + escape(label) + '</span><strong>' +
                     escape(value) + '</strong></div>' for label, value in cards)
    period = escape(report["observed_from"]) + " — " + escape(report["as_of"])
    return """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NABEX — тестовая SEO-аналитика</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f4f0;color:#282725;font:15px/1.5 system-ui,sans-serif}
main{max-width:1280px;margin:auto;padding:28px 20px}h1{font-size:clamp(24px,4vw,36px);line-height:1.2;margin:8px 0}
h2{font-size:20px;margin-top:28px}.eyebrow{font-size:12px;letter-spacing:.14em;font-weight:700;color:#68502c}
.notice{border:1px solid #d5c6a9;padding:14px;background:#fff9ea;border-radius:12px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));gap:12px;margin:20px 0}
.metric{background:#fff;border:1px solid #e0ddd4;border-radius:12px;padding:16px;min-width:0}
.metric span{display:block;color:#57534b;font-size:13px}.metric strong{display:block;font-size:clamp(20px,3vw,26px);overflow-wrap:anywhere;margin-top:8px}
.scroll{overflow-x:auto;border:1px solid #e0ddd4;border-radius:12px;background:#fff}
table{width:100%;border-collapse:collapse;min-width:980px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:12px;border-bottom:1px solid #e7e4dc}th:first-child{text-align:left}
thead,tfoot{background:#eeeae1}caption{text-align:left;padding:12px;color:#57534b}
:focus-visible{outline:3px solid #8a5d19;outline-offset:3px}
</style></head><body><main>
<div class="eyebrow">NABEX / SEO / FIXTURE</div><h1>Конверсия и финансовые показатели</h1>
<p class="notice"><strong>Только искусственные данные.</strong> Не реальная выручка NABEX.
Полнота источников не подтверждена. Остаток не является чистой прибылью.</p>
<p>Период (UTC): """ + period + """ · Окно атрибуции: 30 дней.</p>
<section class="metrics" aria-label="Сводные показатели">""" + blocks + """</section>
<h2 id="sources">По источникам переходов</h2>
<div class="scroll" tabindex="0" role="region" aria-labelledby="sources"><table>
<caption>Только сопоставленные переходы. Несопоставленные суммы не входят в итог.</caption>
<thead><tr><th scope="col">Источник</th><th scope="col">Пользователи</th>
<th scope="col">Регистрации</th><th scope="col">Покупатели</th><th scope="col">Конверсия</th>
<th scope="col">Поступления</th><th scope="col">Возвраты</th><th scope="col">Расходы</th>
<th scope="col">Остаток</th></tr></thead><tbody>""" + rows + """</tbody>
<tfoot>""" + row("Итого по источникам", cells(totals)) + """</tfoot></table></div>
<p>Нет данных ≠ 0. Конверсия рассчитана по наблюдаемым пользователям, включая незавершённое окно.
SEO-метка не доказывает органический поиск. Пропущенные или истёкшие записи: """ + count(report["missing_or_expired_touches"]) + """;
неоднозначные первые источники: """ + count(report["ambiguous_first_touch_users"]) + """.</p>
</main></body></html>"""
