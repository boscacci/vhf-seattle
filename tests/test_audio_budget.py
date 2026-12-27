from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

import pytest

from talkingboats import audio_budget as budget
from talkingboats.audio_budget import inventory, monthly_usd, reconcile, retention_days

TODAY = date(2026, 12, 27)
TARGET = {"Bucket": "test", "ExpectedBucketOwner": "123456789012"}


def test_cost_includes_standard_bytes_and_one_retention_tag_per_live_object():
    assert monthly_usd(2**30, 10_000) == pytest.approx(0.0295)
    assert monthly_usd(18_316_125_988, 252_446) == pytest.approx(0.55643, abs=0.0001)


def test_inventory_streams_current_objects_by_utc_upload_age_including_old_stars():
    s3 = Mock()
    now = datetime(2026, 12, 27, 0, 10, tzinfo=UTC)
    clip = {"Size": 1024, "LastModified": now, "StorageClass": "STANDARD"}
    old = dict(clip, LastModified=now - timedelta(days=212))
    pages = s3.get_paginator.return_value.paginate
    pages.return_value = iter([{"Contents": [clip, old]}, {"Contents": [clip]}])
    daily = inventory(s3, TARGET, TODAY)
    s3.get_paginator.assert_called_once_with("list_objects_v2")
    pages.assert_called_once_with(**TARGET, Prefix="raw/")
    assert daily == {0: monthly_usd(2048, 2), 212: monthly_usd(1024, 1)}


@pytest.mark.parametrize("contents", [[], [{"StorageClass": "GLACIER", "Size": 42}]])
def test_missing_or_unpriced_inventory_cannot_drive_expiration(contents):
    s3 = Mock()
    s3.get_paginator.return_value.paginate.return_value = [{"Contents": contents}]
    with pytest.raises(ValueError):
        inventory(s3, TARGET, TODAY)


def test_partial_inventory_from_failed_list_is_never_used():
    s3 = Mock()
    s3.get_paginator.return_value.paginate.side_effect = PermissionError
    with pytest.raises(PermissionError):
        inventory(s3, TARGET, TODAY)


def test_window_targets_five_dollars_with_room_for_next_week():
    daily = dict.fromkeys(range(1, 91), 0.556 / 90)
    assert retention_days(daily, 90) == 800
    # First evaluation after the extension sees the same files.
    assert retention_days(daily, 800) == 800


def test_quiet_months_allow_more_history_but_a_busy_week_alone_never_forces_expiry():
    daily = dict.fromkeys(range(1, 91), 0.003)
    assert retention_days(daily, 800) > 1500
    daily.update(dict.fromkeys(range(1, 8), 0.03))
    assert retention_days(daily, 800) >= 800


def test_over_budget_charges_old_protected_files_then_keeps_newest_days_first():
    daily = {0: 0.005, **dict.fromkeys(range(1, 501), 0.01), 900: 0.11}
    assert retention_days(daily, 500) == 480


def test_never_shorten_past_ninety_days_even_if_stars_alone_exceed_budget():
    daily = {1: 0.1, 2: 0.1, 900: 5.5}
    assert retention_days(daily, 500) == 90


def test_unchanged_when_recent_uploads_are_missing():
    assert retention_days({220: 0.03}, 800) == 800


def archive():
    s3 = Mock()
    s3.get_bucket_location.return_value = {"LocationConstraint": "us-west-2"}
    s3.get_bucket_versioning.return_value = {"Status": "Suspended"}
    s3.get_bucket_tagging.return_value = {
        "TagSet": [
            {"Key": "Application", "Value": "elliott-bay-vhf"},
            {"Key": "Role", "Value": "private-raw-audio"},
            {"Key": "Environment", "Value": "dev"},
            {"Key": "BillingProject", "Value": "talkingboats"},
        ]
    }
    s3.get_bucket_lifecycle_configuration.return_value = {
        "TransitionDefaultMinimumObjectSize": "all_storage_classes_128K",
        "Rules": [
            {
                "ID": "expire-raw-audio",
                "Status": "Enabled",
                "Expiration": {"Days": 90},
                "Filter": {
                    "And": {
                        "Prefix": "raw/",
                        "ObjectSizeGreaterThan": 0,
                        "Tags": [{"Key": "talkingboats-featured", "Value": "false"}],
                    }
                },
            }
        ],
    }
    return s3


def test_read_only_plan_and_live_apply_change_only_expiration_days(tmp_path, monkeypatch):
    from copy import deepcopy

    s3 = archive()
    monkeypatch.setattr(budget, "inventory", lambda *_: dict.fromkeys(range(1, 91), 0.556 / 90))
    before = deepcopy(s3.get_bucket_lifecycle_configuration.return_value)
    after = deepcopy(before)
    after["Rules"][0]["Expiration"]["Days"] = 800
    budget.reconcile(s3, TARGET, TODAY, None)
    s3.put_bucket_lifecycle_configuration.assert_not_called()
    s3.get_bucket_lifecycle_configuration.side_effect = [before, before, after, after]
    budget.reconcile(s3, TARGET, TODAY, tmp_path)
    budget.reconcile(s3, TARGET, TODAY, tmp_path)
    s3.put_bucket_lifecycle_configuration.assert_called_once_with(
        **TARGET,
        LifecycleConfiguration={"Rules": after["Rules"]},
        TransitionDefaultMinimumObjectSize=after["TransitionDefaultMinimumObjectSize"],
    )
    assert before["Rules"][0]["Expiration"] == {"Days": 90}


@pytest.mark.parametrize("drift", ["prefix", "tag", "rule", "region", "owner_tags", "versioning"])
def test_never_write_over_unexpected_configuration(tmp_path, drift):
    s3 = archive()
    rules = s3.get_bucket_lifecycle_configuration.return_value["Rules"]
    if drift == "prefix":
        rules[0]["Filter"]["And"]["Prefix"] = ""
    if drift == "tag":
        rules[0]["Filter"]["And"]["Tags"][0]["Value"] = "true"
    if drift == "rule":
        rules.append({"ID": "unknown"})
    if drift == "region":
        s3.get_bucket_location.return_value = {"LocationConstraint": "us-east-1"}
    if drift == "owner_tags":
        s3.get_bucket_tagging.return_value = {"TagSet": []}
    if drift == "versioning":
        s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
    with pytest.raises(ValueError):
        reconcile(s3, TARGET, TODAY, tmp_path)
    s3.put_bucket_lifecycle_configuration.assert_not_called()
    s3.get_paginator.assert_not_called()


def test_concurrent_change_during_list_blocks_update(tmp_path, monkeypatch):
    from copy import deepcopy

    s3 = archive()
    monkeypatch.setattr(budget, "inventory", lambda *_: dict.fromkeys(range(1, 91), 0.556 / 90))
    before = s3.get_bucket_lifecycle_configuration.return_value
    changed = deepcopy(before)
    changed["Rules"][0]["Expiration"]["Days"] = 180
    s3.get_bucket_lifecycle_configuration.side_effect = [before, changed]
    with pytest.raises(ValueError):
        budget.reconcile(s3, TARGET, TODAY, tmp_path)
    s3.put_bucket_lifecycle_configuration.assert_not_called()


def test_service_role_is_bucket_only_and_read_only_in_preview(monkeypatch):
    import json

    sts = Mock()
    sts.get_federation_token.return_value = {
        "Credentials": {"AccessKeyId": "test", "SecretAccessKey": "test", "SessionToken": "test"}
    }
    monkeypatch.setattr(budget.boto3, "client", Mock(return_value=sts))
    for apply in (False, True):
        budget.limited_s3(sts, "test", apply)
        policy = json.loads(sts.get_federation_token.call_args.kwargs["Policy"])
        (statement,) = policy["Statement"]
        assert statement["Resource"] == "arn:aws:s3:::test"
        assert ("s3:PutLifecycleConfiguration" in statement["Action"]) == apply
        assert all("Object" not in action and "*" not in action for action in statement["Action"])


def test_failure_alert_contains_no_raw_errors_or_credentials(monkeypatch, tmp_path):
    client = Mock()
    client.get_caller_identity.return_value = {"Account": TARGET["ExpectedBucketOwner"]}
    monkeypatch.setattr(budget.boto3, "client", Mock(return_value=client))
    monkeypatch.setattr(budget, "limited_s3", Mock(side_effect=PermissionError("secret")))
    monkeypatch.setattr(budget, "active_bucket", lambda: TARGET["Bucket"])
    topic = "arn:aws:sns:us-west-2:123456789012:ops"
    assert budget.run("test", topic, None) == 1
    client.publish.assert_not_called()
    assert budget.run("test", topic, tmp_path) == 1
    client.publish.assert_called_once()
    assert "secret" not in str(client.publish.call_args)


def test_archive_migration_requires_a_new_review(monkeypatch, tmp_path):
    client = Mock()
    client.get_caller_identity.return_value = {"Account": TARGET["ExpectedBucketOwner"]}
    monkeypatch.setattr(budget.boto3, "client", Mock(return_value=client))
    monkeypatch.setattr(budget, "active_bucket", lambda: "different")
    topic = "arn:aws:sns:us-west-2:123456789012:ops"
    assert budget.run("test", topic, tmp_path) == 1
    client.get_federation_token.assert_not_called()


def test_rejected_write_is_retriable_and_backup_is_preserved(monkeypatch, tmp_path):
    import json
    from copy import deepcopy

    s3 = archive()
    monkeypatch.setattr(budget, "inventory", lambda *_: dict.fromkeys(range(1, 91), 0.556 / 90))
    before = s3.get_bucket_lifecycle_configuration.return_value
    after = deepcopy(before)
    after["Rules"][0]["Expiration"]["Days"] = 800
    s3.get_bucket_lifecycle_configuration.side_effect = [before, before, before, before, after]
    s3.put_bucket_lifecycle_configuration.side_effect = [PermissionError, None]
    with pytest.raises(PermissionError):
        reconcile(s3, TARGET, TODAY, tmp_path)
    assert json.loads((tmp_path / "last-change.json").read_text())["prior"] == before
    reconcile(s3, TARGET, TODAY, tmp_path)
    assert s3.put_bucket_lifecycle_configuration.call_count == 2


def test_already_at_floor_and_over_budget_reports_failure_without_retiring_more(
    tmp_path, monkeypatch
):
    s3 = archive()
    monkeypatch.setattr(budget, "inventory", lambda *_: {1: 2.5, 2: 3.0})
    with pytest.raises(RuntimeError, match="minimum retention"):
        reconcile(s3, TARGET, TODAY, tmp_path)
    s3.put_bucket_lifecycle_configuration.assert_not_called()
