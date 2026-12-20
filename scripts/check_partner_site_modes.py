"""Isolated browser checks of production render functions, no remote requests."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

source = Path("web_workspace_frontend/app.js").read_text()
helpers = source[source.index("function normalizePartnerRefCode"):source.index("function capturePartnerRefFromUrl")]
views = source[source.index("function partnerDashboard()"):source.index("function renderProfileWorkspace()")]
setup = """
const state = {authToken:'test', me:{}, partner:{}};
const PARTNER_BOT_USERNAME='TestBot';
const escapeHtml = String, formatRub = x => String(x)+' ₽';
"""
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
    page = browser.new_page()
    page.add_script_tag(content=setup+helpers+views)
    for mode, status, amount, expected in [
        ("tokens", "review", 42, "Сверяем"),
        ("tokens", "ready", 42, "42 ток."),
        ("tokens", "ready", 51, "Сверяем"),
        ("unknown", "ready", 42, "недоступны"),
        ("rub", "ready", 42, "₽"),
    ]:
        data = dict(mode=mode, status=status, ok=True, profile=dict(ref_code="ABC"),
                    stats=dict(earned_tokens=50, credited_tokens=amount, available_balance_rub=1700))
        page.evaluate("""d => {
          state.partner.dashboard=d;
          document.body.innerHTML=renderPartnerWorkspace()+renderPartnerInspector();
        }""", data)
        body = page.locator("body").inner_text()
        assert expected in body, body
        assert ("₽" in body) == (mode == "rub")
        assert page.locator("#partnerPayoutCard").count() == int(mode=="rub")
        assert page.locator("#partnerSiteLink").input_value().endswith("?ref=ABC")
        assert page.locator("#partnerBotLink").input_value().endswith("start=ref_ABC")
        print(mode, status, amount, "OK")
    browser.close()
