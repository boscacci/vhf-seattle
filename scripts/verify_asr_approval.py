"""Verify one release authorization for the exact dev-tested artifact."""

import json
import sys
from datetime import datetime
from pathlib import Path

approval_path, tag, commit, digest, smoke_path = sys.argv[1:]
a = json.loads(Path(approval_path).read_text())
s = json.loads(Path(smoke_path).read_text())
expected = {"release_tag": tag, "commit": commit, "artifact_sha256": digest, "environment": "prod"}
if any(a.get(k) != v for k, v in expected.items()):
    raise ValueError("approval does not select this exact artifact and production environment")
manual_approval = (
    a.get("approval_kind") == "human"
    and a.get("dev_manually_smoke_tested") is True
    and a.get("manual_dev_smoke_waived", False) is False
)
authorization = a.get("authorization")
explicit_waiver = (
    a.get("approval_kind") == "explicit_waiver"
    and a.get("dev_manually_smoke_tested") is False
    and a.get("manual_dev_smoke_waived") is True
    and isinstance(authorization, str)
    and bool(authorization.strip())
)
approved_by = a.get("approved_by")
if (
    not isinstance(approved_by, str)
    or not approved_by.strip()
    or not (manual_approval or explicit_waiver)
):
    raise ValueError("one human approval or an explicit manual dev smoke-test waiver is required")
if datetime.fromisoformat(a["approved_at"].replace("Z", "+00:00")).tzinfo is None:
    raise ValueError("approval timestamp requires a timezone")
if (
    s.get("commit") != commit
    or s.get("artifact_sha256") != digest
    or s.get("dev_playwright_passed") is not True
):
    raise ValueError("artifact has not passed dev Playwright")
