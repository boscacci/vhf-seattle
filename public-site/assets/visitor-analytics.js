const hosts = new Set(["seattleboatradio.com", "dev.seattleboatradio.com"]);
const pages = new Set([
  "/clips/", "/hall-of-fame/", "/search/", "/live/", "/ais/",
  "/analysis/", "/performance/", "/about/",
]);
const sdkPath = "/assets/vendor/aws-rum-web-slim-3.2.1.js";
const sdkIntegrity = "sha384-BBS6IJipgA//rn/0gpTmHFccuOjDCakYRn8l1OPdRU9KQC4IUqGTHlWVa91OE7/1";
const maxPendingEvents = 50;

export function createVisitorAnalytics(browser = window, dom = document) {
  let page = null;
  let opened = false;
  let started = false;
  const pending = [];
  let send = (command, value) => {
    if (pending.length < maxPendingEvents) pending.push({ c: command, p: value });
  };
  const disable = () => {
    send = () => {};
    pending.length = 0;
  };

  async function loadClient() {
    try {
      const response = await browser.fetch("/assets/rum-config.json", {
        cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(5000),
      });
      const { monitorId, sessionSampleRate } = response.ok ? await response.json() : {};
      if (typeof monitorId !== "string" || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(monitorId) ||
          typeof sessionSampleRate !== "number" || !(sessionSampleRate > 0 && sessionSampleRate <= 1)) {
        disable();
        return;
      }
      const client = {
        q: pending,
        n: "talkingboatsRum",
        i: monitorId,
        v: "1.0.0",
        r: "us-west-2",
        c: {
          alias: browser.location.hostname,
          allowCookies: false,
          disableAutoPageView: true,
          recordResourceUrl: false,
          signing: false,
          suppressSessionStartEvent: true,
          sessionEventLimit: 100,
          sessionSampleRate,
        },
      };
      browser.AwsRumClient = client;
      browser[client.n] = send;
      const script = dom.createElement("script");
      script.src = sdkPath;
      script.async = true;
      script.integrity = sdkIntegrity;
      script.onload = () => {
        send = (command, value) => browser[client.n](command, value);
      };
      script.onerror = disable;
      dom.head.append(script);
    } catch {
      disable();
    }
  }

  return {
    view(pageId) {
      if (browser.location.protocol !== "https:" || !hosts.has(browser.location.hostname)) return;
      if (!pages.has(pageId)) {
        page = null;
        return;
      }
      if (pageId === page) return;
      page = pageId;
      if (!started) {
        started = true;
        void loadClient();
      }
      send("recordPageView", page);
      if (!opened) {
        opened = true;
        send("recordEvent", { type: "site_open", data: {} });
      }
    },
    playback(kind) {
      if (page && (kind === "live" || kind === "recorded")) {
        send("recordEvent", { type: "playback_start", data: { kind } });
      }
    },
  };
}
