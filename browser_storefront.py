"""Loopback buyer storefront for the isolated Trends staging project."""

import hashlib
import hmac
import json
import os
import re
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

STORAGE_HOST = "hdvxbqublximmgbmmybl.supabase.co"
GATEWAY = f"https://{STORAGE_HOST}/functions/v1/workshop-browser-beta"
RESULT_PREFIX = "trend-beta-results/buyer/"
MAX_RESULT_BYTES = 1_048_576
PUBLIC_ORIGIN = os.environ.get("RENDER_EXTERNAL_URL", "http://127.0.0.1:8796").rstrip("/")
PUBLIC_HOST = urlsplit(PUBLIC_ORIGIN).netloc
HOSTED = PUBLIC_ORIGIN.startswith("https://")
TESTERS = json.loads(os.environ.get("TRENDS_STAGING_TESTERS", "{}"))
LOGIN = """<!doctype html><html lang="ru"><meta charset="utf-8">
<title>Вход в тестовую витрину</title><main>
<h1>Мастерская трендов · Staging</h1>
<form method="post" action="/login">
<p><label>Тестовый логин <input name="user" autocomplete="username" required></label></p>
<p><label>Код доступа <input name="code" type="password" autocomplete="current-password" required></label></p>
<button>Войти</button></form></main></html>"""


def sign_session(user, expiry):
    value = f"{user}.{expiry}"
    return value + "." + hmac.new(bytes.fromhex(TESTERS[user]), value.encode(), "sha256").hexdigest()


class NoStorageRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


STORAGE_CLIENT = build_opener(NoStorageRedirect())
HTML = """<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Мастерская трендов · Staging</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#141312;color:#fff4e9;font:16px system-ui,sans-serif}
main{max-width:1040px;margin:auto;padding:48px 24px}a{color:#ffaf68}h1{font-size:clamp(32px,6vw,56px);margin:12px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px;margin-top:28px}
article,section{background:#23201e;border:1px solid #493d34;border-radius:14px;padding:20px}
p{line-height:1.55}small{color:#e3c9b0}button,.download{background:#ffaf68;color:#24170d;border:0;border-radius:8px;
padding:12px 16px;display:inline-block;font:inherit;font-weight:700;cursor:pointer}button:disabled{opacity:.5}
img,video{display:block;max-width:100%;max-height:440px;margin:16px 0;background:#141312}
#feedback{margin-top:16px;min-height:1.5em} [hidden]{display:none!important}
</style>
<main><a href="/">Мастерская трендов</a><h1>Тестовая витрина</h1>
<p>Покупки используют тестовый баланс и готовые образцы тестового провайдера.</p>
<div id="catalog" class="grid"></div><section id="detail" hidden></section>
<p id="feedback" role="status" aria-live="polite"></p></main>
<script>
const catalog = document.querySelector("#catalog"), detail = document.querySelector("#detail");
const feedback = document.querySelector("#feedback");
function element(tag, text) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  return node;
}
async function api(action, slug) {
  const response = await fetch("/stage-api?" + new URLSearchParams({action,slug:slug||""}),
    {method:action==="buy" ? "POST" : "GET"});
  if (!response.ok) throw new Error("Staging API: HTTP " + response.status);
  return response.json();
}
function showResult(card, result) {
  if (detail.querySelector(".download")) return;
  const media = element(card.type==="video" ? "video" : "img");
  media.src = result.url;
  if (card.type==="video") media.controls = true;
  else media.alt = "Результат: " + card.title;
  const link = element("a","Скачать результат");
  link.className = "download";
  link.href = "/download?" + new URLSearchParams({slug:card.slug});
  detail.append(media,link);
}
async function update(card,button) {
  const result = await api("status",card.slug);
  if (result.status==="completed") {
    button.disabled = true;
    feedback.textContent = "Результат готов";
    showResult(card,result);
  } else if (["failed","cancelled","refunded","needs_reconciliation"].includes(result.status)) {
    button.disabled = true;
    feedback.textContent = "Задача не завершена: " + result.status;
  } else if (result.status !== "new") {
    button.disabled = true;
    feedback.textContent = "Тестовая задача в очереди";
    window.setTimeout(() => update(card,button).catch(showError),2000);
  }
}
function showError(error) { feedback.textContent = error.message; }
async function openCard(card) {
  catalog.hidden = true; detail.hidden = false;
  const button = element("button","Купить за 1 тестовый токен");
  detail.replaceChildren(element("h2",card.title), element("p",card.description),button);
  button.addEventListener("click",async () => {
    button.disabled = true;
    try { await api("buy",card.slug); await update(card,button); }
    catch(error) { showError(error); }
  });
  await update(card,button);
}
async function start() {
  const cards = await api("list");
  const slug = new URLSearchParams(location.search).get("card");
  if (slug) {
    const card = cards.find(item=>item.slug===slug);
    if (!card) throw new Error("Карточка отсутствует в каталоге staging");
    return openCard(card);
  }
  for (const card of cards) {
    const article = element("article");
    const link = element("a",card.title);
    link.href = "/?" + new URLSearchParams({card:card.slug});
    article.append(element("small",card.type==="video"?"Видео":"Фото"),element("h2"),element("p",card.description));
    article.querySelector("h2").append(link);
    catalog.append(article);
  }
}
start().catch(showError);
</script></html>"""


class Storefront(BaseHTTPRequestHandler):
    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def reply(self, code, payload, kind, *, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(payload)

    def stage_request(self, action, slug):
        payload = json.dumps(dict(action=action, slug=slug)).encode()
        request = Request(GATEWAY, data=payload, headers={
            "Authorization": "Bearer " + os.environ["TRENDS_BROWSER_ANON"],
            "x-browser-beta-token": os.environ["TRENDS_BROWSER_CAPABILITY"],
            "Content-Type": "application/json",
        })
        with urlopen(request, timeout=15) as response:
            return response.read()

    def has_test_session(self):
        if not HOSTED:
            return True
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            value = cookie["__Host-trend-beta"].value
            user, expiry, _ = value.split(".")
            return time.time() < int(expiry) and hmac.compare_digest(value, sign_session(user, expiry))
        except (KeyError, ValueError):
            return False

    def login(self):
        if self.headers.get("Origin") != PUBLIC_ORIGIN:
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError("Invalid form size")
            form = parse_qs(self.rfile.read(size).decode())
            user, code = form["user"][0], form["code"][0]
            digest = hashlib.sha256(code.encode()).hexdigest()
            known = TESTERS.get(user, "0" * 64)
            if not hmac.compare_digest(digest, known) or user not in TESTERS:
                self.send_error(403, "Test group only")
                return
        except (KeyError, ValueError):
            self.send_error(400)
            return
        session = sign_session(user, int(time.time()) + 3600)
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", f"__Host-trend-beta={session}; Max-Age=3600; Path=/; Secure; HttpOnly; SameSite=Strict")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def download_result(self, slug):
        if not slug or not re.fullmatch(r"staging-beta-[a-z-]+", slug):
            self.send_error(404)
            return
        try:
            result = json.loads(self.stage_request("status", slug))
            if result.get("status") != "completed":
                self.send_error(409, "Result is not ready")
                return
            storage_path = result.get("storage_path") or ""
            kinds = {"png": "image/png", "mp4": "video/mp4"}
            extension = storage_path.rsplit(".", 1)[-1]
            filename = f"{slug}.{extension}"
            if extension not in kinds or storage_path != RESULT_PREFIX + filename:
                self.send_error(502, "Unexpected staging object")
                return
            media_url = result["url"]
            target = urlsplit(media_url)
            expected = f"/storage/v1/object/sign/{storage_path}"
            if (target.scheme, target.netloc, target.path) != ("https", STORAGE_HOST, expected):
                self.send_error(502, "Unexpected staging Storage URL")
                return
            with STORAGE_CLIENT.open(media_url, timeout=15) as response:
                if response.headers.get_content_type() != kinds[extension]:
                    self.send_error(502, "Unexpected staging Storage response")
                    return
                body = response.read(MAX_RESULT_BYTES + 1)
            if not 0 < len(body) <= MAX_RESULT_BYTES:
                self.send_error(502, "Unexpected staging file size")
                return
        except (KeyError, ValueError, OSError):
            self.send_error(502, "Staging Storage download failed")
            return
        self.reply(200, body, kinds[extension], filename=filename)

    def handle_request(self):
        if self.headers.get("Host") != PUBLIC_HOST:
            self.send_error(403)
            return
        target = urlsplit(self.path)
        if self.command == "GET" and target.path == "/healthz":
            self.reply(200, b"ok", "text/plain")
            return
        if HOSTED and self.command == "POST" and target.path == "/login":
            self.login()
            return
        if not self.has_test_session():
            if self.command == "GET" and target.path == "/":
                self.reply(401, LOGIN.encode(), "text/html; charset=utf-8")
            else:
                self.send_error(401)
            return
        if self.command == "GET" and target.path == "/":
            self.reply(200, HTML.encode(), "text/html; charset=utf-8")
            return
        params = parse_qs(target.query)
        slug = params.get("slug", [None])[0]
        if self.command == "GET" and target.path == "/download":
            self.download_result(slug)
            return
        if target.path != "/stage-api":
            self.send_error(404)
            return
        action = params.get("action", [""])[0]
        allowed = {"GET": {"list", "status"}, "POST": {"buy"}}
        if action not in allowed[self.command]:
            self.send_error(405)
            return
        if self.command == "POST" and self.headers.get("Origin") != PUBLIC_ORIGIN:
            self.send_error(403)
            return
        try:
            data = self.stage_request(action, slug)
        except OSError:
            self.reply(502, b'{"error":"Staging API failed"}', "application/json")
            return
        self.reply(200, data, "application/json")


if __name__ == "__main__":
    for setting in ("TRENDS_BROWSER_ANON", "TRENDS_BROWSER_CAPABILITY"):
        if not os.environ.get(setting):
            raise SystemExit("Missing staging environment: " + setting)
    if HOSTED:
        if not TESTERS or any(
            not re.fullmatch(r"[a-z0-9_-]{1,50}", user) or not re.fullmatch(r"[a-f0-9]{64}", digest)
            for user, digest in TESTERS.items()
        ):
            raise SystemExit("Configure named staging testers with access-code digests")
        bind = ("0.0.0.0", int(os.environ["PORT"]))
    else:
        bind = ("127.0.0.1", 8796)
    ThreadingHTTPServer.allow_reuse_address = False
    ThreadingHTTPServer(bind, Storefront).serve_forever()

