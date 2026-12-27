# Private audio retention

The OptiPlex checks the active S3 archive weekly against a **$5/month storage
target**. It does not change the $35 project budget. Production and dev currently
use the same dev-labelled archive. Revisit this job before migrating buckets.

The estimate uses [Oregon S3 Standard pricing](https://aws.amazon.com/s3/pricing/)
at $0.023 per GiB-month plus $0.0065 per 10,000 tags per month. It assumes one
retention tag per current file. Review rates if pricing or the tag schema changes.
The job pages through current `raw/` objects by upload date. Delete markers do
not represent live tagged audio. Marker bytes, requests, public copies, transfers
and the transcript database are outside this estimate. LIST requests cost about
half a cent per month at the initial volume.

The starting window of 800 days reflects a 90-day average of about $0.00617
of monthly storage per additional day of audio. Only existing recordings can be
kept. The job allows 5–15 cents for growth between checks. Below that threshold
it can extend the window using recent ingestion. It shortens the window only
when measured storage exceeds the threshold, retaining the newest days first.
It counts older protected audio against the budget and never sets fewer than
90 days. Rapid growth, delayed expiry or protected files can exceed $5.

Only S3 expires objects, using the existing positive-size `raw/` filter with
`talkingboats-featured=false`. Stars and untagged files are exempt. S3 rounds
[expiration up to midnight UTC](https://docs.aws.amazon.com/AmazonS3/latest/userguide/intro-lifecycle-rules.html).
Unstarring an older recording can make it eligible immediately. The 90-day
waveform prefetch limit does not prevent playing older audio.

## Operation

1. After CI passes on clean main, run `scripts/release_audio_budget.sh dev`.
   The dev-tested archive runs with read-only S3 access. Review the monthly
   estimate and current and proposed days. No separate copy of this bucket exists.
2. After tagging and recording one approval or explicit waiver for that artifact,
   run `scripts/release_audio_budget.sh prod TAG APPROVAL_JSON` on the OptiPlex.
   The release runs once, verifies the lifecycle rule and enables the weekly
   user timer. OpenTofu manages the filter and delegates only the day count.
3. Inspect `systemctl --user status talkingboats-audio-budget.timer` and
   `journalctl --user -u talkingboats-audio-budget.service`. Check the operator
   topic for failed runs. A failed scan leaves the previous window in force.
   Check the API bucket, AWS identity and S3 rule before retrying. A successful
   change has a six-day cooldown so retries cannot compound delayed expiration.

To freeze the current window, stop future checks with
`systemctl --user disable --now talkingboats-audio-budget.timer`. Inspect the
last pre-change rule in `~/.local/state/talkingboats/audio-budget/last-change.json`
and the prior units in the private release directory. Restore a previous approved
release through the same gate. Review any shorter interval before applying it
because S3 cannot restore already expired recordings in this archive.
