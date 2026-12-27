# Security Model

## Public Boundary

`seattleboatradio.com` is public read-only. It serves static app assets and
published clip audio from a private S3 bucket through CloudFront Origin Access
Control, then routes read-only live API paths to the Ubuntu micro-computer proxy through
Tailscale Funnel.

Public artifacts must not contain:

- raw S3 object keys or presigned URLs;
- receiver IDs;
- internal/private network URLs;
- AWS account IDs or access key material;
- private live-radio stream URLs or production stream endpoints.

## Compute Boundary

The trusted compute boundary is intentionally local-first:

- **Raspberry Pi:** trusted edge capture node on the private LAN. It may see raw
  RF audio and short local buffers, but it should not hold long-lived AWS
  credentials or expose public controls.
- **Ubuntu micro-computer:** trusted home processing node. It owns the private API,
  transcription workers, retry loops, export jobs, realtime performance
  telemetry, and the read-only proxy used by CloudFront.
- **AWS:** durable storage and public edge. S3 receives raw objects only through
  presigned URLs or service-held credentials. DynamoDB stores durable clip
  metadata and transcripts. CloudFront exposes only
  sanitized static assets plus narrow read-only live/API routes.
- **Public browser:** untrusted. It can read published clips, recent public clip
  metadata, current status, and sanitized performance telemetry, but it cannot retune the receiver,
  request arbitrary LAN URLs, presign uploads, or access private transcripts.

Doing useful work on the Pi and Ubuntu micro-computer is the point of the system. Security
comes from narrow boundaries, short-lived upload URLs, sanitization, and
read-only public routes, not from pushing all computation into a cloud service.

## Read-Only Clip Console

The clip console is public without a manual token. The same `public-site/` UI
reads recent transcripts, short-lived playback URLs, and public-safe status and
performance snapshots. It must not expose live stream endpoints, write endpoints, retune controls,
raw ingest presigning, private network URLs, or arbitrary internal proxying.
Playback URLs are intentionally short-lived. Browser code should refresh those
URLs through the public clip playback refresh route instead of embedding raw
object keys or depending on stale presigned links.

The performance telemetry endpoint is public. Its response is a whitelist of
coarse CPU, memory, disk, and thermal health for the Ubuntu
micro-computer proxy and Raspberry Pi receiver. It must not expose LAN addresses, tailnet hostnames,
service names, process lists, environment variables, internal URLs, tokens, or
arbitrary collector fields. The daily operations JSON similarly exposes only
aggregate billing, capacity, invocation, and transcription counts.

## Private Boundary

The private API handles:

- Pi clip upload presigning;
- operator playback presigning;
- live-radio proxying;
- public recent-clip export generation.

AIS-catcher stays outside the private API in this pass. The live proxy exposes
the Pi's AIS-catcher web viewer only to dev/local hosts and strips cookies and
authorization headers before forwarding requests.

The AIS-catcher viewer is a larger browser surface than the native clip console:
it runs third-party web UI code, loads map assets, and shows the approximate
receiver station when `TALKINGBOATS_AIS_SHARE_LOC=on`. Keep it off production
until it is isolated behind its own origin or reviewed as a same-origin embed.
Do not expose AIS-catcher control, metrics, or Prometheus paths publicly unless
they have an explicit read-only threat review.

Protect write/admin paths with LAN/Tailscale/VPN plus service-held credentials.
The tailnet dev reverse proxy marks private operator traffic with
`X-TalkingBoats-Tailnet-Dev: 1`. The public Funnel target uses a separate
read-only proxy process with tailnet dev routes disabled, so viewer-supplied
marker headers are ignored there. Do not require an operator to manually paste
tokens into the browser.

The private LAN path from the Pi to the Ubuntu micro-computer is private
infrastructure. If the Pi cannot reach the Ubuntu micro-computer, it should keep
bounded local buffers and retry instead of failing open to public endpoints. If
the Ubuntu micro-computer cannot reach AWS, it should preserve local state and
retry uploads/exports when connectivity returns.

## Retention

- The [audio budget](audio-budget.md) sets the S3 expiration window for
  `raw/` objects explicitly tagged `talkingboats-featured=false`. The minimum
  is 90 days. Untagged clips are outside the expiration rule.
- Starred clips: raw audio tagged `talkingboats-featured=true` and retained
  indefinitely for the hall of fame.
- Transcripts and metadata: stored durably in DynamoDB unless
  intentionally published through the sanitizer.
- Playback controls: shown only when the matching audio object can still be
  resolved; expired audio should not leave dead controls in the public UI.
