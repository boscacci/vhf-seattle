# Performance Monitoring

## Website traffic

Open [CloudWatch RUM in US West (Oregon)](https://us-west-2.console.aws.amazon.com/cloudwatch/home?region=us-west-2#rum:home)
and choose `talkingboats-visitor-analytics-dev` or `talkingboats-visitor-analytics-prod`.
Use **Pages** for page views and **Events** for the `site_open` and `playback_start`
events. Playback events carry a `kind` of `live` or `recorded`. A site open counts
one browser document load, including reloads. Analytics uses no cookies or
persistent browser IDs. CloudWatch retains the events for 30 days. Browsers that
block the RUM endpoint may be absent from the totals. The CloudFront console
still has the aggregate request and referrer reports.

The dev [Performance tab](https://dev.seattleboatradio.com/performance/) shows
production page views for today and the last seven UTC dates, including today.
Counts describe recorded page views and can include multiple views by the same
person. The tailnet proxy reads the production monitor's aggregate
`AWS/RUM PageViewCount` metric and caches it for five minutes. CloudWatch
ingestion can delay recent counts. If a refresh fails, the panel labels the
last available snapshot or shows an unavailable state before the first success.
On the Optiplex, look for `event=visitor_stats_refresh_failed` in the dev live
proxy journal and check access to CloudWatch `GetMetricStatistics`.

The browser sends public route names and playback categories. The AWS SDK also
supplies browser and device metadata. Full URLs, query text, clip IDs, and
audio are excluded. Error, HTTP, resource, and replay capture are disabled.
The pinned AWS RUM slim client is served with an integrity hash. Its original
license and notice accompany it under `public-site/assets/vendor/`.

On the Optiplex, run `scripts/release_visitor_analytics.sh dev` from the clean,
reviewed default-branch commit. It deploys the dedicated CloudFormation stack,
activates the immutable site artifact on dev, and verifies accepted RUM events
with Chromium. Playback checks use an audio fixture in the smoke browser.
When resolving the intake hostname through a DNS blocklist,
the analytics, search and live SLO probes accept a verified AWS intake IPv4 address via
`TALKINGBOATS_RUM_SMOKE_ENDPOINT_IP` for the test browser only.

After a human checks dev, use an annotated release tag and the existing one-approval
record fields documented below. Run
`scripts/release_visitor_analytics.sh prod <tag> <approval.json>` from a clean
default-branch checkout to promote the same tested site artifact. Dev and prod
resolve their own monitor IDs at deployment. The monitor policy permits only
event writes with the environment's alias. Treat event volumes as observational
data because the browser alias is public. To disable collection, remove the
production `assets/rum-config.json` and invalidate that path in CloudFront.
Dev serves the monitor configuration independently of the static shell. To
disable dev collection, remove `~/.local/state/talkingboats/visitor-analytics-dev.json`.

## System health and AWS usage

The public and dev apps expose a **Performance** tab. It reads the sanitized
`/api/live/performance` host telemetry and the daily `/operations.json` AWS
snapshot. The public live-radio player remains hidden; Icecast and receiver
services continue running for capture and private diagnostics.

The payload is public-safe by design. It includes Ubuntu micro-computer
live-proxy telemetry and Raspberry Pi edge-radio telemetry, but it does not include LAN addresses,
tailnet hostnames, service names, process lists, environment variables, private
stream URLs, command lines, logs, tokens, cookies, or local filesystem paths.

The daily operations snapshot adds seven complete UTC days of Lambda
invocations and DynamoDB consumed read/write capacity, month-to-date AWS spend
against the $35 budget, and materialized clip/transcription totals. Spending uses
the same `BillingProject=talkingboats` cost-allocation filter as the AWS monthly
budget and includes both dev and prod resources, excluding other account projects.
The hourly publisher reuses the cached snapshot for 24 hours, limiting Cost Explorer API
queries while keeping the public page current enough for budget monitoring.
Snapshots identify their budget scope as `project`. Old account-wide caches and
previous-month caches are refreshed even within that daily cache window. If AWS
is unavailable, only a same-month project snapshot can be reused; incompatible
cached totals are never published as project spending.

Budget-only releases use `scripts/release_operations_snapshot.sh dev` from a clean,
reviewed default-branch commit. This builds one immutable Git artifact, collects
real production-backed metrics, and isolates the candidate generated assets on
dev without changing production. Desktop/mobile Playwright checks verify that
the displayed dollars, budget percentage, and $35 limit match the project snapshot.
Failures retain screenshots and traces in the private release directory.

After a human checks the dev Performance page, select the exact tested commit with
an annotated patch tag and record one approval containing `release_tag`, `commit`,
`artifact_sha256`, `environment: "prod"`, `approval_kind: "human"`, `approved_by`,
`approved_at` with timezone, and `dev_manually_smoke_tested: true`. Run
`scripts/release_operations_snapshot.sh prod <tag> <approval.json>` to promote that
same artifact and snapshot. The scoped release updates only the hourly exporter,
its cache, and `operations.json`, then checks the public budget card with Playwright.
It preserves the audio, analysis, and app shell, serializes with the regular export
lock, and restores prior files on failure. Successful production promotion removes
the temporary dev data override so dev resumes following the shared live export.

An approved rollback uses the previous release tag and artifact through the same
one-approval procedure. Keep candidate artifacts, smoke records, prior files, and
approval records under the established private release directories; do not commit
them or runtime configuration to Git.

The browser refreshes the Performance tab every 10 seconds while it is open, and
the tab's Refresh button forces a new snapshot. The proxy also samples telemetry
server-side every 5 seconds, so the chart history is available even if nobody has
kept the browser open. It keeps the last 6 hours at high granularity in memory
and persists one sample per minute to a local SQLite database for the last 24
hours. The tab can render the same host charts over 30 minutes, 6 hours, or 24
hours.

Each host snapshot includes CPU utilization, 1-minute load average, system
memory, filesystem capacity, and thermals. The Pi snapshot includes the
Raspberry Pi throttling flag when `vcgencmd` is available. The Ubuntu
micro-computer combines five distinct Linux sensor groups when available:
processor package, hottest CPU core, chipset, chassis/ACPI, and NVMe storage.
It reads both `/sys/class/thermal` and `/sys/class/hwmon`, deduplicates overlapping
sources, and keeps the hottest value within each group. Missing groups produce
an explicit `partial` result instead of being treated as cool readings. Disk
reads collapse duplicate mounts on the same filesystem.

The headline thermal pressure is the equal-weighted mean of each group’s
temperature divided by that component’s `High` threshold. Equal group weights
prevent a many-core CPU from dominating the chassis and storage readings. This
combined percentage is context, not an alert threshold: the overall thermal
status is always the worst individual sensor status, so a cold chassis or an
externally cooled sensor cannot hide a hot processor. The historical chart
continues to show the hottest sensor reading for the same reason.

The default SQLite file is `data/performance_telemetry.sqlite3` under the proxy
checkout. Override it with `TALKINGBOATS_PROXY_PERFORMANCE_HISTORY_DB_PATH` if a
systemd unit needs a different writable path. The sampling and retention knobs
are:

| Environment variable | Default |
| --- | --- |
| `TALKINGBOATS_PROXY_PERFORMANCE_SAMPLE_INTERVAL_SECONDS` | `5` |
| `TALKINGBOATS_PROXY_PERFORMANCE_MEMORY_HISTORY_SECONDS` | `21600` |
| `TALKINGBOATS_PROXY_PERFORMANCE_PERSIST_INTERVAL_SECONDS` | `60` |
| `TALKINGBOATS_PROXY_PERFORMANCE_PERSIST_HISTORY_SECONDS` | `86400` |

## Transcript Search Cold Starts

The generated semantic-search index is intentionally held in the private API
process after its first parse. The cache is keyed by file modification time and
size, so a completed lexical refresh replaces it automatically without serving
stale vectors. This trades bounded resident memory for predictable searches and
avoids reparsing the full generated JSON payload on every request.

`scripts/talkingboats_optiplex_boot_recovery.sh` warms search after the API
starts, and `scripts/refresh_lexical_analysis.sh` warms the newly generated
index before deployment. The public proxy keeps its general private-API timeout
at 8 seconds and gives only `/api/clips/search` a 25-second cold-start allowance.
Override that allowance with
`TALKINGBOATS_PROXY_CLIP_SEARCH_READ_TIMEOUT_SECONDS`; override the warmup target
or timeout with `TALKINGBOATS_SEARCH_WARM_URL` and
`TALKINGBOATS_SEARCH_WARM_TIMEOUT_SECONDS`.

The hourly public export reads the materialized aggregate counts and defaults
to a 1,600 read-capacity-unit ceiling. The weekly lexical scan defaults to
6,000,000 units and records export and analysis stage markers by ISO week.
Override these safeguards with
`TALKINGBOATS_PUBLIC_EXPORT_MAX_READ_CAPACITY_UNITS` and
`TALKINGBOATS_LEXICAL_MAX_READ_CAPACITY_UNITS` only after reviewing the emitted
per-page consumed-capacity events.

The production API runs one Uvicorn worker. On startup the post-start
script waits up to 20 seconds for API health, then issues one search with
a maximum 40-second budget. If that search fails, check
`journalctl --user -u talkingboats-api.service` for
`event=talkingboats_search_warm status=degraded`. The API stays available
for ingest and a slow query can finish in its worker thread. Check
`/healthz` and retry search once after the initial load completes. Dev release
validation uses `--required` and a 90-second timeout. The weekly archive
refresh also allows 90 seconds and blocks publication on search failure.

Indexes over 32 MiB have a disposable, private NumPy cache in
`~/.cache/talkingboats/search`. Allow space for the current cache and its
atomic replacement. Startup reuses validated vectors when the source,
search code, exclusions and safety policy match. When publication changes
file identity, a streamed digest distinguishes an unchanged copy from new
content. Invalid caches fall back to the original JSON and full safety checks.
The service never publishes the cache or loads pickled data. Deleting only
the generated NPZ forces a rebuild on the next process start. Keep the
source JSON intact.

For an API-only search hotfix, use the normal dev ASR build and smoke
workflow. From clean main at the annotated tag, run
`scripts/release_search.sh TAG APPROVAL_JSON` to promote the four search
files from that same archive. The script validates the release record,
saves the previous files under the private search release directory, and
restarts only the API. A failed health check restores the previous files.
Confirm a successful search, stable restart count and a healthy boot
recovery unit. For later rollback, promote a reviewed revert through the
same dev and approval workflow.

Semantic results below a cosine score of `0.35` are suppressed. This prevents a
short recency window with no meaningful match from being filled with unrelated
"top N" clips merely because some result must rank first.

## Pressure Thresholds

The dashboard uses coarse status labels:

| Signal | OK | Watch | High |
| --- | --- | --- | --- |
| CPU load per core | `< 0.75` | `0.75-0.99` | `>= 1.00` |
| CPU utilization | `< 75%` | `75-89.9%` | `>= 90%` |
| Memory used | `< 75%` | `75-89.9%` | `>= 90%` |
| Disk used | `< 80%` | `80-89.9%` | `>= 90%` |
| CPU package, CPU core, chipset | `< 70 C` | `70-84.9 C` | `>= 85 C` |
| Chassis / ACPI | `< 50 C` | `50-64.9 C` | `>= 65 C` |
| NVMe storage | `< 60 C` | `60-74.9 C` | `>= 75 C` |

A `Watch` state is not a failure; it is a prompt to check whether a backfill,
transcription run, lexical refresh, or live audio task is expected to be busy.
`High` means the system is close enough to a resource limit that new long-running
work should wait until the cause is clear.

## Ubuntu Micro-Computer Checks

For a live read from the Ubuntu micro-computer (`optiplex` SSH alias):

```bash
ssh rob@optiplex 'uptime; df -h / /home /opt 2>/dev/null || df -h /; free -h'
ssh rob@optiplex 'systemctl --user --no-pager --plain --type=service --state=running | grep talkingboats'
```

Useful service resource detail:

```bash
ssh rob@optiplex '
for service in \
  talkingboats-api \
  talkingboats-live-radio-proxy \
  talkingboats-uploaded-clip-transcriber \
  talkingboats-lexical-refresh
do
  systemctl --user show "$service" --no-pager \
    -p ActiveState -p SubState -p MemoryCurrent -p CPUUsageNSec
done
'
```

The normal steady state should have ample disk, no swap pressure, and load well
below the CPU count. The uploaded-clip transcriber is expected to be the largest
memory consumer.

## Raspberry Pi Checks

The dev tab reads Pi telemetry by SSHing from the Ubuntu micro-computer to
`TALKINGBOATS_PROXY_RETUNE_SSH_TARGET` every dashboard refresh. If the SSH read
fails, the Pi card degrades to `Unknown` instead of blocking the rest of the
dashboard. Direct read-only checks are still useful when the receiver side feels
suspect:

```bash
ssh rob@192.168.1.114 'uptime; df -h / /opt 2>/dev/null || df -h /; free -h'
ssh rob@192.168.1.114 'vcgencmd measure_temp 2>/dev/null; vcgencmd get_throttled 2>/dev/null'
ssh rob@192.168.1.114 'systemctl --no-pager --plain --type=service --state=running | grep talkingboats'
curl -fsS http://192.168.1.114:8050/current-status.json
```

The Pi edge capture already pauses heavier clip work when thermal or CPU load
crosses its configured guardrail. The default edge load guard is
`TALKINGBOATS_EDGE_MAX_LOAD_PER_CPU=0.85`.

`talkingboats-live-radio-web.service` owns the `:8050` status endpoint. If
Icecast on `:8000` works but `:8050/current-status.json` refuses connections,
the receiver is probably capturing but the live monitor cannot read receiver
state. Restart or re-enable that unit before changing proxy settings.

## What To Do Under Pressure

- Disk `Watch`: inspect spool and output directories before starting backfills.
- Disk `High`: stop new exports/backfills, preserve current captures, and clean
  old generated outputs or completed spool files deliberately.
- CPU `Watch`: confirm whether transcription, BERTopic, or export work is
  expected. Avoid starting another heavy batch.
- CPU `High`: let the current batch finish or pause non-live work. Keep live
  stream and capture services prioritized.
- Thermals `High`: stop or quota non-live batch work first, especially the
  lexical refresh/export path. The example user service caps that refresh at
  `CPUQuota=150%` so it cannot consume the whole Ubuntu micro-computer while live services
  are running.
- Memory `Watch`: check transcriber model processes first.
- Memory `High`: stop optional analysis/backfill tasks before restarting live
  services.

Each accepted `main` commit is packaged under its Git SHA, deployed to the dev
proxy, and checked with the desktop/mobile performance smoke. After a human
checks `https://dev.seattleboatradio.com/performance/`, create an annotated patch
tag on that exact commit and dispatch the performance release workflow from
protected `main` with that tag. The workflow verifies that the tag selects the
current main commit, resolves the already dev-tested artifact by commit and
digest, then waits for the single `production` environment approval before
updating the public proxy and static shell. Do not approve production merely
because the performance tab reports healthy.
