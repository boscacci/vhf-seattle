# Talking Boats OpenTofu Stack

This stack creates separate dev/prod static-site storage and private raw-audio buckets.

It intentionally does **not** create long-lived AWS access keys for the Raspberry
Pi. The Pi should ask the private API for presigned S3 upload URLs.

## Resources

- Prod private S3 bucket for public static-site files
- Dev private S3 bucket for public static-site files
- Prod CloudFront distribution with Origin Access Control
- Disabled legacy dev CloudFront distribution retained for controlled teardown
- ACM certificates in `us-east-1`
- Route 53 `A` and `AAAA` records for:
  - `seattleboatradio.com` as CloudFront aliases
  - `dev.seattleboatradio.com` as tailnet address records
- Separate dev/prod private raw-audio S3 buckets with tag-filtered `raw/`
  lifecycle expiry. The [active archive](../../docs/audio-budget.md) starts at
  800 days and delegates just the number of days to the weekly budget check.
  The inactive bucket retains its 90-day default. Stars are protected in both.
- A production clip-freshness Lambda, five-minute EventBridge schedule,
  CloudWatch alarm, and SNS operator-alert topic
- Separate dev/prod IAM policies for the private server to presign audio,
  publish reviewed static files, and invalidate CloudFront
- Explicit `Environment` tags on dev/prod buckets, CloudFront distributions,
  certificates, and server IAM policies

## Commands

Use OpenTofu only. Do not install or run HashiCorp Terraform for this repo.

```bash
tofu init
tofu fmt -recursive
tofu validate
tofu plan
```

OpenTofu still uses the HCL `terraform { ... }` settings block and the
`.terraform.lock.hcl` dependency lock filename for compatibility. Those names do
not mean the Terraform CLI is required.

Run `tofu apply` only after checking bucket names and AWS profile/account.

## Remote State

OpenTofu state is shared through an S3 backend so dev devices do not maintain
separate local state files:

- bucket: `talkingboats-opentofu-state-062008221187`
- key: `elliott-bay-vhf/opentofu.tfstate`
- region: `us-west-2`
- locking: native S3 lockfile with `use_lockfile = true`

The state bucket is a bootstrap dependency for this stack, not a resource
managed by the stack itself. Create or repair it idempotently before the first
`tofu init`:

```bash
aws s3api create-bucket \
  --bucket talkingboats-opentofu-state-062008221187 \
  --region us-west-2 \
  --create-bucket-configuration LocationConstraint=us-west-2

aws s3api put-public-access-block \
  --bucket talkingboats-opentofu-state-062008221187 \
  --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

aws s3api put-bucket-versioning \
  --bucket talkingboats-opentofu-state-062008221187 \
  --versioning-configuration Status=Enabled

aws s3api put-bucket-encryption \
  --bucket talkingboats-opentofu-state-062008221187 \
  --server-side-encryption-configuration \
    '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
```

Versioning is enabled so accidental state updates can be recovered from S3
object history. After changing an existing checkout from local state to S3,
migrate the current local state once:

```bash
tofu init -migrate-state -force-copy
tofu validate
```

On a fresh dev device, use plain `tofu init`; OpenTofu will read the shared S3
state. Do not commit `terraform.tfstate`, `terraform.tfstate.*`, or `.terraform/`
contents. Those local files are ignored and can be deleted after the migration
has been verified with `tofu state pull`.

## Project cost budget

`talkingboats-monthly-cost` measures only resources with the active cost-allocation
tag `BillingProject=talkingboats`. It includes both dev and prod. The monthly limit
is $35, with actual-cost alerts above $25 and forecast alerts above $35 delivered
through the existing operator SNS topic. Other projects and their domain renewals
are excluded.

Stack-managed resources inherit the tag from `local.common_tags`. The dedicated
`seattleboatradio.com` hosted zone and remote-state bucket are bootstrap resources
outside this stack; the scoped release script adds the same billing tags while
preserving existing tags and refusing conflicting ownership. New project resources
must carry `BillingProject`; untaggable account-level charges are not allocated to
this project budget. Cost-allocation tags must be active before using the filter.

From a clean, reviewed checkout, use the existing `dell` Conda environment:

```bash
conda run -n dell python scripts/scope_monthly_cost_budget.py
conda run -n dell python scripts/scope_monthly_cost_budget.py --apply
```

The first command validates a saved OpenTofu plan without making cloud changes.
The second adds missing bootstrap-resource tags and applies only the validated
budget filter. It rejects changes to other resources, budget amounts, cost types,
or notification settings. The script verifies the live filter, tags, and unchanged
notifications after applying. Repeating it is safe; temporary plan files and logs
are removed on success or failure. OpenTofu's shared state records the budget update.

AWS recalculates budget spending after a filter change, so the budget can briefly
show zero. Newly added tags can take up to 24 hours to appear in billing and do not
automatically allocate historical untagged charges. To roll back the budget scope,
revert its `cost_filter` block and inspect a targeted OpenTofu plan before applying;
the bootstrap tags can remain because they improve project attribution.

The separate $3 anomaly alert covers the whole AWS account. AWS sends the
designated operator a daily summary of qualifying anomalies from the previous
day. Open **View in Anomaly Detection**, then **View in Cost Explorer** and
group by usage type and region. Check whether the responsible project owner
expected the usage before changing a running resource. The recipient comes
from the existing operator email subscription. If it is replaced, update the
subscription identifier in monitoring.tf. Leave the shared SNS subscription
active for budget and service-health alerts.

Run `scripts/reconcile_cost_email.sh plan` to inspect the scope and
`scripts/reconcile_cost_email.sh apply` to apply the verified billing change.

## Production freshness alerts

The production monitor reads `public_manifest.json` directly from the private
S3 origin every five minutes and publishes `LatestPublicClipAgeSeconds`,
`PublicManifestAgeSeconds`, and `LatestAisMessageAgeSeconds` in the
`ElliottBayVHF` CloudWatch namespace.

The one-hour clip-content alarm remains visible for diagnosis but has actions
disabled because quiet radio traffic is not a service failure. Operator email
comes from two independent health signals:

- `prod-public-manifest-stale` requires a manifest age of at least one hour for
  three consecutive five-minute samples; and
- `prod-ais-stale` requires an AIS age of at least 15 minutes, or missing
  monitor data, for three consecutive samples.

This preserves content-freshness telemetry while paging on publisher or edge
health. The AIS alarm is also the monitor heartbeat: the Lambda emits all three
metrics in one call, so three missing AIS samples detect a failed or disabled
monitor without turning natural radio silence into an alert.

Email endpoints are intentionally not committed or stored in the OpenTofu
configuration. Subscribe an operator address after the topic exists:

```bash
aws sns subscribe \
  --topic-arn "$(tofu output -raw prod_clip_freshness_alert_topic_arn)" \
  --protocol email \
  --notification-endpoint operator@example.com
```

The operator must accept the AWS confirmation email before alarm notifications
can arrive. Confirm delivery with a temporary state transition on an
action-enabled alarm:

```bash
alarm_name="$(tofu output -raw prod_public_manifest_freshness_alarm_name)"
aws cloudwatch set-alarm-state \
  --alarm-name "${alarm_name}" \
  --state-value ALARM \
  --state-reason "Operator notification smoke test"
aws cloudwatch set-alarm-state \
  --alarm-name "${alarm_name}" \
  --state-value OK \
  --state-reason "Operator notification smoke test complete"
```

For a real alarm, compare the public manifest's `generated_at` and newest clip
timestamp with the Lambda's structured `edge_freshness_observed` log. On the
OptiPlex, verify both `talkingboats-uploaded-clip-transcriber.service` and
`talkingboats-optiplex-healthcheck.timer`; the recurring healthcheck gives the
transcriber up to ten minutes to load its ASR model and finish its first poll
before considering progress stale.

## Clip-count aggregate monitoring

`clip_count_aggregates.tf` adds independent dev and prod DynamoDB Streams
consumers for the serving-index count aggregate. The mappings begin at
`LATEST` and filter to the transcribed, featured, and four queue-status index
partitions. The production consumer has alarms for Lambda errors and stream
iterator age; both notify the existing operator topic.

Apply and validate this infrastructure in dev first. Backfill the specific dev
table with `talkingboats-backfill-clip-counts`, confirm the Lambda has no
errors or lag, then enable the API aggregate flag only after count comparison
and browser smoke tests. Do not enable the flag or apply production resources
as part of a local code change; production promotion still requires the normal
CI approval gate. See `docs/durable-event-store.md` for the exact reversible
rollout sequence.

From the repo root, deploy static files with the helper:

```bash
scripts/deploy_public_site.sh dev outputs/public-site
scripts/deploy_public_site.sh prod outputs/public-site
```

The deploy helper enforces branch hygiene:

- dev deploys: `dev`, `main`, `codex/*`, or `feature/*`
- prod deploys: clean `main` worktree only

See `docs/deployment-hygiene.md` for the full branch/resource policy.

## Public live audio routes

The production distribution includes narrowly scoped read-only live MP3 and
channel-status routes, with the managed CachingDisabled policy. The generic
`/api/live/*` prefix and private operator paths remain unrouted. Live MP3 responses
are not recompressed by CloudFront.

Use the immutable release's `scripts/deploy_live_cdn.py plan --source RELEASE`
for review. Production release delivery applies that checked plan through the
shared S3 state and records the introduced routes for rollback. Its guard rejects
unrelated changes or altered origins, existing routing, write methods, and cache
policies. The required AIS token hash is reused from state without reading or
changing the raw Secrets Manager token. Operational plans and provider caches
remain private on the data SSD.
