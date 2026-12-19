"""Server-rendered synthetic dashboard using the common private projection."""
from html import escape

from seo_conversion_privacy_fixture import project_private_fixture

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
    return "Нет данных" if value is None else f"{value:,}".replace(",", " ")


def rate(row):
    users, buyers = row.get("observed_users"), row.get("buyers")
    if users is None or buyers is None or users <= 0:
        return "Нет данных"
    return f"{buyers * 100 / users:.1f}%".replace(".", ",")


def render_fixture_report(raw, support):
    """Render only the same suppressed projection used by the fixture JSON API."""
    report = project_private_fixture(raw, support)

    def row(label, values, tag="td"):
        return "<tr><th scope=\"row\">" + escape(label) + "</th>" + "".join(
            f"<{tag}>" + escape(str(value)) + f"</{tag}>" for value in values
        ) + "</tr>"

    rows = []
    for source in sorted(report["sources"]):
        values = report["sources"][source]
        label = LABELS.get(source, source)
        rows.append(row(label, [
            count(values.get("observed_users")),
            count(values.get("buyers")),
            rate(values),
            money(values.get("gross_confirmed_kopecks")),
            money(values.get("observed_refund_kopecks")),
            money(values.get("observed_expenses_kopecks")),
            money(values.get("provisional_cash_contribution_kopecks")),
        ]))
    return """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NABEX — тестовая SEO-аналитика</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f4f0;color:#282725;font:15px/1.5 system-ui,sans-serif}
main{max-width:1280px;margin:auto;padding:28px 20px}h1{font-size:clamp(24px,4vw,36px);line-height:1.2}
.notice{border:1px solid #d5c6a9;padding:14px;background:#fff9ea;border-radius:12px}
.scroll{overflow-x:auto;border:1px solid #e0ddd4;border-radius:12px;background:#fff}
table{width:100%;border-collapse:collapse;min-width:900px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:12px;border-bottom:1px solid #e7e4dc}th:first-child{text-align:left}
thead{background:#eeeae1}:focus-visible{outline:3px solid #8a5d19;outline-offset:3px}
</style></head><body><main>
<p class="eyebrow">NABEX / SEO / FIXTURE</p><h1>Конверсия и финансовые показатели</h1>
<p class="notice"><strong>Только искусственные данные.</strong> Применена общая приватная проекция.
Скрытые или неподтверждённые значения показываются как «Нет данных».
Это не реальная выручка NABEX и не чистая прибыль.</p>
<h2 id="sources">По источникам переходов</h2>
<div class="scroll" tabindex="0" role="region" aria-labelledby="sources"><table>
<thead><tr><th scope="col">Источник</th><th scope="col">Пользователи</th>
<th scope="col">Покупатели</th><th scope="col">Конверсия</th><th scope="col">Поступления</th>
<th scope="col">Возвраты</th><th scope="col">Расходы</th><th scope="col">Остаток</th></tr></thead>
<tbody>""" + "".join(rows) + """</tbody></table></div>
<p>Итоги между источниками не публикуются. Нет данных не означает нулевое значение.
SEO-метка сама по себе не доказывает органический поиск.</p>
</main></body></html>"""
