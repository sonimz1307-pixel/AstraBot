"""Verify the actual video library and MP4 download in Chromium."""
import hashlib
import json
import os
from pathlib import Path
from playwright.sync_api import TimeoutError as BrowserTimeout, expect, sync_playwright

ORIGIN = "http://127.0.0.1:18764"
MANIFEST = Path(__file__).with_name("fixtures") / "workspace-history-staging.json"

def main():
    fixtures = {r["id"]: r["sha256"] for r in json.loads(MANIFEST.read_text(encoding="utf-8-sig")) if r["buyer"] == "A"}
    assert len(fixtures) == 6
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 980}, accept_downloads=True)
        login = context.request.post(ORIGIN + "/api/workspace/auth/email-login", data={
            "email": os.environ["WORKSPACE_QA_EMAIL_A"], "password": os.environ["WORKSPACE_QA_PASSWORD_A"]})
        assert login.ok, f"Test login HTTP {login.status}"
        result = login.json()
        assert not result.get("legal_consent_required")
        assert int(result["user"]["workspace_user_id"]) == 990000100003
        context.add_init_script("localStorage.setItem('astrabot:studio', 'video'); localStorage.setItem('astrabot:authToken', " + json.dumps(result["access_token"]) + ")")
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(ORIGIN + "/") else route.abort())
        page = context.new_page()
        page.goto(ORIGIN + "/#workspace", wait_until="domcontentloaded")
        mode = "full Workspace"
        try:
            page.wait_for_function("typeof setVideoPanel === 'function'", timeout=8000)
        except BrowserTimeout:
            mode = "isolated Workspace library"
            page.goto(ORIGIN + "/qa-video-library", wait_until="domcontentloaded")
        panel = page.get_by_role("button", name="История видео", exact=True).filter(visible=True).first
        cards = page.locator('[data-action="use-history-item"]').filter(visible=True)
        page.locator('button[data-action="show-video-library"]:visible, .history-item.compact:visible').first.wait_for(
            state="visible", timeout=30000)
        if panel.is_visible():
            panel.click()
        try:
            expect(cards).to_have_count(6, timeout=30000)
        except AssertionError:
            print("History panel visible:", page.get_by_role("heading", name="Библиотека видео").is_visible())
            for text in ("Пока нет сохранённых видео.", "Не удалось загрузить историю видео.", "Загружаем историю видео…"):
                print(text, page.get_by_text(text, exact=True).is_visible())
            raise
        assert set(cards.evaluate_all("(nodes) => nodes.map(node => node.dataset.generationId)")) == set(fixtures)
        target = sorted(fixtures)[0]
        cards.and_(page.locator(f'[data-generation-id="{target}"]')).click()
        download = page.locator(f'[data-action="download-video-result"][data-generation-id="{target}"]').filter(visible=True).first
        with page.expect_download(timeout=25000) as event:
            download.click(timeout=20000)
        downloaded = event.value
        assert downloaded.suggested_filename.lower().endswith(".mp4")
        assert hashlib.sha256(Path(downloaded.path()).read_bytes()).hexdigest() == fixtures[target]
        print(f"Chromium ({mode}): 6 own history cards; 1 MP4 downloaded from live staging Storage; SHA-256 matched")
        browser.close()

if __name__ == "__main__":
    main()
