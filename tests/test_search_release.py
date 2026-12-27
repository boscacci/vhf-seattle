"""Exercise the narrow production promotion using an isolated release tree."""

import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("outcome", ["missing-approval", "failed-health", "ok"])
def test_search_promotion_is_scoped_and_recoverable(tmp_path, outcome):
    repo = tmp_path / "repo"
    repo.mkdir()
    files = [
        "scripts/talkingboats_warm_search.sh",
        "scripts/refresh_lexical_analysis.sh",
        "src/talkingboats/clip_search.py",
        "src/talkingboats/security.py",
    ]
    home = tmp_path / "home"
    runtime = home / "repos/elliott-bay-vhf/.runtime/live-ais-deploy"
    for name in files:
        for root, text in [(repo, "new"), (runtime, "prior")]:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
    (runtime / "scripts/talkingboats_lan_address.sh").write_text("echo 127.0.0.1\n")
    for name in ("scripts/release_search.sh", "scripts/verify_asr_approval.py"):
        shutil.copyfile(name, repo / name)
    bin_dir = home / "miniforge3/envs/dell/bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "python").symlink_to(sys.executable)
    calls = tmp_path / "calls"
    for name, body in {
        "systemctl": 'echo "$*" >> "$CALLS"',
        "curl": 'test "$OUTCOME" != failed-health',
    }.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body + "\n")
        (bin_dir / name).chmod(0o755)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args], cwd=repo
        )

    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "fixture")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    commit = git("rev-parse", "HEAD").decode().strip()
    git("tag", "-a", "v1.0.1", "-m", "fixture")
    candidate = home / ".local/share/talkingboats/release-candidates/asr" / commit
    candidate.mkdir(parents=True)
    archive = git("archive", "--format=tar.gz", "HEAD")
    digest = hashlib.sha256(archive).hexdigest()
    (candidate / "release.tar.gz").write_bytes(archive)
    (candidate / "artifact.sha256").write_text(digest)
    identity = {"commit": commit, "artifact_sha256": digest}
    (candidate / "dev-smoke.json").write_text(
        json.dumps({**identity, "dev_playwright_passed": True})
    )
    approval = tmp_path / "approval.json"
    if outcome != "missing-approval":
        approval.write_text(
            json.dumps(
                {
                    **identity,
                    "release_tag": "v1.0.1",
                    "environment": "prod",
                    "approval_kind": "human",
                    "approved_by": "owner",
                    "approved_at": "2026-01-01T00:00:00Z",
                    "dev_manually_smoke_tested": True,
                }
            )
        )
    result = subprocess.run(
        ["bash", "scripts/release_search.sh", "v1.0.1", str(approval)],
        cwd=repo,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "HOME": str(home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "OUTCOME": outcome,
        },
    )
    assert (result.returncode == 0) == (outcome == "ok"), result.stderr
    for name in files:
        assert (runtime / name).read_text() == ("new" if outcome == "ok" else "prior")
    if outcome == "missing-approval":
        assert not calls.exists()
    else:
        assert "restart talkingboats-api.service" in calls.read_text()
        assert "transcriber" not in calls.read_text()
