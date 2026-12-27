"""Estimate the monthly cost of keeping the active S3 audio archive."""

import argparse
import json
import time
from collections import Counter
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path

import boto3
from botocore.config import Config


def monthly_usd(size: int, files: int) -> float:
    # Oregon S3 Standard, first 50 TiB, one talkingboats-featured tag per file.
    return size / 2**30 * 0.023 + files * (0.0065 / 10_000)


def inventory(s3, target: dict, today: date) -> dict[int, float]:
    """Aggregate by S3 lifecycle age. Version delete markers have no live clip tag."""
    sizes, counts = Counter(), Counter()
    pages = s3.get_paginator("list_objects_v2").paginate(**target, Prefix="raw/")
    for page in pages:
        for obj in page.get("Contents", ()):
            if obj["StorageClass"] != "STANDARD" or obj["Size"] < 0:
                raise ValueError("unsupported audio storage")
            age = (today - obj["LastModified"].astimezone(UTC).date()).days
            if age < 0:
                raise ValueError("UTC day changed during inventory")
            sizes[age] += obj["Size"]
            counts[age] += 1
    if not counts:
        raise ValueError("empty audio inventory")
    return {age: monthly_usd(size, counts[age]) for age, size in sizes.items()}


BUDGET_USD = 5.0
MIN_DAYS = 90


def retention_days(daily: dict[int, float], current: int) -> int:
    """Fit the newest complete UTC days. Never discard history based on a forecast."""
    if current < MIN_DAYS or not daily:
        raise ValueError("invalid retention window or missing inventory")
    rate = sum(daily.get(i, 0) for i in range(1, MIN_DAYS + 1)) / MIN_DAYS
    week = sum(daily.get(i, 0) for i in range(1, 8)) / 7
    # Allow a week until the next inventory plus a day for lifecycle processing.
    target = BUDGET_USD - min(0.15, max(0.05, 8 * week, 8 * rate))
    older = sum(cost for age, cost in daily.items() if age > current)
    if sum(daily.values()) <= target:
        if not rate:
            return current
        # Count one extra UTC day because S3 rounds expiration up to midnight.
        forecast = int((target - older) / rate) - 1
        # A cheaper year can leave room at the end of a previously set window.
        last = max((age for age in daily if age <= current), default=0)
        extension = last + 14 if sum(daily.values()) + 14 * rate <= target else 0
        return max(current, min(forecast, 36_500), extension)

    # The filter will spare starred clips. Count files already beyond the window
    # as protected overhead. The next inventory captures any newly spared stars.
    remaining = target - older
    for age in sorted(daily):
        if age > current:
            break
        remaining -= daily[age]
        if remaining < -1e-10:
            return max(MIN_DAYS, age - 1)
    return current


def check_bucket(s3, target):
    tags = {item["Key"]: item["Value"] for item in s3.get_bucket_tagging(**target)["TagSet"]}
    expected = {
        "Environment": "dev",
        "Application": "elliott-bay-vhf",
        "BillingProject": "talkingboats",
        "Role": "private-raw-audio",
    }
    if (
        not expected.items() <= tags.items()
        or s3.get_bucket_location(**target)["LocationConstraint"] != "us-west-2"
        or s3.get_bucket_versioning(**target).get("Status") != "Suspended"
    ):
        raise ValueError("unexpected archive identity or storage settings")


def lifecycle(s3, target):
    result = s3.get_bucket_lifecycle_configuration(**target)
    rules = result["Rules"]
    days = rules[0]["Expiration"]["Days"]
    expected = {
        "ID": "expire-raw-audio",
        "Status": "Enabled",
        "Expiration": {"Days": days},
        "Filter": {
            "And": {
                "Prefix": "raw/",
                "ObjectSizeGreaterThan": 0,
                "Tags": [{"Key": "talkingboats-featured", "Value": "false"}],
            }
        },
    }
    if rules != [expected] or type(days) is not int or days < MIN_DAYS:
        raise ValueError("unexpected archive lifecycle")
    return {
        "Rules": rules,
        "TransitionDefaultMinimumObjectSize": result["TransitionDefaultMinimumObjectSize"],
    }


def log(event, **fields):
    print(json.dumps({"event": event, **fields}), flush=True)


def reconcile(s3, target, today: date, state: Path | None):
    check_bucket(s3, target)
    before = lifecycle(s3, target)
    current = before["Rules"][0]["Expiration"]["Days"]
    previous = state / "last-change.json" if state else None
    if previous and previous.exists():
        last = json.loads(previous.read_text())
        # Do not count files queued for asynchronous expiry as new protected
        # overhead if a successful run is retried before the next weekly check.
        if last["days"] == current and (today - date.fromisoformat(last["date"])).days < 6:
            log("audio_retention_already_applied", days=current)
            return
    daily = inventory(s3, target, today)
    days = retention_days(daily, current)
    cost = sum(daily.values())
    log(
        "audio_retention_plan",
        monthly_usd=round(cost, 4),
        budget_usd=BUDGET_USD,
        current_days=current,
        proposed_days=days,
        dry_run=state is None,
    )
    if state is None:
        return
    if days != current:
        if lifecycle(s3, target) != before:
            raise ValueError("lifecycle changed during inventory")
        # Save the exact prior rule before issuing a replacement. A failed write
        # leaves the old day count and can be retried.
        record = {"date": today.isoformat(), "days": days, "prior": before}
        pending = state / "last-change.pending"
        pending.write_text(json.dumps(record))
        pending.replace(previous)
        after = deepcopy(before)
        after["Rules"][0]["Expiration"]["Days"] = days
        s3.put_bucket_lifecycle_configuration(
            **target,
            LifecycleConfiguration={"Rules": after["Rules"]},
            TransitionDefaultMinimumObjectSize=after["TransitionDefaultMinimumObjectSize"],
        )
        for delay in (0, 1, 2, 4, 8):
            time.sleep(delay)
            if lifecycle(s3, target) == after:
                break
        else:
            raise RuntimeError("lifecycle verification failed")
        log("audio_retention_verified", prior_days=current, days=days)
    if days == MIN_DAYS and cost >= BUDGET_USD:
        raise RuntimeError("inspect archive spend at minimum retention")


AWS = Config(connect_timeout=5, read_timeout=30, retries={"mode": "standard", "max_attempts": 3})


def limited_s3(sts, bucket, apply):
    actions = [
        "s3:ListBucket",
        "s3:GetBucketTagging",
        "s3:GetBucketLocation",
        "s3:GetBucketVersioning",
        "s3:GetLifecycleConfiguration",
    ]
    if apply:
        actions.append("s3:PutLifecycleConfiguration")
    policy = {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": actions, "Resource": f"arn:aws:s3:::{bucket}"}],
    }
    credentials = sts.get_federation_token(
        Name="AudioRetention", DurationSeconds=3600, Policy=json.dumps(policy)
    )["Credentials"]
    return boto3.client(
        "s3",
        region_name="us-west-2",
        config=AWS,
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"],
    )


def active_bucket():
    env = Path.home() / ".config/talkingboats/api.env"
    matches = [
        line.partition("=")[2].strip().strip('"')
        for line in env.read_text().splitlines()
        if line.startswith("TALKINGBOATS_RAW_BUCKET=")
    ]
    if len(matches) != 1:
        raise ValueError("ambiguous API archive")
    return matches[0]


def run(bucket: str, topic: str, state: Path | None) -> int:
    start = time.monotonic()
    verified = False
    try:
        sts = boto3.client("sts", region_name="us-west-2", config=AWS)
        owner = sts.get_caller_identity()["Account"]
        if not topic.startswith(f"arn:aws:sns:us-west-2:{owner}:"):
            raise ValueError("wrong operator account")
        verified = True
        if not bucket or bucket != active_bucket():
            raise ValueError("archive no longer active")
        s3 = limited_s3(sts, bucket, state is not None)
        target = {"Bucket": bucket, "ExpectedBucketOwner": owner}
        reconcile(s3, target, datetime.now(UTC).date(), state)
    except Exception as exc:
        error = type(exc).__name__
        log("audio_retention_failed", error=error, seconds=round(time.monotonic() - start, 1))
        if state is not None and verified:
            boto3.client("sns", region_name="us-west-2", config=AWS).publish(
                TopicArn=topic,
                Subject="Talking Boats audio retention needs review",
                Message=f"Audio budget check failed ({error}). Inspect journalctl --user "
                "-u talkingboats-audio-budget.service and verify S3 expiry and spend.",
            )
        return 1
    log("audio_retention_ok", seconds=round(time.monotonic() - start, 1))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    target_config = json.loads(args.target.read_text())
    state = None
    if args.apply:
        state = Path.home() / ".local/state/talkingboats/audio-budget"
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    raise SystemExit(
        run(
            target_config["dev_raw_audio_bucket"],
            target_config["prod_clip_freshness_alert_topic_arn"],
            state,
        )
    )
