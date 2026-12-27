"""Search warm-up must not take a healthy ingest service down."""

import os
import subprocess

import pytest


@pytest.mark.parametrize(
    ("health", "search", "required", "success", "event", "requests"),
    [
        (0, 0, False, True, "status=ok", ["health", "search"]),
        (0, 28, False, True, "status=degraded", ["health", "search"]),
        (0, 22, False, True, "status=degraded", ["health", "search"]),
        (7, 0, False, False, "status=unavailable", ["health"]),
        (0, 28, True, False, "status=failed", ["search"]),
        (0, 0, True, True, "status=ok", ["search"]),
    ],
)
def test_search_failure_only_blocks_required_checks(
    tmp_path, health, search, required, success, event, requests
):
    curl = tmp_path / "curl"
    curl.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        f'  *healthz*) echo health >> "$CALLS"; exit {health};;\n'
        f'  *) echo search >> "$CALLS"; exit {search};;\nesac\n'
    )
    curl.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["bash", "scripts/talkingboats_warm_search.sh", *(["--required"] if required else [])],
        capture_output=True,
        text=True,
        timeout=3,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "TALKINGBOATS_SEARCH_WARM_URL": "http://127.0.0.1:8035/api/clips/search?q=test",
        },
    )
    assert (result.returncode == 0) == success
    assert event in result.stdout + result.stderr
    assert calls.read_text().splitlines() == requests
