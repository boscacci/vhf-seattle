import os
import subprocess
from pathlib import Path


def test_optiplex_ci_runs_only_trusted_repository_code() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "self-hosted" in workflow
    assert "optiplex" in workflow
    assert "vhf-seattle" in workflow
    assert "github.event.pull_request.head.repo.full_name == github.repository" in workflow
    assert "ref: ${{ github.event.pull_request.head.sha || github.sha }}" in workflow
    assert "run: scripts/test_repository.sh" in workflow
    assert "pytest -q" in Path("scripts/test_repository.sh").read_text()
    assert "conda run --no-capture-output -n dell ruff check ." in workflow
    assert "deploy-dev:" in workflow
    assert "needs: validate" in workflow
    assert "release-candidates/performance/${GITHUB_SHA}" in workflow
    assert "apply_optiplex_performance_release.sh\" dev" in workflow
    assert "TALKINGBOATS_PERFORMANCE_SMOKE_BASE_URL: https://dev.seattleboatradio.com" in workflow


def test_performance_release_promotes_dev_tested_artifact_after_one_approval() -> None:
    workflow = Path(".github/workflows/deploy-performance-dashboard.yml").read_text(
        encoding="utf-8"
    )

    assert "workflow_dispatch:" in workflow
    assert "release_tag:" in workflow
    assert "validate-release:" in workflow
    assert "needs: validate-release" in workflow
    assert 'test "${GITHUB_REF}" = "refs/heads/main"' in workflow
    assert '[[ "${RELEASE_TAG}" =~ ^v[0-9]+\\.[0-9]+\\.[0-9]+$ ]]' in workflow
    assert "environment: production" in workflow
    assert "production-break-glass" not in workflow
    assert 'test "$(git cat-file -t "${RELEASE_TAG}")" = "tag"' in workflow
    assert "release-candidates/performance/${GITHUB_SHA}" in workflow
    assert "performance-release.sha256" in workflow
    assert "apply_optiplex_performance_release.sh\" prod" in workflow
    assert 'scripts/deploy_static_shell.sh prod "${release_root}/public-site"' in workflow
    assert "TALKINGBOATS_PERFORMANCE_SMOKE_BASE_URL: https://seattleboatradio.com" in workflow


def test_performance_release_is_scoped_recorded_and_rolls_back_services() -> None:
    script = Path("scripts/apply_optiplex_performance_release.sh").read_text(
        encoding="utf-8"
    )

    assert "release commit must be a full lowercase Git SHA" in script
    assert "release artifact sha256 must be a full lowercase digest" in script
    assert "zzz-ci-performance-release.conf" in script
    assert "previous-live_radio_proxy.py" in script
    assert "rollback_dev" in script
    assert "rollback_prod" in script
    assert "talkingboats-live-radio-proxy.service" in script
    assert "talkingboats-public-live-radio-proxy.service" in script
    assert "release-artifact-sha256" in script
    assert ".hosts[0].thermal.sensorCount >= 2" in script


def test_break_glass_workflow_deploys_the_checked_out_commit() -> None:
    workflow = Path(".github/workflows/deploy-pi-break-glass.yml").read_text(
        encoding="utf-8"
    )

    assert "workflow_dispatch:" in workflow
    assert "confirm_break_glass" in workflow
    assert "production-break-glass" in workflow
    assert "github.sha" in workflow
    assert "scripts/deploy_pi_capture_health.sh" in workflow
    assert "TALKINGBOATS_RELEASE_COMMIT" in workflow


def test_static_shell_break_glass_deploys_main_and_smokes_real_production_ais() -> None:
    workflow = Path(".github/workflows/deploy-static-shell-break-glass.yml").read_text(
        encoding="utf-8"
    )

    assert "workflow_dispatch:" in workflow
    assert "confirm_break_glass" in workflow
    assert "production-break-glass" in workflow
    assert 'git merge-base --is-ancestor "${GITHUB_SHA}" origin/main' in workflow
    assert 'git switch -C main "${GITHUB_SHA}"' in workflow
    assert "conda run --no-capture-output -n dell pytest -q" in workflow
    assert "npm ci --ignore-scripts" in workflow
    assert 'echo "/home/rob/.local/bin" >> "${GITHUB_PATH}"' in workflow
    assert 'echo "/snap/aws-cli/current/bin" >> "${GITHUB_PATH}"' in workflow
    assert "/home/rob/.local/bin/tofu version" in workflow
    assert "/snap/aws-cli/current/bin/aws --version" in workflow
    assert "scripts/deploy_static_shell.sh prod public-site" in workflow
    assert "TALKINGBOATS_AIS_SMOKE_BASE_URL: https://seattleboatradio.com" in workflow
    assert "npm run smoke:ais" in workflow


def test_production_alert_reconciliation_is_scoped_and_approval_gated() -> None:
    workflow = Path(".github/workflows/reconcile-production-alerts.yml").read_text(
        encoding="utf-8"
    )

    assert "workflow_dispatch:" in workflow
    assert "environment: production" in workflow
    assert 'test "$(git rev-parse origin/main)" = "${GITHUB_SHA}"' in workflow
    assert "aws_cloudwatch_metric_alarm.prod_clip_freshness" in workflow
    assert "-out=\"${RUNNER_TEMP}/prod-clip-alert.tfplan\"" in workflow
    assert "tofu show -json" in workflow
    assert '$changed == [] or $changed ==' in workflow
    assert 'actions_enabled == false' in workflow
    assert "tofu apply -input=false" in workflow
    assert "talkingboats-talkingboats-prod-public-manifest-stale" in workflow
    assert "talkingboats-talkingboats-prod-public-clips-stale" in workflow


def test_pi_capture_health_deploy_is_scoped_and_records_release_identity() -> None:
    deploy = Path("scripts/deploy_pi_capture_health.sh").read_text(encoding="utf-8")
    apply_release = Path("scripts/apply_pi_capture_health_release.sh").read_text(
        encoding="utf-8"
    )

    assert "deploy/pi/live-radio/talkingboats-pi-healthcheck" in deploy
    assert "deploy/pi/live-radio/talkingboats-reset-voice-sdr" in deploy
    assert "deploy/systemd/talkingboats-profile-capture.service.example" in deploy
    assert "scripts/apply_pi_capture_health_release.sh" in deploy
    assert "TALKINGBOATS_RELEASE_COMMIT" in deploy
    assert "talkingboats-profile-capture.service" in apply_release
    assert "talkingboats-reset-voice-sdr" in apply_release
    assert "talkingboats-profile-capture.service.example" in apply_release
    assert "talkingboats-ais-catcher.service" not in apply_release
    assert "talkingboats-ais-forwarder.service" not in apply_release
    assert "release-commit" in apply_release
    assert ".break-glass-${release_commit}" in apply_release


def test_pi_capture_health_release_updates_only_scoped_runtime(tmp_path: Path) -> None:
    release_root = tmp_path / "artifact"
    healthcheck_source = (
        release_root / "deploy" / "pi" / "live-radio" / "talkingboats-pi-healthcheck"
    )
    healthcheck_source.parent.mkdir(parents=True)
    healthcheck_source.write_text("#!/usr/bin/env bash\necho new-healthcheck\n", encoding="utf-8")
    reset_source = (
        release_root / "deploy" / "pi" / "live-radio" / "talkingboats-reset-voice-sdr"
    )
    reset_source.write_text("#!/usr/bin/env bash\necho reset-voice-sdr\n", encoding="utf-8")
    capture_unit_source = (
        release_root / "deploy" / "systemd" / "talkingboats-profile-capture.service.example"
    )
    capture_unit_source.parent.mkdir(parents=True)
    capture_unit_source.write_text("[Service]\nExecStart=/new-capture\n", encoding="utf-8")

    target_healthcheck = tmp_path / "opt" / "talkingboats-pi-healthcheck"
    target_healthcheck.parent.mkdir(parents=True)
    target_healthcheck.write_text("#!/usr/bin/env bash\necho old-healthcheck\n", encoding="utf-8")
    target_reset = tmp_path / "opt" / "talkingboats-reset-voice-sdr"
    target_reset.write_text("#!/usr/bin/env bash\necho old-reset\n", encoding="utf-8")
    target_capture_unit = tmp_path / "etc" / "talkingboats-profile-capture.service"
    target_capture_unit.parent.mkdir(parents=True)
    target_capture_unit.write_text("[Service]\nExecStart=/old-capture\n", encoding="utf-8")
    icecast_config = tmp_path / "etc" / "icecast.xml"
    icecast_config.parent.mkdir(parents=True, exist_ok=True)
    icecast_config.write_text(
        "<icecast><limits><source-timeout>300</source-timeout></limits></icecast>\n",
        encoding="utf-8",
    )
    release_base = tmp_path / "releases"
    command_log = tmp_path / "systemctl.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text(
        "#!/usr/bin/env bash\n"
        "[[ \"${1:-}\" == -u ]] && { echo 0; exit 0; }\n"
        "exec /usr/bin/id \"$@\"\n",
        encoding="utf-8",
    )
    (bin_dir / "systemctl").write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {command_log}\nexit 0\n",
        encoding="utf-8",
    )
    (bin_dir / "id").chmod(0o755)
    (bin_dir / "systemctl").chmod(0o755)

    commit = "a" * 40
    result = subprocess.run(
        ["bash", "scripts/apply_pi_capture_health_release.sh", str(release_root)],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TALKINGBOATS_RELEASE_COMMIT": commit,
            "TALKINGBOATS_RELEASE_SHA256": "b" * 64,
            "TALKINGBOATS_PI_HEALTHCHECK_PATH": str(target_healthcheck),
            "TALKINGBOATS_PI_RESET_VOICE_SDR_PATH": str(target_reset),
            "TALKINGBOATS_PI_CAPTURE_UNIT_PATH": str(target_capture_unit),
            "TALKINGBOATS_ICECAST_CONFIG_PATH": str(icecast_config),
            "TALKINGBOATS_PI_RELEASE_ROOT": str(release_base),
        },
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "<source-timeout>90000</source-timeout>" in icecast_config.read_text()
    assert "new-healthcheck" in target_healthcheck.read_text()
    assert "reset-voice-sdr" in target_reset.read_text()
    assert "ExecStart=/new-capture" in target_capture_unit.read_text()
    assert (release_base / commit / "release-commit").read_text().strip() == commit
    commands = command_log.read_text(encoding="utf-8")
    assert "reload icecast2.service" in commands
    assert "restart talkingboats-profile-capture.service" in commands
    stop_timer = commands.index("stop talkingboats-pi-healthcheck.timer")
    restart_capture = commands.index("restart talkingboats-profile-capture.service")
    start_health = commands.index("start talkingboats-pi-healthcheck.service")
    start_timer = commands.index("start talkingboats-pi-healthcheck.timer")
    assert stop_timer < restart_capture < start_health < start_timer
    assert "talkingboats-ais" not in commands


def test_asr_release_runs_one_resident_worker_and_restores_schedule_on_rollback():
    config = Path(
        "deploy/systemd/overrides/talkingboats-uploaded-clip-transcriber.service.d/zzzz-asr-continuous.conf"
    ).read_text()
    assert "Type=simple" in config
    assert "--poll-seconds 5 --limit 5 --cpu-threads 6 --workers 1" in config
    assert "--once" not in config
    assert "CPUQuota=300%" in config
    assert "CPUWeight=10" in config
    assert "Nice=10" in config
    assert "Restart=on-failure" in config
    script = Path("scripts/release_asr_feedback.sh").read_text()
    production = script[script.index('  runtime="${HOME}/repos') :]
    assert "zzzz-asr-continuous.conf" in production
    assert "disable talkingboats-uploaded-clip-transcriber.timer" in production
    assert "enable talkingboats-uploaded-clip-transcriber.service" in production
    assert "start --no-block talkingboats-uploaded-clip-transcriber.service" in production
    assert "timer_was_enabled" in production and "worker_was_enabled" in production


def test_dev_deployment_warms_private_search_before_browser_smoke():
    release = Path("scripts/release_asr_feedback.sh").read_text()
    ready = release.index("http://127.0.0.1:8035/healthz")
    warm = release.index("http://127.0.0.1:8035/api/clips/search?")
    assert ready < warm < release.index("scripts/asr_browser_smoke.mjs")
    assert "TALKINGBOATS_SEARCH_WARM_TIMEOUT_SECONDS=90" in release[ready:warm]
    assert "talkingboats_warm_search.sh" in release[warm:]
    assert 'talkingboats_warm_search.sh" --required' in release[warm:]
