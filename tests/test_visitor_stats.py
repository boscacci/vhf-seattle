from datetime import UTC, datetime
from unittest.mock import Mock

from botocore.exceptions import EndpointConnectionError

from talkingboats import visitor_stats


def test_page_view_totals_use_seven_utc_dates_and_fill_missing_days():
    client = Mock()
    client.get_metric_statistics.return_value = {
        "Datapoints": [
            {"Timestamp": datetime(2026, 12, 9, tzinfo=UTC), "Sum": 3.0},
            {"Timestamp": datetime(2026, 12, 3, tzinfo=UTC), "Sum": 8.0},
        ]
    }
    now = datetime(2026, 12, 9, 2, 37, tzinfo=UTC)

    stats = visitor_stats.read_visitor_stats(client, now)

    query = client.get_metric_statistics.call_args.kwargs
    assert query["Namespace"] == "AWS/RUM"
    assert query["MetricName"] == "PageViewCount"
    assert query["Dimensions"] == [
        {"Name": "application_name", "Value": "talkingboats-visitor-analytics-prod"}
    ]
    assert query["StartTime"] == datetime(2026, 12, 3, tzinfo=UTC)
    assert query["EndTime"] == now
    assert query["Period"] == 86400
    assert stats["generatedAt"] == now.isoformat()
    assert stats["days"] == [
        {"date": f"2026-12-0{day}", "pageViews": count}
        for day, count in zip(range(3, 10), (8, 0, 0, 0, 0, 0, 3), strict=True)
    ]


def test_failed_refresh_preserves_old_totals_and_throttles_retry(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(visitor_stats.time, "monotonic", clock)
    original = {"generatedAt": "2026-12-09T02:37:00+00:00", "days": []}
    fetch = Mock(side_effect=[original, EndpointConnectionError(endpoint_url="https://aws.test")])
    monkeypatch.setattr(visitor_stats, "_fetch_visitor_stats", fetch)
    cache = visitor_stats.VisitorStatsCache()

    assert cache.get() == {**original, "stale": False}
    clock.return_value += 299
    assert cache.get() == {**original, "stale": False}
    assert fetch.call_count == 1
    clock.return_value += 1
    assert cache.get() == {**original, "stale": True}
    assert cache.get() == {**original, "stale": True}
    assert fetch.call_count == 2


def test_failed_first_read_returns_unavailable_and_can_recover(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(visitor_stats.time, "monotonic", clock)
    original = {"generatedAt": "2026-12-09T02:37:00+00:00", "days": []}
    fetch = Mock(side_effect=[EndpointConnectionError(endpoint_url="https://aws.test"), original])
    monkeypatch.setattr(visitor_stats, "_fetch_visitor_stats", fetch)
    cache = visitor_stats.VisitorStatsCache()

    assert cache.get() is None
    assert cache.get() is None
    clock.return_value += 60
    assert cache.get() == {**original, "stale": False}
