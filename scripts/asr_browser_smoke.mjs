import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import { verifyBackgroundRadio } from "./background_radio_browser_smoke.mjs";
const { chromium } = createRequire(path.join(process.env.TALKINGBOATS_BROWSER_DEPENDENCY_ROOT || process.cwd(), "package.json"))("playwright");

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const base = process.env.TALKINGBOATS_ASR_SMOKE_BASE_URL || "https://dev.seattleboatradio.com";
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext();
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
try {
  const channelsResponse = await page.request.get(`${base}/api/live/channels`);
  assert.equal(channelsResponse.status(), 200);
  const channelRows = (await channelsResponse.json()).channels;
  const channels = channelRows.map((row) => row.channel);
  const recorded = ["14", "13", "16", "66A", "78A", "71", "22A", "77", "65A", "09", "67", "69", "72"];
  assert.deepEqual(channelRows.filter(row => row.recorded).map(row => row.channel).sort(), [...recorded].sort());
  assert(channels.includes("14") && channels.includes("13") && channels.includes("16"));
  assert(!channels.includes("74"));
  assert.equal(channels.length, 18);
  const forbidden = await page.request.get(`${base}/api/clips/recent?channels=74&quality=all&include_playback_url=false`);
  assert.deepEqual((await forbidden.json()).clips, []);
  const analysisResponse = await page.request.get(`${base}/api/analysis/lexical`);
  const analysis = await analysisResponse.json();
  assert.equal(analysis.status, "ok");
  assert(analysis.source_clip_count > 0, "Analysis must retain usable transcripts");
  assert(!Object.hasOwn(analysis.channels, "74"));
  assert.equal(analysis.topics.clustering.minimum_target, 8);
  if (analysis.topics.clustering.minimum_applicable) {
    assert(analysis.topics.items.filter(topic => topic.id !== -1).length >= 8,
      "A diverse dev corpus must not collapse below eight topics");
  }
  await page.goto(`${base}/analysis/`, { waitUntil: "domcontentloaded" });
  await page.locator("#panel-language").waitFor({ state: "visible" });
  assert(!(await page.locator("#panel-language").innerText()).includes("No analysis cache yet"));
  await page.goto(`${base}/performance/`, { waitUntil: "domcontentloaded" });
  assert(!(await page.locator("#panel-performance").innerText()).includes("Most used filesystem"));
  const panel = page.locator(".asr-experiments");
  await panel.getByRole("button", { name: "Refresh experiments" }).click();
  await panel.getByRole("status").filter({ hasText: "Reviewed audio:" }).waitFor();
  await page.locator('svg[aria-label="Transcription backlog time series"]').waitFor();
  assert(await panel.getByRole("button", { name: "Train and compare Turbo" }).isDisabled());
  // Regression: desktop charts must not scale a tiny SVG and its labels to page width.
  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    const queueChart = page.locator('svg[aria-label="Transcription backlog time series"]');
    await page.waitForFunction(() => {
      const svg = document.querySelector('svg[aria-label="Transcription backlog time series"]');
      return Math.abs(svg.viewBox.baseVal.width - svg.getBoundingClientRect().width) < 2;
    }, null, { timeout: 5000 });
    const geometry = await queueChart.evaluate(svg => ({
      height: svg.getBoundingClientRect().height,
      labelHeight: svg.querySelector('.performance-chart-axis').getBoundingClientRect().height,
      overflow: document.documentElement.scrollWidth > window.innerWidth,
    }));
    assert(geometry.height <= 221, `Chart must stay compact: ${JSON.stringify(geometry)}`);
    assert(geometry.labelHeight <= 20, `Labels must retain normal size: ${JSON.stringify(geometry)}`);
    assert(!geometry.overflow, 'Performance charts must not overflow mobile width');
  }

  // Additional Pi channels activate only at the approved shared production cutover.
  // Isolate their browser streams while still reading the existing six real feeds.
  const addedChannels = channels.filter(channel => !["14", "13", "16", "66A", "78A", "71"].includes(channel));
  const silence = execFileSync(process.env.TALKINGBOATS_ASR_SMOKE_FFMPEG || "ffmpeg", ["-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "2", "-f", "mp3", "pipe:1"]);
  for (const channel of addedChannels) {
    const row = channelRows.find(row => row.channel === channel);
    await page.route(`**/api/live/${channel}/current.mp3*`, route => route.fulfill({ body: silence, contentType: "audio/mpeg" }));
    await page.route(`**/api/live/${channel}/status*`, route => route.fulfill({ json: {
      channel, activeChannelId: `vhf_${channel.toLowerCase()}`, label: row.label,
      frequencyMhz: row.frequencyMhz, streamDelaySeconds: { minimum: 2, maximum: 10 },
    } }));
  }
  await Promise.all(channels.map(async (channel) => {
    const status = await page.evaluate(async channel => (await fetch(`/api/live/${channel}/status`)).status, channel);
    assert.equal(status, 200);
    const live = await page.evaluate(async (channelNumber) => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 10000);
      try {
        const response = await fetch(`/api/live/${channelNumber}/current.mp3`, { signal: controller.signal });
        const reader = response.body.getReader();
        const first = await reader.read();
        await reader.cancel();
        return { status: response.status, bytes: first.value?.length || 0 };
      } finally { clearTimeout(timer); controller.abort(); }
    }, channel);
    assert.equal(live.status, 200);
    assert(live.bytes > 0, `Live feed ${channel} must deliver audio`);
  }));
  await page.goto(`${base}/live/`, { waitUntil: "domcontentloaded" });
  await page.locator(".live-advanced-channel-selector > summary").click();
  await page.waitForFunction(() => document.querySelectorAll("#live-channel-picker .live-channel-option").length === 18);
  assert.equal(await page.locator("#live-channel-picker .live-channel-option", { hasText: "Live only" }).count(), 0);
  await page.locator('#live-channel-picker [data-channel="06"]').click();
  await page.locator("#live-last-communication", { hasText: "Live stream" }).waitFor();
  const fixtureAudioResponse = page.waitForResponse(response => response.url().includes("/api/live/06/current.mp3") && response.status() === 200);
  await page.locator("#play-live").click();
  await fixtureAudioResponse;
  await page.locator("#play-live").click();
  let queuedChannels = [];
  let excludedChannels = [];
  await page.route("**/api/clips/recent?*", route => {
    const params = new URL(route.request().url()).searchParams;
    queuedChannels = params.getAll("channels");
    excludedChannels = params.getAll("exclude_channels");
    return route.fulfill({ json: { clips: [], next_cursor: null, clip_count: 0, counts_deferred: true } });
  });
  await page.locator("#live-primary-channel-picker").getByRole("button", { name: "All channels" }).click();
  await page.waitForFunction(() => document.querySelector('#live-last-communication')?.textContent?.startsWith("Queue:"));
  await page.locator("#play-live").click();
  await page.waitForTimeout(300);
  assert.deepEqual([...queuedChannels].sort(), [...recorded].sort());
  for (const [name, expected, excluded] of [
    ["All but traffic", recorded, ["05A", "14"]],
    ["Coast Guard / emergency", ["16", "22A"], []],
  ]) {
    const request = page.waitForRequest(req => req.url().includes("/api/clips/recent?"));
    await page.locator("#live-primary-channel-picker").getByRole("button", { name, exact: true }).click();
    await request;
    await page.waitForTimeout(100);
    assert.deepEqual([...queuedChannels].sort(), [...expected].sort());
    assert.deepEqual([...excludedChannels].sort(), [...excluded].sort());
    assert.equal(await page.locator("#live-channel").textContent(), name);
  }
  for (const viewport of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(viewport);
    assert.equal(await page.locator("#live-primary-channel-picker button").count(), 3);
    assert.equal(await page.locator(".live-channel-group-heading").count(), 5);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    assert(!(await page.locator(".live-channel-selector").innerText()).match(/recorded|live only/i));
  }
  await page.unroute("**/api/clips/recent?*");
  await page.goto(`${base}/performance/`, { waitUntil: "domcontentloaded" });
  const actualPerformance = await (await page.request.get(`${base}/api/live/performance`)).json();
  await page.route("**/api/live/performance", async route => route.fulfill({ json: {
    ...actualPerformance, transcriptionBacklog: { status: "ok", queued_clips: 800,
      oldest_age_seconds: 3600, history: [1000, 1500, 800, null].map((queuedClips, index) => ({
        generatedAt: new Date(Date.now() - (3 - index) * 300000).toISOString(), queuedClips,
      })) },
  } }));
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.locator(".transcription-backlog", { hasText: "800 clips" }).waitFor();
  assert.equal(await page.locator(".transcription-backlog .performance-chart-value").innerText(), "800 clips");
  await page.locator(".transcription-backlog .performance-chart-caption", { hasText: "Latest measurement" }).waitFor();
  assert.equal(await page.locator('svg[aria-label="Transcription backlog time series"]').getAttribute("data-max-value"), "1500");
  assert.equal(await page.locator(".transcription-backlog .performance-chart").count(), 1);
  await page.goto(`${base}/about/`, { waitUntil: "domcontentloaded" });
  await page.locator("#panel-about", { hasText: "DockTalk node" }).waitFor();
  await page.locator("#panel-about", { hasText: "maintainers, contributors, and receiver operators" }).waitFor();
  await page.goto(`${base}/performance/`, { waitUntil: "domcontentloaded" });
  // Isolated experiment controls and archived range audio; no actual job or label is created.
  const actualStatus = await (await page.request.get(`${base}/api/asr-feedback/status`)).json();
  const experimentId = "f".repeat(32);
  const exampleId = "e".repeat(64);
  let experiment = null;
  const wav = Buffer.alloc(44 + 48000);
  wav.write("RIFF", 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(16000, 28); wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(48000, 40);
  for (let n = 0; n < 24000; n++) wav.writeInt16LE(Math.round(500 * Math.sin(n * Math.PI / 20)), 44 + n * 2);
  await page.route("**/api/asr-feedback/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.endsWith("/audio")) {
      const range = /^bytes=(\d+)-(\d*)$/.exec(request.headers().range || "");
      const start = range ? Number(range[1]) : 0;
      const end = range?.[2] ? Math.min(Number(range[2]), wav.length - 1) : wav.length - 1;
      return route.fulfill({ body: wav.subarray(start, end + 1), status: range ? 206 : 200,
        contentType: "audio/wav", headers: { "Accept-Ranges": "bytes",
          ...(range ? { "Content-Range": `bytes ${start}-${end}/${wav.length}` } : {}) } });
    }
    if (url.pathname.endsWith("/status")) return route.fulfill({ json: {
      ...actualStatus, ready: true, runs: experiment ? [experiment] : [],
    } });
    if (url.pathname.endsWith("/cancel")) experiment = { ...experiment, status: "cancelled", reason: "Cancelled fixture" };
    else if (request.method() === "POST") experiment = { id: experimentId, status: "queued", eligible: false };
    return route.fulfill({ json: experiment });
  });
  await panel.getByRole("button", { name: "Refresh experiments" }).click();
  await panel.getByRole("button", { name: "Train and compare Turbo" }).click();
  await panel.locator("h3", { hasText: "queued" }).waitFor();
  await panel.getByRole("button", { name: "Cancel experiment" }).click();
  await panel.locator("h3", { hasText: "cancelled" }).waitFor();
  const metric = { entity_errors: 1, entity_mentions: 50, invented_names: 0, wer: 0.1,
    word_errors: 1, real_time_factor: 2, examples: [] };
  experiment = { id: experimentId, status: "completed", eligible: false, metrics: {
    turbo: metric, turbo_with_hints: metric, candidate_with_hints: { ...metric, examples: [{
      id: exampleId, reference: "Osprey northbound", prediction: "Osprey northbound",
      audio_start_seconds: 1, audio_end_seconds: 2,
    }] },
  } };
  await panel.getByRole("button", { name: "Refresh experiments" }).click();
  const reviewedAudio = panel.locator('audio[aria-label="Reviewed range audio"]');
  await reviewedAudio.waitFor({ state: "attached" });
  await reviewedAudio.evaluate((audio) => { audio.load(); });
  await page.waitForFunction(() => document.querySelector('audio[aria-label="Reviewed range audio"]')?.readyState > 0);
  await reviewedAudio.evaluate((audio) => audio.play());
  await page.waitForFunction(() => {
    const audio = document.querySelector('audio[aria-label="Reviewed range audio"]');
    return audio && !audio.seeking && audio.currentTime >= 1 && audio.currentTime <= 2.1;
  });
  await page.waitForFunction(() => {
    const audio = document.querySelector('audio[aria-label="Reviewed range audio"]');
    return audio?.paused && audio.currentTime >= 1.95 && audio.currentTime <= 2.1;
  });
  // Isolated editor fixture: no write touches the shared production corpus.
  const fixture = { channel: "14", started_at: "2026-10-05T12:00:00Z", ended_at: "2026-10-05T12:00:05Z",
    duration_seconds: 5, transcript: "Tug spray northbound", original: "Tug spray northbound", revision: 0, production_overlay_active: true };
  await page.route("**/api/clips/recent?**", async (route) => route.fulfill({ json: {
    clips: [{ ...fixture, correction_revision: fixture.revision }], clip_count: 1, analyzed_clip_count: 1,
    channel_labels: { "14": "VTS / Seattle Traffic" }, next_cursor: null, counts_deferred: true,
  } }));
  await page.route("**/api/clips/corrections**", async (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      assert.equal(body.expected_revision, fixture.revision);
      fixture.revision += 1;
      fixture.text = body.reverted ? fixture.original : body.text;
      fixture.transcript = fixture.text;
      fixture.reverted = body.reverted;
    }
    await route.fulfill({ json: { ...fixture, text: fixture.text || fixture.transcript } });
  });
  await page.goto(`${base}/clips/`, { waitUntil: "domcontentloaded" });
  const card = page.locator(".clip-card").first();
  await card.locator("summary", { hasText: "Correct transcript" }).click();
  await card.getByRole("textbox", { name: "Corrected transcript", exact: true }).fill("Tug Osprey northbound");
  await card.getByRole("button", { name: "Save correction" }).click();
  await card.getByRole("status").filter({ hasText: "Saved on dev and production" }).waitFor();
  assert.equal(await card.locator("blockquote").textContent(), "Tug Osprey northbound");
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.locator(".clip-card blockquote", { hasText: "Tug Osprey northbound" }).first().waitFor();
  await page.route("**/api/clips/search?**", async (route) => route.fulfill({ json: {
    query: "Osprey", recency: "7d", results: [{ ...fixture, score: 1 }],
  } }));
  await page.goto(`${base}/search/`, { waitUntil: "domcontentloaded" });
  await page.getByLabel("Search transcript meaning").fill("Osprey");
  await page.getByRole("button", { name: "Search clips", exact: true }).click();
  await page.locator("#clip-search-results blockquote", { hasText: "Tug Osprey northbound" }).waitFor();
  await page.goto(`${base}/clips/`, { waitUntil: "domcontentloaded" });
  await page.locator(".clip-card").first().locator("summary", { hasText: "Correct transcript" }).click();
  await page.locator(".clip-card").first().getByRole("button", { name: "Restore original" }).click();
  await page.getByRole("status").filter({ hasText: "Original restored" }).waitFor();
  assert.equal(await page.locator(".clip-card blockquote").first().textContent(), fixture.original);
  // Exercise the newly packaged browser shell with a public hostname and the same isolated overlay.
  const publicContext = await browser.newContext();
  const publicPage = await publicContext.newPage();
  await publicPage.route("https://seattleboatradio.com/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/" || url.pathname === "/clips/" || url.pathname === "/live/") {
      return route.fulfill({ contentType: "text/html", body: await fs.readFile(path.join(root, "public-site/index.html"), "utf8") });
    }
    if (["/assets/app.js", "/assets/visitor-analytics.js", "/assets/styles.css"].includes(url.pathname)) {
      return route.fulfill({ contentType: url.pathname.endsWith(".js") ? "text/javascript" : "text/css", body: await fs.readFile(path.join(root, "public-site", url.pathname.slice(1)), "utf8") });
    }
    if (url.pathname === "/api/live/channels") return route.fulfill({ json: {
      channels: channelRows, defaultChannel: "14",
    } });
    if (url.pathname === "/api/clips/recent") return route.fulfill({ json: {
      clips: [{ ...fixture, transcript: "Tug Osprey northbound" }], next_cursor: null,
      clip_count: 1, channel_labels: { "14": "VTS / Seattle Traffic" }, counts_deferred: true,
    } });
    return route.fulfill({ status: 404, json: { detail: "isolated public fixture" } });
  });
  await publicPage.goto("https://seattleboatradio.com/clips/", { waitUntil: "domcontentloaded" });
  await publicPage.locator(".clip-card blockquote", { hasText: "Tug Osprey northbound" }).waitFor();
  assert.equal(await publicPage.locator(".correction-editor").count(), 0);
  assert.equal(await publicPage.locator(".asr-experiments").count(), 0);
  await publicPage.getByRole("tab", { name: "Listen live", exact: true }).click();
  await publicPage.locator(".live-advanced-channel-selector > summary").click();
  await publicPage.waitForFunction(() => document.querySelectorAll("#live-channel-picker .live-channel-option").length === 18);
  assert.equal(await publicPage.locator("#live-channel-picker .live-channel-option", { hasText: "Live only" }).count(), 0);
  assert.equal(await publicPage.locator(".asr-experiments").count(), 0);
  assert.equal(await publicPage.locator(".correction-editor").count(), 0);
  assert.deepEqual(errors, []);
  await publicContext.close();
  await verifyBackgroundRadio(browser, base, path.join(root, "outputs/asr-smoke/background-radio"));
  console.log("event=asr_dev_playwright_passed real_dev_reads=true isolated_editor_and_public_overlay=true");
} catch (error) {
  const directory = path.join(root, "outputs/asr-smoke");
  await fs.mkdir(directory, { recursive: true });
  await page.screenshot({ path: path.join(directory, "failure.png"), fullPage: true });
  throw error;
} finally {
  await context.close();
  await browser.close();
}
