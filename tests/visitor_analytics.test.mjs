import assert from "node:assert/strict";
import { test } from "node:test";

import { createVisitorAnalytics } from "../public-site/assets/visitor-analytics.js";

const monitorId = "aabbccdd-1234-4567-9876-001122334455";

function setup(hostname, config = { monitorId, sessionSampleRate: 1 }) {
  const requests = [];
  const scripts = [];
  const browser = {
    location: { hostname, protocol: "https:" },
    fetch: async (...args) => {
      requests.push(args);
      return config ? { ok: true, json: async () => config } : { ok: false };
    },
  };
  const analytics = createVisitorAnalytics(browser, {
    createElement: () => ({}),
    head: { append: (script) => scripts.push(script) },
  });
  return { analytics, browser, requests, scripts };
}

function flush() {
  return new Promise((resolve) => setImmediate(resolve));
}

test("counts one open and distinct public tab views and sends bounded playback labels", async () => {
  const { analytics, browser, requests, scripts } = setup("dev.seattleboatradio.com");
  analytics.view("/clips/");
  analytics.view("/clips/");
  analytics.view("/search/");
  analytics.playback("recorded");
  analytics.view("/operator/?clip_id=private");
  analytics.playback("recorded");
  analytics.view("/search/");
  analytics.view("/live/");
  analytics.playback("live");
  await flush();
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0], "/assets/rum-config.json");
  assert.equal(requests[0][1].credentials, "omit");
  assert.equal(scripts.length, 1);
  assert.match(scripts[0].integrity, /^sha384-/);
  const rum = browser.AwsRumClient;
  assert.equal(rum.i, monitorId);
  assert.equal(rum.c.allowCookies, false);
  assert.equal(rum.c.disableAutoPageView, true);
  assert.equal(rum.c.alias, "dev.seattleboatradio.com");
  assert.deepEqual(rum.q, [
    { c: "recordPageView", p: "/clips/" },
    { c: "recordEvent", p: { type: "site_open", data: {} } },
    { c: "recordPageView", p: "/search/" },
    { c: "recordEvent", p: { type: "playback_start", data: { kind: "recorded" } } },
    { c: "recordPageView", p: "/search/" },
    { c: "recordPageView", p: "/live/" },
    { c: "recordEvent", p: { type: "playback_start", data: { kind: "live" } } },
  ]);
});

test("missing or invalid config and local opens leave analytics disabled", async () => {
  const local = setup("localhost");
  const disabled = setup("seattleboatradio.com", null);
  const invalid = setup("seattleboatradio.com", { monitorId, sessionSampleRate: 2 });
  for (const state of [local, disabled, invalid]) state.analytics.view("/clips/");
  await flush();
  assert.equal(local.requests.length, 0);
  for (const state of [local, disabled, invalid]) assert.deepEqual(state.scripts, []);
});

test("blocked client drops queued analytics and subsequent events safely", async () => {
  const { analytics, browser, scripts } = setup("seattleboatradio.com");
  analytics.view("/clips/");
  await flush();
  scripts[0].onerror();
  analytics.view("/search/");
  assert.deepEqual(browser.AwsRumClient.q, []);
});
