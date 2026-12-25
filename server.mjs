import { createServer } from "node:http";
import { Pool } from "pg";

const host = "aws-1-eu-west-3.pooler.supabase.com";
const password = process.env.WORKSHOP_CATALOG_DB_PASSWORD;
const pool = new Pool({
  host, port: 5432, database: "postgres",
  user: "workshop_catalog_render.hdvxbqublximmgbmmybl", password,
  ssl: { rejectUnauthorized: true },
  max: 2, connectionTimeoutMillis: 5000, statement_timeout: 5000,
});
const rates = { "480p": 1, "720p": 2, "1080p": 4 };
const slugs = new Set(["qa-wan3-osoat", "qa-wan3-panda"]);

if (!password || process.env.TREND_GENERATION_ENABLED !== "0") {
  throw new Error("Staging catalog requires a scoped database credential and explicit generation pause");
}

async function catalog() {
  const { rows } = await pool.query("SELECT * FROM workshop_catalog_qa.catalog ORDER BY slug");
  return rows.map((row) => {
    const rate = rates[row.resolution];
    const validRecipe = row.model_key === "wan3" && rate &&
      Number.isInteger(row.duration) && row.duration >= 2 && row.duration <= 30;
    const base = validRecipe ? Math.ceil(rate * row.duration) : null;
    return {
      id: row.id,
      slug: row.slug,
      title: row.title,
      current_version_id: row.current_version_id,
      price_tokens: base === null ? null : base + row.markup,
      available: Boolean(validRecipe && row.marketplace_enabled && row.enabled &&
        row.reference_exists && row.markup === 0),
      generation_enabled: false,
    };
  });
}

createServer(async (request, response) => {
  const send = (status, data) => {
    response.writeHead(status, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" });
    response.end(JSON.stringify(data));
  };
  if (request.method !== "GET") return send(405, { detail: "Read-only staging catalog" });
  const { pathname } = new URL(request.url, "http://localhost");
  if (pathname === "/health") return send(200, { ok: true, mode: "staging-catalog-read-only" });
  if (pathname === "/api/trends/config") return send(200, {
    marketplace_enabled: (await catalog().catch(() => [])).some((row) => row.available),
    generation_enabled: false, creation_enabled: false, rewards_enabled: false, payouts_enabled: false,
  });
  const slug = pathname.startsWith("/api/trends/") && pathname.slice("/api/trends/".length);
  if (pathname !== "/api/trends" && !slugs.has(slug)) return send(404, { detail: "Not Found" });
  try {
    const cards = await catalog();
    if (!slug) return send(200, { items: cards });
    const card = cards.find((item) => item.slug === slug);
    return card ? send(200, card) : send(404, { detail: "Not Found" });
  } catch {
    return send(503, { detail: "Staging catalog unavailable" });
  }
}).listen(Number(process.env.PORT || 10000), "0.0.0.0");
