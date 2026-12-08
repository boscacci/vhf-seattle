import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { gunzipSync } from "node:zlib";

const require = createRequire(resolve(process.env.TALKINGBOATS_BROWSER_DEPENDENCY_ROOT || ".", "package.json"));
const { chromium } = require("playwright");
const site = process.env.TALKINGBOATS_RUM_SMOKE_BASE_URL || "https://dev.seattleboatradio.com";
const endpoint = "dataplane.rum.us-west-2.amazonaws.com";
const endpointIp = process.env.TALKINGBOATS_RUM_SMOKE_ENDPOINT_IP;
const args = endpointIp ? [`--host-resolver-rules=MAP ${endpoint} ${endpointIp}`] : [];
const browser = await chromium.launch({ args });
try {
  const context = await browser.newContext();
  const page = await context.newPage();
  const expected = new Set(["site_open", "/clips/", "/search/", "/live/", "recorded", "live"]);
  const seen = new Set();
  const accepted = page.waitForResponse((response) => {
    const request = response.request();
    if (new URL(request.url()).hostname !== endpoint || request.method() !== "POST") return false;
    assert.ok(response.ok(), `RUM returned HTTP ${response.status()}`);
    const body = request.postDataBuffer();
    const payload = JSON.parse(request.headers()["content-encoding"] === "gzip" ? gunzipSync(body) : body);
    assert.equal(payload.alias || payload.Alias, new URL(site).hostname);
    assert.ok(!JSON.stringify(payload).includes("visitor-analytics-smoke-marker"));
    for (const event of payload.RumEvents ?? payload.rumEvents) {
      const details = JSON.parse(event.details);
      seen.add(details.pageId ?? details.kind ?? event.type);
    }
    return [...expected].every((entry) => seen.has(entry));
  }, { timeout: 45_000 });
  void accepted.catch(() => {});

  await page.goto(`${site}/clips/?q=visitor-analytics-smoke-marker`, { waitUntil: "domcontentloaded" });
  const recorded = page.locator("#clips .clip-play-button").first();
  await recorded.click({ timeout: 15_000 });
  await page.locator("#tab-search").click();
  await page.locator("#tab-live").click();
  await page.locator("#play-live").click();
  await accepted;
  assert.equal((await context.cookies()).filter(({ name }) => name.startsWith("cwr_")).length, 0);
  console.log(JSON.stringify({ event: "visitor_analytics_smoke_passed", host: new URL(site).hostname, verified: [...expected] }));
} finally {
  await browser.close();
}
