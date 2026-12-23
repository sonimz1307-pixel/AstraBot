const html = "<!doctype html>\n<html lang=\"ru\"><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width\">\n<title>Мастерская трендов · Staging</title>\n<style>\n*{box-sizing:border-box}body{margin:0;background:#141312;color:#fff4e9;font:16px system-ui,sans-serif}\nmain{max-width:1040px;margin:auto;padding:48px 24px}a{color:#ffaf68}h1{font-size:clamp(32px,6vw,56px);margin:12px 0}\n.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px;margin-top:28px}\narticle,section{background:#23201e;border:1px solid #493d34;border-radius:14px;padding:20px}\np{line-height:1.55}small{color:#e3c9b0}button,.download{background:#ffaf68;color:#24170d;border:0;border-radius:8px;\npadding:12px 16px;display:inline-block;font:inherit;font-weight:700;cursor:pointer}button:disabled{opacity:.5}\nimg,video{display:block;max-width:100%;max-height:440px;margin:16px 0;background:#141312}\n#feedback{margin-top:16px;min-height:1.5em} [hidden]{display:none!important}\n</style>\n<main><a href=\"/\">Мастерская трендов</a><h1>Тестовая витрина</h1>\n<p>Покупки используют тестовый баланс и готовые образцы тестового провайдера.</p>\n<div id=\"catalog\" class=\"grid\"></div><section id=\"detail\" hidden></section>\n<p id=\"feedback\" role=\"status\" aria-live=\"polite\"></p></main>\n<script>\nconst catalog = document.querySelector(\"#catalog\"), detail = document.querySelector(\"#detail\");\nconst feedback = document.querySelector(\"#feedback\");\nfunction element(tag, text) {\n  const node = document.createElement(tag);\n  if (text) node.textContent = text;\n  return node;\n}\nasync function api(action, slug) {\n  const response = await fetch(\"/stage-api?\" + new URLSearchParams({action,slug:slug||\"\"}),\n    {method:action===\"buy\" ? \"POST\" : \"GET\"});\n  if (!response.ok) throw new Error(\"Staging API: HTTP \" + response.status);\n  return response.json();\n}\nfunction showResult(card, result) {\n  if (detail.querySelector(\".download\")) return;\n  const media = element(card.type===\"video\" ? \"video\" : \"img\");\n  media.src = \"/result?\" + new URLSearchParams({slug:card.slug,run:result.id});\n  if (card.type===\"video\") media.controls = true;\n  else media.alt = \"Результат: \" + card.title;\n  const link = element(\"a\",\"Скачать результат\");\n  link.className = \"download\";\n  link.href = \"/download?\" + new URLSearchParams({slug:card.slug,run:result.id});\n  detail.append(media,link);\n}\nasync function update(card,button) {\n  const result = await api(\"status\",card.slug);\n  if (result.status===\"completed\") {\n    button.disabled = true;\n    feedback.textContent = \"Результат готов\";\n    showResult(card,result);\n  } else if ([\"failed\",\"cancelled\",\"refunded\",\"needs_reconciliation\"].includes(result.status)) {\n    button.disabled = true;\n    feedback.textContent = \"Задача не завершена: \" + result.status;\n  } else if (result.status !== \"new\") {\n    button.disabled = true;\n    feedback.textContent = \"Тестовая задача в очереди\";\n    window.setTimeout(() => update(card,button).catch(showError),2000);\n  }\n}\nfunction showError(error) { feedback.textContent = error.message; }\nasync function openCard(card) {\n  catalog.hidden = true; detail.hidden = false;\n  const button = element(\"button\",\"Купить за 1 тестовый токен\");\n  detail.replaceChildren(element(\"h2\",card.title), element(\"p\",card.description),button);\n  button.addEventListener(\"click\",async () => {\n    button.disabled = true;\n    try { await api(\"buy\",card.slug); await update(card,button); }\n    catch(error) { showError(error); }\n  });\n  await update(card,button);\n}\nasync function start() {\n  const cards = await api(\"list\");\n  const slug = new URLSearchParams(location.search).get(\"card\");\n  if (slug) {\n    const card = cards.find(item=>item.slug===slug);\n    if (!card) throw new Error(\"Карточка отсутствует в каталоге staging\");\n    return openCard(card);\n  }\n  for (const card of cards) {\n    const article = element(\"article\");\n    const link = element(\"a\",card.title);\n    link.href = \"/?\" + new URLSearchParams({card:card.slug});\n    article.append(element(\"small\",card.type===\"video\"?\"Видео\":\"Фото\"),element(\"h2\"),element(\"p\",card.description));\n    article.querySelector(\"h2\").append(link);\n    catalog.append(article);\n  }\n}\nstart().catch(showError);\n</script></html>";

const HOST = "hdvxbqublximmgbmmybl.supabase.co";
const RPC = `https://${HOST}/functions/v1/workshop-render-buyer-readonly`;
const TYPES = { png: "image/png", mp4: "video/mp4" };
const HEADERS = { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff" };

async function stage(env, subjectHash, action, slug = null) {
  const response = await fetch(RPC, {
    method: "POST",
    redirect: "error",
    headers: {
      "x-browser-beta-token": env.TRENDS_BROWSER_CAPABILITY,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ action, slug, subject_hash: subjectHash }),
  });
  if (!response.ok) throw new Error("Staging API rejected request");
  return response.json();
}

async function file(request, env, subjectHash, slug, runId, attachment) {
  const result = await stage(env, subjectHash, "status", slug);
  if (result.id !== runId || result.status !== "completed") {
    return new Response(null, { status: 404, headers: HEADERS });
  }
  const media = new URL(result.url);
  const suffix = result.storage_path?.split(".").at(-1);
  const filename = `${slug}.${suffix}`;
  const objectName = `trend-beta-results/buyer/${filename}`;
  if (!Object.hasOwn(TYPES, suffix) || result.storage_path !== objectName ||
      media.origin !== `https://${HOST}` || media.pathname !== `/storage/v1/object/sign/${objectName}`) {
    throw new Error("Unexpected staging Storage object");
  }
  const range = attachment ? null : request.headers.get("Range");
  if (range && !/^bytes=(?:\d+-\d*|-\d+)$/.test(range)) return new Response(null, { status: 416, headers: HEADERS });
  const response = await fetch(media, { redirect: "error", headers: range ? { Range: range } : {} });
  const size = Number(response.headers.get("Content-Length"));
  if (!response.ok || !(size > 0 && size <= 1048576) ||
      response.headers.get("Content-Type")?.split(";")[0] !== TYPES[suffix]) {
    throw new Error("Invalid staging Storage response");
  }
  const headers = new Headers({ ...HEADERS, "Content-Type": TYPES[suffix],
    "Content-Length": String(size), "Accept-Ranges": "bytes" });
  if (response.headers.has("Content-Range")) headers.set("Content-Range", response.headers.get("Content-Range"));
  if (attachment) headers.set("Content-Disposition", `attachment; filename="${filename}"`);
  return new Response(response.body, { status: response.status, headers });
}

async function buyerHash(request) {
  const userId = request.headers.get("oai-authenticated-user-id");
  if (!userId || userId.length > 256) return null;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(userId));
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

const storefrontWorker = {
  async fetch(request, env) {
    const url = new URL(request.url);
    const subjectHash = await buyerHash(request);
    if (!subjectHash) return new Response(null, { status: 401, headers: HEADERS });
    if (request.method === "GET" && url.pathname === "/") {
      return new Response(html, { headers: { ...HEADERS, "Content-Type": "text/html; charset=utf-8" } });
    }
    const slug = url.searchParams.get("slug");
    const action = url.searchParams.get("action");
    const validSlug = /^staging-beta-[a-z-]+$/.test(slug ?? "");
    try {
      if (request.method === "GET" && ["/download", "/result"].includes(url.pathname) && validSlug) {
        const runId = url.searchParams.get("run");
        if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(runId ?? "")) {
          return new Response(null, { status: 404, headers: HEADERS });
        }
        return await file(request, env, subjectHash, slug, runId, url.pathname === "/download");
      }
      if (url.pathname !== "/stage-api") return new Response(null, { status: 404 });
      if (request.method === "GET" && (action === "list" || (action === "status" && validSlug))) {
        const result = await stage(env, subjectHash, action, slug);
        return Response.json(action === "list" ? result : { status: result.status, id: result.id }, { headers: HEADERS });
      }
      if (request.method === "POST" && action === "buy" && validSlug &&
          request.headers.get("Origin") === url.origin) {
        const result = await stage(env, subjectHash, action, slug);
        return Response.json({ status: result.status, id: result.id }, { headers: HEADERS });
      }
      return new Response(null, { status: 403 });
    } catch {
      return new Response("Staging API or Storage failed", { status: 502, headers: HEADERS });
    }
  },
};

import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import { createServer } from "node:http";
import { Readable } from "node:stream";

const bridge = process.env.TRENDS_BROWSER_CAPABILITY;
const codeHash = process.env.TRENDS_STAGING_CODE_SHA256;
const origin = process.env.RENDER_EXTERNAL_URL;
if (!/^[a-f0-9]{48}$/.test(bridge ?? "") || !/^[a-f0-9]{64}$/.test(codeHash ?? "") ||
    !/^https:\/\/[a-z0-9-]+\.onrender\.com$/.test(origin ?? "")) {
  throw new Error("Missing isolated staging configuration");
}
const cookieName = "__Host-trends-staging";
const sessionLifetime = 3600;
const headers = { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff" };
const login = `<!doctype html><html lang="ru"><meta charset="utf-8">
<title>Закрытая бета Мастерской</title><main><h1>Мастерская трендов</h1>
<form action="/login" method="post"><label>Код доступа
<input name="code" type="password" maxlength="64" required></label>
<button>Войти</button></form></main></html>`;
const mac = expiry => createHmac("sha256", bridge).update(`render-staging:${expiry}`).digest("hex");
const equal = (first, second) => first.length === second.length &&
  timingSafeEqual(Buffer.from(first), Buffer.from(second));

function hasSession(cookie) {
  const entry = cookie?.split(/;\s*/).find(value => value.startsWith(`${cookieName}=`));
  const value = entry?.slice(cookieName.length + 1);
  const match = /^(\d{10})\.([a-f0-9]{64})$/.exec(value ?? "");
  return match && Number(match[1]) > Date.now() / 1000 && equal(match[2], mac(match[1]));
}

createServer(async (req, res) => {
  try {
    const url = new URL(req.url, origin);
    if (url.origin !== origin) return res.writeHead(400, headers).end();
    if (req.method === "GET" && url.pathname === "/healthz") {
      return res.writeHead(200, headers).end("ok");
    }
    if (req.method === "POST" && url.pathname === "/login") {
      if (req.headers.origin !== origin) return res.writeHead(403, headers).end();
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > 1024) return res.writeHead(413, headers).end();
        chunks.push(chunk);
      }
      const code = new URLSearchParams(Buffer.concat(chunks).toString()).get("code") ?? "";
      const digest = createHash("sha256").update(code).digest("hex");
      if (!equal(digest, codeHash)) return res.writeHead(403, headers).end("Неверный код доступа");
      const expiry = Math.floor(Date.now() / 1000) + sessionLifetime;
      return res.writeHead(303, { ...headers, Location: "/",
        "Set-Cookie": `${cookieName}=${expiry}.${mac(expiry)}; Path=/; Max-Age=${sessionLifetime}; Secure; HttpOnly; SameSite=Strict` }).end();
    }
    if (req.method !== "GET") return res.writeHead(405, headers).end();
    if (!hasSession(req.headers.cookie)) {
      if (url.pathname !== "/") return res.writeHead(401, headers).end();
      return res.writeHead(401, { ...headers, "Content-Type": "text/html; charset=utf-8" }).end(login);
    }
    const requestHeaders = new Headers({ "oai-authenticated-user-id": "render-trends-test-buyer" });
    if (req.headers.range) requestHeaders.set("Range", req.headers.range);
    const result = await storefrontWorker.fetch(new Request(url, { headers: requestHeaders }), process.env);
    res.writeHead(result.status, Object.fromEntries(result.headers));
    if (result.body) Readable.fromWeb(result.body).on("error", () => res.destroy()).pipe(res);
    else res.end();
  } catch {
    if (res.headersSent) res.destroy();
    else res.writeHead(502, headers).end();
  }
}).listen(Number(process.env.PORT ?? 10000), "0.0.0.0");

