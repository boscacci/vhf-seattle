"""Cached, aggregate-only website traffic from the production RUM monitor."""

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)


def read_visitor_stats(client: Any, now: datetime) -> dict[str, Any]:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=6)
    counts = {(start + timedelta(days=offset)).date(): 0 for offset in range(7)}
    response = client.get_metric_statistics(
        Namespace="AWS/RUM",
        MetricName="PageViewCount",
        Dimensions=[{"Name": "application_name", "Value": "talkingboats-visitor-analytics-prod"}],
        StartTime=start,
        EndTime=now,
        Period=86400,
        Statistics=["Sum"],
    )
    for point in response["Datapoints"]:
        day = point["Timestamp"].astimezone(UTC).date()
        if day in counts:
            counts[day] = int(point["Sum"])
    return {
        "generatedAt": now.isoformat(),
        "days": [{"date": day.isoformat(), "pageViews": count} for day, count in counts.items()],
    }


def _fetch_visitor_stats() -> dict[str, Any]:
    client = boto3.client(
        "cloudwatch",
        region_name="us-west-2",
        config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
    )
    return read_visitor_stats(client, datetime.now(UTC))


class VisitorStatsCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot: dict[str, Any] | None = None
        self._next_attempt = 0.0

    def get(self) -> dict[str, Any] | None:
        with self._lock:
            if time.monotonic() >= self._next_attempt:
                started = time.monotonic()
                try:
                    self._snapshot = {**_fetch_visitor_stats(), "stale": False}
                except (BotoCoreError, ClientError) as exc:
                    logger.warning(
                        "event=visitor_stats_refresh_failed error_type=%s",
                        type(exc).__name__,
                    )
                    if self._snapshot is not None:
                        self._snapshot = {**self._snapshot, "stale": True}
                    self._next_attempt = time.monotonic() + 60
                else:
                    self._next_attempt = time.monotonic() + 300
                    logger.info(
                        "event=visitor_stats_refreshed duration_ms=%d",
                        (time.monotonic() - started) * 1000,
                    )
            return self._snapshot
