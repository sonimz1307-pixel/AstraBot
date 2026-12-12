"""Browser smoke test for the disposable NB3 preview server."""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def check_preview(browser, width, height):
    page = browser.new_page(viewport={"width": width, "height": height})
    page.set_default_timeout(8000)
    posts = []

    def local_only(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "127.0.0.1:8765":
            return route.abort()
        if request.method == "POST":
            posts.append(url.path)
        route.continue_()

    page.route("**/*", local_only)
    page.on("pageerror", lambda error: print("Page error:", error))
    try:
        page.goto("http://127.0.0.1:8765/?nb3_preview=1#workspace", wait_until="domcontentloaded")
        page.wait_for_function("typeof nb3ValidationAvailable !== 'undefined' && nb3ValidationAvailable")
        page.wait_for_function("document.body.classList.contains('mobile-splash-gone')")
        assert page.evaluate("state.studio === 'image' && state.image.provider === 'nano_banana_3'")
        assert page.locator("#image_nb3Background").count() == 1
        assert page.locator("#image_nb3Format").count() == 1
        assert page.locator("#image_resolution option").all_text_contents() == ["1K", "2K", "4K", "8K"]
        page.evaluate("""() => {
            state.image.resolution = '4K';
            state.image.prompt = 'Северное сияние над Волгой';
            render();
        }""")
        if width < 800:
            page.locator('[data-action="mobile-open-settings"]:visible').first.click()
            save = page.locator('[data-action="mobile-save-settings"]:visible').first
            save.scroll_into_view_if_needed()
            page.wait_for_timeout(500)
            page.screenshot(path=f"nb3-preview/{width}-settings.png")
            save.click()
            page.wait_for_function("!document.body.classList.contains('mobile-sheet-open')")
            page.wait_for_timeout(500)
            button = page.locator('[data-action="mobile-show-create"]:visible').first
            assert "Тест" in button.inner_text(), button.inner_text()
            page.locator("#toastStack .toast").first.wait_for(state="hidden")
            assert page.locator("#mobileCreateLabel").evaluate("el => el.scrollWidth <= el.clientWidth")
        else:
            button = page.locator('[data-action="validate-nb3"]:visible').first
        button.scroll_into_view_if_needed()
        box = button.bounding_box()
        assert box and box["x"] >= -1 and box["x"] + box["width"] <= width + 1, box
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.screenshot(path=f"nb3-preview/{width}.png")
        with page.expect_response("**/nano-banana-3/validate") as result:
            button.click()
        payload = result.value.json()
        assert payload["validated"] and payload["tokens"] == 5 and payload["references"] == 0
        assert posts == ["/api/workspace/image/nano-banana-3/validate"], posts
        print(f"{width}x{height}: test button in bounds, one validation, no generation")
    except Exception:
        page.screenshot(path=f"nb3-preview/{width}-failure.png")
        raise
    finally:
        page.close()


Path("nb3-preview").mkdir(exist_ok=True)
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for viewport in [(1440, 900), (390, 844), (320, 740)]:
        check_preview(browser, *viewport)
    browser.close()
