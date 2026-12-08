import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { gunzipSync } from "node:zlib";

const require = createRequire(resolve(process.env.TALKINGBOATS_BROWSER_DEPENDENCY_ROOT || ".", "package.json"));
const { chromium } = require("playwright");
const site = new URL(process.env.TALKINGBOATS_RUM_SMOKE_BASE_URL || "https://dev.seattleboatradio.com");
const dev = site.hostname === "dev.seattleboatradio.com";
const endpoint = "dataplane.rum.us-west-2.amazonaws.com";
const endpointIp = process.env.TALKINGBOATS_RUM_SMOKE_ENDPOINT_IP;
const args = endpointIp ? [`--host-resolver-rules=MAP ${endpoint} ${endpointIp}`] : [];
const browser = await chromium.launch({ args });
try {
  const context = await browser.newContext();
  const page = await context.newPage();
  const expected = ["site_open", "/clips/", "/search/", "/live/"];
  if (dev) {
    expected.push("recorded", "live");
    await page.route((url) => url.origin === site.origin &&
      ["/api/clips/audio", "/api/live/current.mp3"].includes(url.pathname), (route) =>
      route.fulfill({ contentType: "audio/wav", body: silentWav() }));
  }
  const seen = new Set();
  const accepted = page.waitForResponse((response) => {
    const request = response.request();
    if (new URL(request.url()).hostname !== endpoint || request.method() !== "POST") return false;
    assert.ok(response.ok(), `RUM returned HTTP ${response.status()}`);
    const body = request.postDataBuffer();
    const payload = JSON.parse(request.headers()["content-encoding"] === "gzip" ? gunzipSync(body) : body);
    assert.equal(payload.Alias, site.hostname);
    assert.ok(!JSON.stringify(payload).includes("visitor-analytics-smoke-marker"));
    for (const event of payload.RumEvents) {
      const details = JSON.parse(event.details);
      seen.add(details.pageId ?? details.kind ?? event.type);
    }
    return expected.every((entry) => seen.has(entry));
  }, { timeout: 45_000 });
  void accepted.catch(() => {});

  await page.goto(new URL("/clips/?q=visitor-analytics-smoke-marker", site).href, { waitUntil: "domcontentloaded" });
  if (dev) {
    await page.locator('#clips[aria-busy="false"] .clip-play-button').first().click({ timeout: 15_000 });
    await page.waitForFunction(() => document.querySelector("#clips audio")?.currentTime > 0, null, { timeout: 10_000 });
  }
  await page.locator("#tab-search").click();
  await page.locator("#tab-live").click();
  if (dev) {
    await page.locator(".live-advanced-channel-selector summary").click();
    await page.locator('#live-channel-picker button[data-channel="14"]').click();
    await page.locator("#play-live").click();
  }
  await accepted.catch((error) => {
    throw new Error(`RUM smoke collected ${JSON.stringify([...seen])} before failure`, { cause: error });
  });
  assert.equal((await context.cookies()).filter(({ name }) => name.startsWith("cwr_")).length, 0);
  console.log(JSON.stringify({ event: "visitor_analytics_smoke_passed", host: site.hostname, verified: expected }));
} finally {
  await browser.close();
}

function silentWav() {
  const dataBytes = 32_000;
  const wav = Buffer.alloc(44 + dataBytes);
  wav.write("RIFF", 0);
  wav.writeUInt32LE(wav.length - 8, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24);
  wav.writeUInt32LE(16000, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(dataBytes, 40);
  return wav;
}
