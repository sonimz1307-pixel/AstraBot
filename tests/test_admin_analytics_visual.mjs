import { chromium } from "playwright";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";

const browser = await chromium.launch({ headless: true });
const out = resolve("test-results/admin-analytics");
await mkdir(out, { recursive: true });
const pageHtml = await readFile(resolve("admin_analytics.html"), "utf8");
const fixtures = {
  tbank_receipts: [{ day_msk: "2026-12-01", gross_receipts_rub: "1234.56", payment_count: 7, distinct_customers: 6 }],
  revenue: [{ day_msk: "2026-12-01", recorded_rub: 12500, estimated_rub: 800 }],
  cash_refunds: [{ day_msk: "2026-12-01", cash_refunds_rub: 500 }],
  provider_estimates: [{ day_msk: "2026-12-01", model: "Seedance", estimated_provider_usd: 12.5 }],
  paid_generations: [
    { day_msk: "2026-12-01", model: "Seedance", charge_events: 8, tokens_charged: 20 },
    { day_msk: "2026-12-01", model: "Seedance 2.5", charge_events: 6, tokens_charged: 30 },
  ],
  payment_reconciliation: [{ day_msk: "2026-12-01", unique_payment_keys: 3, priced_payment_keys: 3, duplicate_rows: 1, conflicting_amount_keys: 0, unresolved_amount_keys: 0, deduplicated_recorded_rub: 12500 }],
  token_refunds: [{ day_msk: "2026-12-01", refund_entries: 2, refunded_tokens: 40 }],
  provider_evidence: [{ day_msk: "2026-12-01", provider: "kie", model: "Seedance 2.5", status: "success", task_count: 7 }],
  provider_usage: [
    { day_msk: "2026-12-01", provider: "kie", model: "veo3_lite", resolution: "1080p", usage_unit: "kie_credit", task_count: 7, total_usage: 245, distinct_customers: 6 },
    { day_msk: "2026-12-02", provider: "kie", model: "veo3_lite", resolution: "720p", usage_unit: "kie_credit", task_count: 3, total_usage: 90, distinct_customers: 3 },
    { day_msk: "2026-12-02", provider: "kie", model: "bytedance/seedance-2-5", resolution: "1080p", usage_unit: "kie_credit", task_count: 2, total_usage: 150, distinct_customers: 2 },
  ],
};

try {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });
  await desktop.route("**/admin_analytics.html", route => route.fulfill({ status: 200, contentType: "text/html", body: pageHtml }));
  await desktop.route("**/api/admin/analytics/metrics**", async route => {
    const metric = new URL(route.request().url()).searchParams.get("metric");
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ metric, data: fixtures[metric] ?? [] }),
    });
  });
  await desktop.goto("http://127.0.0.1:4173/admin_analytics.html");
  await desktop.waitForFunction(() => document.querySelector("#status")?.textContent.includes("9 из 9"));
  if ((await desktop.locator("#gross-receipts").textContent()).replace(/[^0-9,₽]/g, "") !== "13734,56₽") throw new Error("Combined recorded gross receipts did not reconcile to the T-Bank and deduplicated YooKassa fixtures");
  fixtures.payment_reconciliation[0].unresolved_amount_keys = 1;
  await desktop.locator("#refresh").click();
  await desktop.waitForFunction(() => document.querySelector("#gross-receipts")?.textContent === "Нет полного итога");
  fixtures.payment_reconciliation[0].unresolved_amount_keys = 0;
  await desktop.locator("#refresh").click();
  await desktop.waitForFunction(() => (document.querySelector("#gross-receipts")?.textContent || "").includes("13"));
  if (await desktop.locator("#net-profit").textContent() !== "Нет данных") throw new Error("Unverified net profit must remain unavailable");
  if (await desktop.locator("#profit-margin").textContent() !== "Нет данных") throw new Error("Unverified profit margin must remain unavailable");
  if ((await desktop.locator("[data-status=\"evidence-required\"]").count()) < 3) throw new Error("Financial evidence-required states are not visible");
  const desktopDetails = await desktop.locator("#details").innerText();
  if (!desktopDetails.includes("Сверка платежей") || !desktopDetails.includes("Возвраты токенов") || !desktopDetails.includes("Сохранённые доказательства заданий")) {
    throw new Error("Payment reconciliation or token refund details did not render");
  }
  if ((await desktop.locator("#revenue").textContent()).replace(/[^0-9,₽]/g, "") !== "12500,00₽") {
    throw new Error("Recorded revenue fixture did not render");
  }
  if ((await desktop.locator("#tbank-receipts").textContent()).replace(/[^0-9,₽]/g, "") !== "1234,56₽") {
    throw new Error("T-Bank gross receipts did not render independently");
  }
  const revenueBar = desktop.locator("#revenue-chart .bar").first();
  if (!(await revenueBar.getAttribute("title"))?.includes("2026-12-01")) {
    throw new Error("Revenue chart tooltip does not expose the source period date");
  }
  if (!(await revenueBar.locator("small").textContent()).includes("12-01")) {
    throw new Error("Revenue chart label does not display the source period date");
  }
  const modelUsage = await desktop.locator("#model-usage").innerText();
  if (!modelUsage.includes("Seedance") || !modelUsage.includes("Seedance 2.5")) {
    throw new Error("Seedance model variants did not render separately");
  }
  if (!(await desktop.locator("#costs").textContent()).includes("$")) {
    throw new Error("Provider estimate is not formatted as USD");
  }
  if (!(await desktop.locator("#provider-credits").textContent()).includes("485")) {
    throw new Error("Provider-reported KIE credits did not render separately from money");
  }
  if ((await desktop.locator("#kie-cost-rub").textContent()).replace(/[^0-9,₽]/g, "") !== "204,37₽") {
    throw new Error("KIE purchase-price cost did not render from saved usage");
  }
  const kieModelCosts = await desktop.locator("#kie-model-costs").innerText();
  if (!kieModelCosts.includes("veo3_lite") || !kieModelCosts.includes("bytedance/seedance-2-5")) {
    throw new Error("KIE cost table did not aggregate usage by model");
  }
  fixtures.provider_usage[0].total_usage = null;
  await desktop.locator("#refresh").click();
  await desktop.waitForFunction(() => document.querySelector("#kie-cost-rub")?.textContent === "Нет полного расчёта");
  fixtures.provider_usage[0].total_usage = 245;
  await desktop.locator("#refresh").click();
  await desktop.waitForFunction(() => (document.querySelector("#kie-cost-rub")?.textContent || "").includes("204"));
  if (!(await desktop.locator("#provider-usage").innerText()).includes("kie_credit")) {
    throw new Error("Provider usage detail table did not render");
  }
  await desktop.screenshot({ path: resolve(out, "admin-analytics-dark-desktop.png"), fullPage: true });

  await desktop.locator("#theme").click();
  if (await desktop.locator("html").getAttribute("data-theme") !== "light") {
    throw new Error("Light theme switch failed");
  }
  await desktop.screenshot({ path: resolve(out, "admin-analytics-light-desktop.png"), fullPage: true });

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 1 });
  await mobile.route("**/admin_analytics.html", route => route.fulfill({ status: 200, contentType: "text/html", body: pageHtml }));
  await mobile.route("**/api/admin/analytics/metrics**", async route => {
    const metric = new URL(route.request().url()).searchParams.get("metric");
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ metric, data: fixtures[metric] ?? [] }),
    });
  });
  await mobile.goto("http://127.0.0.1:4173/admin_analytics.html");
  await mobile.waitForFunction(() => document.querySelector("#details")?.textContent.includes("task_count"));
  if (await mobile.locator("#net-profit").textContent() !== "Нет данных" || await mobile.locator("#profit-margin").textContent() !== "Нет данных") throw new Error("Mobile view must not imply unverified profitability");
  const mobileDetails = await mobile.locator("#details").innerText();
  if (!mobileDetails.includes("Сверка платежей") || !mobileDetails.includes("Возвраты токенов") || !mobileDetails.includes("Сохранённые доказательства заданий")) {
    throw new Error("Mobile payment reconciliation or token refund details did not render");
  }
  const overflow = await mobile.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  if (overflow) throw new Error("Mobile dashboard has horizontal page overflow");
  await mobile.screenshot({ path: resolve(out, "admin-analytics-dark-mobile.png"), fullPage: true });
  console.log("Admin analytics visual checks passed: desktop dark/light, mobile, currency and fixture data.");
} finally {
  await browser.close();
}
