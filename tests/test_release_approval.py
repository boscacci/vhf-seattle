import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("changes", "accepted"),
    [
        ({}, True),
        (
            {"approval_kind": "human", "dev_manually_smoke_tested": True,
             "manual_dev_smoke_waived": False},
            True,
        ),
        ({"authorization": ""}, False),
        ({"manual_dev_smoke_waived": False}, False),
        ({"dev_manually_smoke_tested": True}, False),
        ({"approval_kind": "human"}, False),
        ({"approved_by": " "}, False),
        ({"release_tag": "v0.12.1"}, False),
        ({"artifact_sha256": "3" * 64}, False),
    ],
)
def test_explicit_release_waiver_is_bound_to_the_dev_tested_artifact(
    tmp_path: Path, changes: dict, accepted: bool
) -> None:
    tag = "v0.12.0"
    commit = "1" * 40
    digest = "2" * 64
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({
        "release_tag": tag,
        "commit": commit,
        "artifact_sha256": digest,
        "environment": "prod",
        "approval_kind": "explicit_waiver",
        "approved_by": "release operator",
        "approved_at": "2026-12-08T23:52:42+00:00",
        "dev_manually_smoke_tested": False,
        "manual_dev_smoke_waived": True,
        "authorization": f"I explicitly waive manual dev testing for {tag}",
        **changes,
    }))
    smoke = tmp_path / "dev-smoke.json"
    smoke.write_text(json.dumps({
        "commit": commit, "artifact_sha256": digest, "dev_playwright_passed": True,
    }))

    command = [sys.executable, "scripts/verify_asr_approval.py", str(approval), tag, commit, digest]
    command.append(str(smoke))
    result = subprocess.run(command, capture_output=True, text=True, check=False)

    assert (result.returncode == 0) is accepted, result.stderr

    if accepted:
        smoke.write_text(json.dumps({
            "commit": commit, "artifact_sha256": digest, "dev_playwright_passed": False,
        }))
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        assert result.returncode != 0
        assert "artifact has not passed dev Playwright" in result.stderr
