from datetime import UTC, datetime

from talkingboats.transcription_backlog import backlog_history


def test_shared_backlog_sampler_is_cached_bounded_and_keeps_unknown_as_unknown(tmp_path):
    calls = []

    class Store:
        def active_queue_snapshot(self, channels, **kwargs):
            calls.append((channels, kwargs))
            return {
                "complete": True,
                "queued_clips": 8,
                "oldest_started_at": "2026-10-13T00:00:00Z",
            }

    now = datetime(2026, 10, 13, 1, tzinfo=UTC)
    first = backlog_history(Store(), ["14", "74"], tmp_path, now=now)
    again = backlog_history(Store(), ["14", "74"], tmp_path, now=now)
    assert len(calls) == 1
    assert calls[0][0] == ["14"]
    assert first == again
    assert first["queued_clips"] == 8
    assert first["oldest_age_seconds"] == 3600
    assert first["history"][-1]["queuedClips"] == 8


def test_incomplete_backlog_never_becomes_a_zero_sample(tmp_path):
    class Store:
        def active_queue_snapshot(self, channels, **kwargs):
            return {"complete": False, "queued_clips": 0, "oldest_started_at": None}

    result = backlog_history(Store(), ["14"], tmp_path)
    assert result["status"] == "unavailable"
    assert result["queued_clips"] is None
    assert result["history"] == []


def test_queue_measurement_excludes_pruned_channels_and_stops_at_page_budget():
    from talkingboats.dynamo_clip_store import DynamoUploadedClipStore

    class Table:
        def __init__(self):
            self.calls = []

        def query(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "Items": [
                    {"channel": "14", "started_at": "2026-10-13T00:00:00Z"},
                    {"channel": "74", "started_at": "2026-10-12T00:00:00Z"},
                    {"channel": "77", "started_at": "2026-10-12T00:00:00Z"},
                ],
                "LastEvaluatedKey": {"pk": "more", "sk": "more"},
            }

    # Exercise the bounded measurement independently of unrelated store setup.
    store = object.__new__(DynamoUploadedClipStore)
    store.table = Table()
    result = store.active_queue_snapshot(["14"], max_pages=2, indexed_channels=True)
    assert result["complete"] is False
    assert result["queued_clips"] == 2
    assert result["oldest_started_at"] == "2026-10-13T00:00:00Z"
    assert len(store.table.calls) == 2
    assert all(c["ConsistentRead"] for c in store.table.calls)


def test_backlog_history_expires_after_seven_days(tmp_path):
    from datetime import timedelta

    class Store:
        def active_queue_snapshot(self, channels, **kwargs):
            return {"complete": True, "queued_clips": 1, "oldest_started_at": None}

    now = datetime(2026, 10, 13, 1, tzinfo=UTC)
    backlog_history(Store(), ["14"], tmp_path, now=now)
    later = backlog_history(Store(), ["14"], tmp_path, now=now + timedelta(days=8))
    assert len(later["history"]) == 1


def test_missing_data_volume_does_not_fall_back_to_boot_disk(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(Path, "is_mount", lambda self: False)

    def refuse_write(*args, **kwargs):
        raise AssertionError("must not create storage on an absent data volume")

    monkeypatch.setattr(Path, "mkdir", refuse_write)
    result = backlog_history(None, ["14"], Path("/mnt/missing-asr-volume/telemetry"))
    assert result["status"] == "unavailable"
    assert result["queued_clips"] is None


def test_indexed_backlog_reaches_last_recorded_channel_after_pagination(tmp_path):
    from talkingboats.channel_metadata import ACTIVE_CAPTURE_CHANNELS
    from talkingboats.dynamo_clip_store import DynamoUploadedClipStore

    class Table:
        calls = 0

        def query(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {"LastEvaluatedKey": {"pk": "more", "sk": "more"}}
            if self.calls == 3 * len(ACTIVE_CAPTURE_CHANNELS) + 1:
                return {"Items": [{"channel": "78A", "started_at": "2026-10-13T00:00:00Z"}]}
            return {}

    store = object.__new__(DynamoUploadedClipStore)
    store.table = Table()
    result = backlog_history(store, ACTIVE_CAPTURE_CHANNELS, tmp_path, indexed_channels=True)
    assert result["status"] == "ok"
    assert result["queued_clips"] == 1
    assert result["history"][-1]["queuedClips"] == 1
    assert store.table.calls == 3 * len(ACTIVE_CAPTURE_CHANNELS) + 1


def test_indexed_sampler_does_not_reuse_incomplete_legacy_measurement(tmp_path):
    class Store:
        def active_queue_snapshot(self, channels, **kwargs):
            return {"complete": kwargs["indexed_channels"], "queued_clips": 2}

    now = datetime(2026, 12, 24, tzinfo=UTC)
    assert backlog_history(Store(), ["14"], tmp_path, now=now)["status"] == "unavailable"
    result = backlog_history(Store(), ["14"], tmp_path, now=now, indexed_channels=True)
    assert result["queued_clips"] == 2
