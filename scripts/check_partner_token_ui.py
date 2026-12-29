from pathlib import Path
from playwright.sync_api import sync_playwright
import os
with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), args=["--no-sandbox"])
    for width in [320,390]:
        page=b.new_page(viewport={"width":width,"height":800})
        errors=[]
        page.on("pageerror",lambda e: errors.append(str(e)))
        def route(r):
            if r.request.resource_type=="document":
                r.fulfill(content_type="text/html",body=Path("webapp_account.html").read_text())
            elif "/api/tg/account" in r.request.url:
                r.fulfill(json=dict(ok=True,partner_balance=balance,ref_code="TEST"))
            else:
                r.fulfill(body="window.NabexTelegramPaymentStatus=()=>()=>{};",content_type="application/javascript")
        page.route("**/*",route)
        for balance in [dict(available_balance_rub=25),dict(mode="tokens",status="review",available_balance_rub=999),dict(mode="tokens",status="ready",earned_tokens=50,credited_tokens=42),dict(mode="tokens",status="ready",earned_tokens=1,credited_tokens=42),dict(mode="unknown")]:
            page.goto("https://local.invalid/account")
            page.wait_for_function("document.getElementById('refCode').textContent==='TEST'",timeout=2500)
            val=page.locator("#refMonthIncome").inner_text()
            cash=page.locator("[data-partner-payout]").is_visible()
            print(width,val,cash,errors)
            assert cash==("mode" not in balance)
            assert not errors
            if cash: assert "25" in val
            elif balance.get("earned_tokens")==50: assert "42" in val
            else: assert val=="—"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.close()
    b.close()
