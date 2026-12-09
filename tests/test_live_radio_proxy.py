from __future__ import annotations

import asyncio
import re
import sqlite3
import subprocess
import threading
from pathlib import Path

import httpx
from fastapi import HTTPException

import talkingboats.live_radio_proxy as live_radio_proxy
from talkingboats.live_radio_proxy import (
    ChannelPreset,
    PerformanceHistoryStore,
    ProxySettings,
    RetuneRequest,
    RetuneResult,
    _audio_iterator_for_stream,
    _disk_snapshots,
    _iter_upstream_audio,
    _pi_performance_snapshot,
    collect_performance_snapshot,
    create_app,
)


def test_proxy_static_shell_assets_are_not_cached() -> None:
    response = _run(_asgi_get(create_app(ProxySettings()), "/assets/app.js"))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"
    assert "/api/clips/recent" in response.text
    assert "/api/live/current.mp3" in response.text


def test_visitor_analytics_config_is_independent_of_dev_shell_and_validates_output(
    tmp_path: Path,
) -> None:
    shell = tmp_path / "shell"
    shell.mkdir()
    config = tmp_path / "rum.json"
    path = "/assets/rum-config.json"
    monitor_id = "aabbccdd-1234-4567-9876-001122334455"
    app = create_app(
        ProxySettings(
            tailnet_dev_routes_enabled=True,
            static_shell_dir=str(shell),
            visitor_analytics_config_path=str(config),
        )
    )

    assert _run(_asgi_get(app, path)).status_code == 404
    config.write_text('{"monitorId": "bad", "sessionSampleRate": 1}')
    assert _run(_asgi_get(app, path)).status_code == 404
    config.write_text(
        f'{{"monitorId": "{monitor_id}", "sessionSampleRate": 1, "extra": "discarded"}}'
    )
    public_app = create_app(
        ProxySettings(static_shell_dir=str(shell), visitor_analytics_config_path=str(config))
    )
    assert _run(_asgi_get(public_app, path)).status_code == 404
    assert _run(_asgi_get(app, path, headers={"Host": "seattleboatradio.com"})).status_code == 403
    headers = {"Host": "dev.seattleboatradio.com", "X-TalkingBoats-Tailnet-Dev": "1"}
    response = _run(_asgi_get(app, path, headers=headers))
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"monitorId": monitor_id, "sessionSampleRate": 1}


def test_visitor_stats_are_available_only_on_the_tailnet_dev_proxy(monkeypatch) -> None:
    from talkingboats.visitor_stats import VisitorStatsCache

    path = "/api/visitor-stats"
    snapshot = {
        "generatedAt": "2026-12-09T02:37:00+00:00",
        "stale": False,
        "days": [{"date": "2026-12-09", "pageViews": 5}],
    }
    monkeypatch.setattr(VisitorStatsCache, "get", lambda _: snapshot)
    dev = create_app(ProxySettings(tailnet_dev_routes_enabled=True))
    prod = create_app(ProxySettings())
    headers = {"Host": "dev.seattleboatradio.com", "X-TalkingBoats-Tailnet-Dev": "1"}

    assert _run(_asgi_get(prod, path, headers=headers)).status_code == 404
    unauthorized = _run(_asgi_get(dev, path, headers={"Host": "dev.seattleboatradio.com"}))
    assert unauthorized.status_code == 403
    response = _run(_asgi_get(dev, path, headers=headers))
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == snapshot

    monkeypatch.setattr(VisitorStatsCache, "get", lambda _: None)
    response = _run(_asgi_get(dev, path, headers=headers))
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"


def test_proxy_root_serves_clip_console() -> None:
    response = _run(_asgi_get(create_app(ProxySettings()), "/"))

    assert response.status_code == 200
    assert "Elliott Bay VHF" in response.text
    assert "live-audio" in response.text
    assert "bay-map" not in response.text


def test_proxy_serves_static_shell_for_linkable_map_alias() -> None:
    app = create_app(ProxySettings())

    response = _run(_asgi_get(app, "/map"))
    slash_response = _run(_asgi_get(app, "/map/"))

    assert response.status_code == 200
    assert slash_response.status_code == 200
    assert "Elliott Bay VHF" in response.text
    assert "Elliott Bay VHF" in slash_response.text


def test_proxy_current_live_stream_uses_first_available_mount() -> None:
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if str(request.url) == "http://pi.test/talkingboats-live.mp3":
            return httpx.Response(404)
        if str(request.url) == "http://pi.test/talkingboats-14.mp3":
            return httpx.Response(200, content=b"mp3-data")
        raise AssertionError(f"unexpected URL: {request.url}")

    app = create_app(
        ProxySettings(
            stream_urls=(
                "http://pi.test/talkingboats-live.mp3",
                "http://pi.test/talkingboats-14.mp3",
            )
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/live/current.mp3"))

    assert response.status_code == 200
    assert response.content == b"mp3-data"
    assert response.headers["cache-control"] == "no-store"
    assert requests == [
        "http://pi.test/talkingboats-live.mp3",
        "http://pi.test/talkingboats-14.mp3",
        "http://pi.test/talkingboats-14.mp3",
    ]


def test_proxy_upstream_stream_yields_small_chunks_for_live_audio() -> None:
    chunk_sizes = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        async def aiter_bytes(self, chunk_size=None):
            chunk_sizes.append(chunk_size)
            yield b"mp3-frame"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class FakeClient:
        def stream(self, method: str, url: str):
            assert method == "GET"
            assert url == "http://pi.test/talkingboats-13.mp3"
            return FakeResponse()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    async def collect() -> list[bytes]:
        chunks = []
        async for chunk in _iter_upstream_audio(
            "http://pi.test/talkingboats-13.mp3",
            lambda: FakeClient(),
        ):
            chunks.append(chunk)
        return chunks

    assert _run(collect()) == [b"mp3-frame"]
    assert chunk_sizes == [1024]


def test_proxy_lists_live_channels_without_upstream_urls() -> None:
    app = create_app(
        ProxySettings(
            channel_stream_urls={
                "13": ("http://pi.test/talkingboats-13.mp3",),
                "14": ("http://pi.test/talkingboats-live.mp3",),
            }
        )
    )

    response = _run(_asgi_get(app, "/api/live/channels"))

    assert response.status_code == 200
    assert response.json() == {
        "defaultChannel": "14",
        "channels": [
            {
                "channel": "13",
                "recorded": True,
                "label": "Bridge-to-bridge",
                "frequencyMhz": "156.650",
                "streamPath": "/api/live/13/current.mp3",
                "statusPath": "/api/live/13/status",
            },
            {
                "channel": "14",
                "recorded": True,
                "label": "VTS / Seattle Traffic",
                "frequencyMhz": "156.700",
                "streamPath": "/api/live/14/current.mp3",
                "statusPath": "/api/live/14/status",
            },
        ],
    }
    assert "http://pi.test" not in response.text


def test_proxy_default_live_channels_include_distress_calling_mount() -> None:
    app = create_app(ProxySettings())

    response = _run(_asgi_get(app, "/api/live/channels"))

    assert response.status_code == 200
    channels = {channel["channel"]: channel for channel in response.json()["channels"]}
    assert channels["16"] == {
        "channel": "16",
        "recorded": True,
        "label": "Distress / Calling",
        "frequencyMhz": "156.800",
        "streamPath": "/api/live/16/current.mp3",
        "statusPath": "/api/live/16/status",
    }
    assert "192.168.1.114" not in response.text


def test_proxy_default_live_channels_match_balanced_voice_net_mounts() -> None:
    app = create_app(ProxySettings())

    response = _run(_asgi_get(app, "/api/live/channels"))

    assert response.status_code == 200
    channels = {channel["channel"]: channel for channel in response.json()["channels"]}
    from talkingboats.channel_metadata import ACTIVE_CAPTURE_CHANNELS, LIVE_STREAM_CHANNELS

    assert set(channels) == set(LIVE_STREAM_CHANNELS)
    assert {c for c, row in channels.items() if row["recorded"]} == set(ACTIVE_CAPTURE_CHANNELS)
    assert not channels["06"]["recorded"]
    assert channels["14"]["streamPath"] == "/api/live/14/current.mp3"
    assert channels["66A"]["frequencyMhz"] == "156.325"
    assert channels["78A"]["statusPath"] == "/api/live/78A/status"
    assert channels["16"]["label"] == "Distress / Calling"
    assert channels["78A"]["streamPath"] == "/api/live/78A/current.mp3"
    assert "192.168.1.114" not in response.text


def test_proxy_channel_live_stream_uses_requested_mount() -> None:
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if str(request.url) == "http://pi.test/talkingboats-13.mp3":
            return httpx.Response(200, content=b"vhf-13-audio")
        if str(request.url) == "http://pi.test/talkingboats-live.mp3":
            return httpx.Response(200, content=b"vhf-14-audio")
        raise AssertionError(f"unexpected URL: {request.url}")

    app = create_app(
        ProxySettings(
            channel_stream_urls={
                "13": ("http://pi.test/talkingboats-13.mp3",),
                "14": ("http://pi.test/talkingboats-live.mp3",),
            }
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/live/13/current.mp3"))

    assert response.status_code == 200
    assert response.content == b"vhf-13-audio"
    assert response.headers["cache-control"] == "no-store"
    assert requests == [
        "http://pi.test/talkingboats-13.mp3",
        "http://pi.test/talkingboats-13.mp3",
    ]


def test_proxy_uses_dsp_iterator_only_when_requested() -> None:
    raw = _audio_iterator_for_stream(
        "http://pi.test/talkingboats-13.mp3",
        dsp=None,
        settings=ProxySettings(),
        client_factory=lambda: None,
    )
    enhanced = _audio_iterator_for_stream(
        "http://pi.test/talkingboats-13.mp3",
        dsp="warm_voice",
        settings=ProxySettings(ffmpeg_path="ffmpeg"),
        client_factory=lambda: None,
    )

    assert raw.ag_code.co_name == "_iter_upstream_audio"
    assert enhanced.ag_code.co_name == "_iter_dsp_audio"


def test_proxy_channel_live_status_reports_requested_channel() -> None:
    app = create_app(
        ProxySettings(
            channel_stream_urls={
                "13": ("http://pi.test/talkingboats-13.mp3",),
                "14": ("http://pi.test/talkingboats-live.mp3",),
            }
        )
    )

    response = _run(_asgi_get(app, "/api/live/13/status"))

    assert response.status_code == 200
    assert response.json() == {
        "activeChannelId": "bridge_13",
        "channel": "13",
        "label": "Bridge-to-bridge",
        "frequencyMhz": "156.650",
        "streamDelaySeconds": {"minimum": 1, "maximum": 5},
    }


def test_proxy_live_status_reports_selected_stream_channel_and_allows_public_ui_origin() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "http://pi.test/talkingboats-live.mp3":
            return httpx.Response(200, content=b"mp3-data")
        if str(request.url) == "http://pi.test/current-status.json":
            return httpx.Response(
                200,
                json={
                    "channel": "14",
                    "frequencyHz": 156700000,
                    "label": "VTS / Seattle Traffic",
                },
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    app = create_app(
        ProxySettings(
            stream_urls=("http://pi.test/talkingboats-live.mp3",),
            receiver_status_url="http://pi.test/current-status.json",
            cors_origins=("https://seattleboatradio.com",),
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/api/live/status",
            headers={"Origin": "https://seattleboatradio.com"},
        )
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://seattleboatradio.com"
    assert response.json() == {
        "activeChannelId": "vts_14",
        "channel": "14",
        "label": "VTS / Seattle Traffic",
        "frequencyMhz": "156.700",
        "streamDelaySeconds": {"minimum": 1, "maximum": 5},
    }


def test_proxy_cors_allows_dev_hall_of_fame_post_preflight() -> None:
    app = create_app(
        ProxySettings(
            cors_origins=("https://dev.seattleboatradio.com",),
            tailnet_dev_routes_enabled=True,
        )
    )

    response = _run(
        _asgi_options(
            app,
            "/api/clips/features",
            headers={
                "Origin": "https://dev.seattleboatradio.com",
                "Access-Control-Request-Method": "POST",
            },
        )
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ("https://dev.seattleboatradio.com")
    assert "POST" in response.headers["access-control-allow-methods"]


def test_proxy_live_status_uses_receiver_status_when_audio_mount_is_missing() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "http://pi.test/current-status.json":
            return httpx.Response(
                200,
                json={
                    "channel": "14",
                    "frequencyHz": 156700000,
                    "label": "VTS / Seattle Traffic",
                },
            )
        raise AssertionError(f"status endpoint should not require stream probe: {request.url}")

    app = create_app(
        ProxySettings(
            stream_urls=("http://pi.test/talkingboats-live.mp3",),
            receiver_status_url="http://pi.test/current-status.json",
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/live/status"))

    assert response.status_code == 200
    assert response.json() == {
        "activeChannelId": "vts_14",
        "channel": "14",
        "label": "VTS / Seattle Traffic",
        "frequencyMhz": "156.700",
        "streamDelaySeconds": {"minimum": 1, "maximum": 5},
    }


def test_proxy_transcript_endpoint_forwards_json() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://transcriber.test/api/live-transcript"
        return httpx.Response(200, json={"status": "running", "entries": []})

    app = create_app(
        ProxySettings(
            transcript_url="http://transcriber.test/api/live-transcript",
            stream_url="http://pi.test:8000/talkingboats-live.mp3",
            enable_debug_endpoints=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/live-transcript"))

    assert response.status_code == 200
    assert response.json() == {"status": "running", "entries": []}


def test_proxy_recent_clips_endpoint_is_public_read_only() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://private-api.test/api/clips/recent?limit=5"
        assert "x-talkingboats-operator-token" not in request.headers
        return httpx.Response(200, json={"clips": [{"transcript": "hello"}]})

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/clips/recent?limit=5"))

    assert response.status_code == 200
    assert response.json() == {"clips": [{"transcript": "hello"}]}


def test_proxy_recent_clips_times_out_private_api_fast() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("stalled private API", request=request)

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            private_api_read_timeout_seconds=0.25,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/clips/recent?limit=5"))

    assert response.status_code == 504
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "private API unavailable"}


def test_proxy_clip_playback_refresh_endpoint_is_public_read_only() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert (
            str(request.url)
            == "http://private-api.test/api/clips/playback?channel=14&started_at=2026-05-20T19%3A12%3A00Z"
        )
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert "x-talkingboats-operator-token" not in request.headers
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Set-Cookie": "talkingboats_operator_token=private-token",
            },
            json={
                "channel": "14",
                "started_at": "2026-05-20T19:12:00Z",
                "playback_url": "https://s3.example.test/playback",
                "playback_expires_in_seconds": 300,
            },
        )

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/api/clips/playback?channel=14&started_at=2026-05-20T19%3A12%3A00Z",
            headers={
                "Authorization": "Bearer private-token",
                "Cookie": "talkingboats_operator_token=private-token",
            },
        )
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert "set-cookie" not in response.headers
    assert response.json()["playback_expires_in_seconds"] == 300


def test_proxy_clip_audio_endpoint_is_public_read_only() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith("http://private-api.test/api/clips/audio?"):
            assert str(request.url) == (
                "http://private-api.test/api/clips/audio?"
                "channel=14&started_at=2026-05-20T19%3A12%3A00Z"
            )
            assert "authorization" not in request.headers
            assert "cookie" not in request.headers
            assert "x-talkingboats-operator-token" not in request.headers
            return httpx.Response(
                307,
                headers={
                    "Location": (
                        "https://talkingboats-dev.s3.amazonaws.com/"
                        "raw/channel%3D14/example.mp3?signature=private"
                    ),
                    "Cache-Control": "no-store",
                    "Set-Cookie": "talkingboats_operator_token=private-token",
                },
            )
        assert request.url.host == "talkingboats-dev.s3.amazonaws.com"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        return httpx.Response(
            200,
            content=b"mp3-data",
            headers={"Content-Type": "audio/mpeg", "ETag": '"clip-etag"'},
        )

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/api/clips/audio?channel=14&started_at=2026-05-20T19%3A12%3A00Z",
            headers={
                "Authorization": "Bearer private-token",
                "Cookie": "talkingboats_operator_token=private-token",
            },
        )
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["etag"] == '"clip-etag"'
    assert "location" not in response.headers
    assert "set-cookie" not in response.headers
    assert response.content == b"mp3-data"


def test_proxy_clip_audio_rejects_non_s3_redirects() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            307,
            headers={"Location": "https://untrusted.example.test/private"},
        )

    app = create_app(
        ProxySettings(private_api_url="http://private-api.test"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/api/clips/audio?channel=14&started_at=2026-05-20T19%3A12%3A00Z",
        )
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "audio unavailable"}


def test_proxy_clip_audio_rejects_oversized_s3_responses(monkeypatch) -> None:
    monkeypatch.setattr(live_radio_proxy, "MAX_PROXIED_CLIP_AUDIO_BYTES", 4)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "private-api.test":
            return httpx.Response(
                307,
                headers={"Location": "https://talkingboats.s3.amazonaws.com/clip.mp3"},
            )
        return httpx.Response(200, content=b"12345", headers={"Content-Type": "audio/mpeg"})

    app = create_app(
        ProxySettings(private_api_url="http://private-api.test"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/api/clips/audio?channel=14&started_at=2026-05-20T19%3A12%3A00Z",
        )
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "audio unavailable"}


def test_proxy_lexical_analysis_endpoint_redirects_to_generated_public_asset() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected private API call: {request.url}")

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/analysis/lexical"))

    assert response.status_code == 307
    assert response.headers["location"] == "/analysis/lexical.json"
    assert response.headers["cache-control"] == "no-store"


def test_proxy_serves_generated_topic_cluster_plot(tmp_path: Path) -> None:
    public_site_dir = tmp_path / "site"
    analysis_dir = public_site_dir / "analysis"
    analysis_dir.mkdir(parents=True)
    (analysis_dir / "topic_clusters.html").write_text(
        "<html><body>generated topics</body></html>",
        encoding="utf-8",
    )

    app = create_app(ProxySettings(public_site_dir=str(public_site_dir)))

    response = _run(_asgi_get(app, "/analysis/topic_clusters.html"))

    assert response.status_code == 200
    assert response.text == "<html><body>generated topics</body></html>"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"
    assert response.headers["content-type"].startswith("text/html")


def test_proxy_serves_generated_public_manifest_and_recent_snapshot(tmp_path: Path) -> None:
    public_site_dir = tmp_path / "site"
    public_site_dir.mkdir()
    (public_site_dir / "public_manifest.json").write_text(
        '{"clips":[{"id":"fresh"}],"stats":{"clip_count":1}}\n',
        encoding="utf-8",
    )
    (public_site_dir / "recent_clips.json").write_text(
        '{"clips":[{"id":"fresh"}],"stats":{"clip_count":1}}\n',
        encoding="utf-8",
    )
    (public_site_dir / "operations.json").write_text(
        '{"lambda":{"invocations":589509},"dynamodb":{"readCapacityUnits":47286664.5}}\n',
        encoding="utf-8",
    )

    app = create_app(ProxySettings(public_site_dir=str(public_site_dir)))

    response = _run(_asgi_get(app, "/public_manifest.json"))
    snapshot_response = _run(_asgi_get(app, "/recent_clips.json"))
    operations_response = _run(_asgi_get(app, "/operations.json"))

    assert response.status_code == 200
    assert response.json() == {"clips": [{"id": "fresh"}], "stats": {"clip_count": 1}}
    assert snapshot_response.status_code == 200
    assert snapshot_response.json() == response.json()
    assert operations_response.status_code == 200
    assert operations_response.json()["lambda"]["invocations"] == 589_509
    assert response.headers["cache-control"] == "no-store"
    assert snapshot_response.headers["cache-control"] == "no-store"
    assert operations_response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"
    assert response.headers["content-type"].startswith("application/json")


def test_proxy_clip_search_endpoint_is_public_read_only() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == (
            "http://private-api.test/api/clips/search?q=barge&limit=5&recency=24h"
        )
        assert "x-talkingboats-operator-token" not in request.headers
        assert request.extensions["timeout"]["read"] == 17.0
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "query": "barge",
                "count": 1,
                "results": [{"channel": "14", "started_at": "2026-06-01T18:00:00Z"}],
            },
        )

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            clip_search_read_timeout_seconds=17.0,
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/api/clips/search?q=barge&limit=5&recency=24h"))

    assert response.status_code == 200
    assert response.json()["query"] == "barge"


def test_proxy_clip_search_timeout_has_a_dedicated_environment_override(monkeypatch) -> None:
    assert ProxySettings().clip_search_read_timeout_seconds == 25.0
    monkeypatch.setenv("TALKINGBOATS_PROXY_CLIP_SEARCH_READ_TIMEOUT_SECONDS", "22")

    settings = ProxySettings.from_env()

    assert settings.clip_search_read_timeout_seconds == 22.0
    assert settings.private_api_read_timeout_seconds == 30.0


def test_proxy_operator_session_endpoint_is_not_exposed() -> None:
    app = create_app(ProxySettings(private_api_url="http://private-api.test"))

    response = _run(_asgi_post(app, "/api/operator/session"))

    assert response.status_code in {404, 405}


def test_proxy_tailnet_dev_write_routes_are_disabled_by_default() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("public proxy must not forward tailnet-dev write routes")

    app = create_app(
        ProxySettings(private_api_url="http://private-api.test"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_post(
            app,
            "/api/clips/features",
            headers={
                "Host": "dev.seattleboatradio.com",
                "X-TalkingBoats-Tailnet-Dev": "1",
                "Content-Type": "application/json",
            },
            content=b'{"channel":"14"}',
        )
    )

    assert response.status_code in {404, 405}


def test_proxy_feature_clip_write_route_is_disabled_by_default() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("public proxy must not forward tailnet-dev feature routes")

    app = create_app(
        ProxySettings(private_api_url="http://private-api.test"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_post(
            app,
            "/api/clips/features",
            headers={
                "Host": "dev.seattleboatradio.com",
                "X-TalkingBoats-Tailnet-Dev": "1",
                "Content-Type": "application/json",
            },
            content=b'{"channel":"14","featured":true}',
        )
    )

    assert response.status_code in {404, 405}


def test_proxy_feature_clip_requires_tailnet_dev_proxy_marker() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("private API should not be reached without tailnet dev marker")

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_post(
            app,
            "/api/clips/features",
            headers={
                "Host": "dev.seattleboatradio.com",
                "Content-Type": "application/json",
            },
            content=b'{"channel":"14","featured":true}',
        )
    )

    assert response.status_code == 403


def test_proxy_feature_clip_forwards_tailnet_dev_request_and_strips_auth() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://private-api.test/api/clips/features"
        assert request.headers["content-type"] == "application/json"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert "x-talkingboats-operator-token" not in request.headers
        assert "x-talkingboats-tailnet-dev" not in request.headers
        assert request.content == b'{"channel":"14","featured":true}'
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Set-Cookie": "talkingboats_operator_token=private-token",
            },
            json={"status": "featured", "featured": True},
        )

    app = create_app(
        ProxySettings(
            private_api_url="http://private-api.test",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_post(
            app,
            "/api/clips/features",
            headers={
                "Host": "dev.seattleboatradio.com",
                "X-TalkingBoats-Tailnet-Dev": "1",
                "Content-Type": "application/json",
                "Authorization": "Bearer viewer-token",
                "Cookie": "talkingboats_operator_token=viewer-token",
                "X-TalkingBoats-Operator-Token": "viewer-token",
            },
            content=b'{"channel":"14","featured":true}',
        )
    )

    assert response.status_code == 200
    assert "set-cookie" not in response.headers
    assert response.json() == {"status": "featured", "featured": True}


def test_proxy_ais_catcher_viewer_is_public_read_only_and_public_safe() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://pi.test:8100/"
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert "x-talkingboats-operator-token" not in request.headers
        return httpx.Response(
            200,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Set-Cookie": "talkingboats_operator_token=private-token",
            },
            text="<html><head><title>AIS-catcher</title></head><body>map</body></html>",
        )

    app = create_app(
        ProxySettings(ais_catcher_base_url="http://pi.test:8100"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/ais-catcher/",
            headers={
                "Host": "seattleboatradio.com",
                "Authorization": "Bearer private-token",
                "Cookie": "talkingboats_operator_token=private-token",
            },
        )
    )

    assert response.status_code == 200
    assert '<base href="/ais-catcher/" />' in response.text
    assert "set-cookie" not in response.headers


def test_proxy_ais_catcher_root_unavailable_returns_retryable_html() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("receiver offline")

    app = create_app(
        ProxySettings(ais_catcher_base_url="http://pi.test:8100"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(_asgi_get(app, "/ais-catcher/", headers={"Host": "seattleboatradio.com"}))

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert "AIS receiver is temporarily unavailable" in response.text
    assert '<meta http-equiv="refresh" content="30">' in response.text
    assert "AIS-catcher viewer unavailable" not in response.text


def test_proxy_ais_catcher_subpaths_and_redirects_stay_under_dev_prefix() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://pi.test:8100/assets/app.js?v=1"
        return httpx.Response(
            302,
            headers={"Location": "/"},
        )

    app = create_app(
        ProxySettings(
            ais_catcher_base_url="http://pi.test:8100/",
            tailnet_dev_routes_enabled=True,
        ),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/ais-catcher/assets/app.js?v=1",
            headers={"Host": "dev.seattleboatradio.com"},
        )
    )

    assert response.status_code == 302
    assert response.headers["location"] == "/ais-catcher/"


def test_proxy_performance_endpoint_is_public_and_redacts_private_topology() -> None:
    legacy_home_role = "".join(("Opti", "Plex")) + " live proxy"

    def collector(_settings: ProxySettings) -> dict[str, object]:
        return {
            "status": "watch",
            "generatedAt": "2026-05-26T20:00:00Z",
            "host": {
                "role": legacy_home_role,
                "cpuCount": 8,
                "load": {"oneMinute": 3.1, "perCpu": 0.39, "status": "ok"},
                "memory": {"usedPercent": 62.5, "status": "ok"},
                "disks": [
                    {
                        "label": "system",
                        "usedPercent": 71.2,
                        "freeBytes": 123_000_000_000,
                        "status": "ok",
                    }
                ],
                "internalUrl": "http://192.168.1.23:8000/private",
            },
            "services": [
                {
                    "name": "talkingboats-live-radio-proxy",
                    "activeState": "active",
                    "memoryBytes": 55_000_000,
                    "status": "ok",
                }
            ],
        }

    app = create_app(
        ProxySettings(tailnet_dev_routes_enabled=True),
        performance_collector=collector,
    )

    dev_response = _run(
        _asgi_get(app, "/api/live/performance", headers={"Host": "dev.seattleboatradio.com"})
    )
    prod_response = _run(
        _asgi_get(app, "/api/live/performance", headers={"Host": "seattleboatradio.com"})
    )
    dev_origin_response = _run(
        _asgi_get(
            app,
            "/api/live/performance",
            headers={
                "Host": "optiplex.tailbea63b.ts.net",
                "X-TalkingBoats-Environment": "dev",
            },
        )
    )
    direct_tailnet_response = _run(
        _asgi_get(
            app,
            "/api/live/performance",
            headers={"Host": "optiplex.tailbea63b.ts.net"},
        )
    )
    spoofed_header_response = _run(
        _asgi_get(
            app,
            "/api/live/performance",
            headers={
                "Host": "seattleboatradio.com",
                "X-TalkingBoats-Environment": "dev",
            },
        )
    )

    assert dev_response.status_code == 200
    assert dev_origin_response.status_code == 200
    assert direct_tailnet_response.status_code == 200
    dev_payload = dev_response.json()
    assert dev_payload["host"]["role"] == "Ubuntu Micro-Computer"
    assert "services" not in dev_payload
    assert "internalUrl" not in dev_response.text
    assert "talkingboats-live-radio-proxy" not in dev_response.text
    assert spoofed_header_response.status_code == 200
    assert prod_response.status_code == 200
    assert "192.168." not in dev_response.text
    assert "127.0.0.1" not in dev_response.text
    assert "tailbea63b" not in dev_response.text
    assert "TALKINGBOATS" not in dev_response.text


def test_proxy_performance_endpoint_keeps_public_timeseries_history(tmp_path: Path) -> None:
    snapshots = [
        {
            "status": "ok",
            "generatedAt": "2026-05-26T20:00:00Z",
            "hosts": [
                {
                    "role": "Ubuntu Micro-Computer",
                    "cpu": {"utilizationPercent": 11.0, "status": "ok"},
                    "memory": {"usedPercent": 21.0, "status": "ok"},
                    "thermal": {"temperatureC": 41.0, "throttled": "0x0", "status": "ok"},
                    "internalUrl": "http://192.168.1.23/private",
                }
            ],
        },
        {
            "status": "watch",
            "generatedAt": "2026-05-26T20:00:10Z",
            "hosts": [
                {
                    "role": "Ubuntu Micro-Computer",
                    "cpu": {"utilizationPercent": 19.5, "status": "ok"},
                    "memory": {"usedPercent": 27.5, "status": "ok"},
                    "thermal": {"temperatureC": 43.5, "throttled": "0x0", "status": "ok"},
                    "sshTarget": "talkingboats-pi",
                }
            ],
        },
    ]

    def collector(_settings: ProxySettings) -> dict[str, object]:
        return snapshots.pop(0)

    app = create_app(
        ProxySettings(
            performance_history_db_path=str(tmp_path / "performance.sqlite3"),
            tailnet_dev_routes_enabled=True,
        ),
        performance_collector=collector,
    )

    first_response = _run(
        _asgi_get(app, "/api/live/performance", headers={"Host": "dev.seattleboatradio.com"})
    )
    second_response = _run(
        _asgi_get(app, "/api/live/performance", headers={"Host": "dev.seattleboatradio.com"})
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    history = second_response.json()["hosts"][0]["history"]
    assert history == [
        {
            "generatedAt": "2026-05-26T20:00:00Z",
            "cpuUtilizationPercent": 11.0,
            "memoryUsedPercent": 21.0,
            "thermalTemperatureC": 41.0,
        },
        {
            "generatedAt": "2026-05-26T20:00:10Z",
            "cpuUtilizationPercent": 19.5,
            "memoryUsedPercent": 27.5,
            "thermalTemperatureC": 43.5,
        },
    ]
    assert "192.168." not in second_response.text
    assert "talkingboats-pi" not in second_response.text
    assert "internalUrl" not in second_response.text


def test_proxy_performance_history_store_uses_memory_and_sqlite_windows(tmp_path: Path) -> None:
    settings = ProxySettings(
        performance_history_db_path=str(tmp_path / "performance.sqlite3"),
        performance_memory_history_seconds=6 * 60 * 60,
        performance_persist_interval_seconds=60,
        performance_persist_history_seconds=24 * 60 * 60,
    )
    store = PerformanceHistoryStore.from_settings(settings)

    def snapshot(generated_at: str, value: float) -> dict[str, object]:
        return {
            "status": "ok",
            "generatedAt": generated_at,
            "hosts": [
                {
                    "role": "Ubuntu Micro-Computer",
                    "cpu": {"utilizationPercent": value, "status": "ok"},
                    "memory": {"usedPercent": value + 10, "status": "ok"},
                    "thermal": {"temperatureC": value + 30, "throttled": "0x0", "status": "ok"},
                }
            ],
        }

    store.record(snapshot("2026-05-26T12:00:00Z", 10.0))
    store.record(snapshot("2026-05-26T12:00:05Z", 11.0))
    store.record(snapshot("2026-05-26T19:00:00Z", 20.0))
    payload = store.record(snapshot("2026-05-26T19:00:05Z", 21.0))

    history = payload["hosts"][0]["history"]
    assert [sample["generatedAt"] for sample in history] == [
        "2026-05-26T12:00:00Z",
        "2026-05-26T19:00:00Z",
        "2026-05-26T19:00:05Z",
    ]
    assert history[-1]["cpuUtilizationPercent"] == 21.0
    assert history[-1]["memoryUsedPercent"] == 31.0
    assert history[-1]["thermalTemperatureC"] == 51.0

    with sqlite3.connect(settings.performance_history_db_path) as connection:
        persisted_count = connection.execute(
            "SELECT COUNT(*) FROM performance_telemetry_samples"
        ).fetchone()[0]

    assert persisted_count == 2


def test_proxy_performance_lifespan_starts_server_side_sampler(tmp_path: Path) -> None:
    sampled = threading.Event()
    legacy_home_role = "".join(("Opti", "Plex")) + " live proxy"

    def collector(_settings: ProxySettings) -> dict[str, object]:
        sampled.set()
        return {
            "status": "ok",
            "generatedAt": "2026-05-26T20:00:00Z",
            "hosts": [
                {
                    "role": legacy_home_role,
                    "cpu": {"utilizationPercent": 12.0, "status": "ok"},
                    "memory": {"usedPercent": 22.0, "status": "ok"},
                    "thermal": {"temperatureC": 42.0, "throttled": "0x0", "status": "ok"},
                }
            ],
        }

    settings = ProxySettings(
        performance_history_db_path=str(tmp_path / "performance.sqlite3"),
        performance_sample_interval_seconds=3600,
        tailnet_dev_routes_enabled=True,
    )
    app = create_app(settings, performance_collector=collector)

    async def scenario() -> httpx.Response:
        async with app.router.lifespan_context(app):
            for _ in range(20):
                if sampled.is_set():
                    break
                await asyncio.sleep(0.01)
            return await _asgi_get(
                app,
                "/api/live/performance",
                headers={"Host": "dev.seattleboatradio.com"},
            )

    response = _run(scenario())

    assert sampled.is_set()
    assert response.status_code == 200
    assert response.json()["hosts"][0]["history"][0]["cpuUtilizationPercent"] == 12.0


def test_proxy_performance_static_shell_hooks_and_live_tab_are_public() -> None:
    response = _run(_asgi_get(create_app(ProxySettings()), "/assets/app.js"))
    index_response = _run(_asgi_get(create_app(ProxySettings()), "/"))

    assert response.status_code == 200
    assert 'const performanceUrl = apiUrl("/api/live/performance");' in response.text
    assert "performanceDashboardEnabled" in response.text
    assert "const privateAppHost = localAppHost || tailnetAppHost || devAppHost;" in response.text
    assert 'const privateApiBaseUrl = "";' in response.text
    assert "optiplex.tailbea63b.ts.net" not in response.text
    assert "const performanceDashboardEnabled = true;" in response.text
    assert "const liveDashboardEnabled = systemDashboardEnabled || publicAppHost;" in response.text
    assert "renderPerformanceDashboard" in response.text
    assert re.search(
        r'<button[^>]*id="tab-performance"[^>]*type="button"[^>]*data-tab="performance"[^>]*hidden',
        index_response.text,
        flags=re.S,
    )
    assert re.search(
        r'<button[^>]*id="tab-live"[^>]*type="button"[^>]*data-tab="live"[^>]*hidden',
        index_response.text,
        flags=re.S,
    )


def test_public_hostname_can_open_live_audio_without_exposing_excluded_channels() -> None:
    app = create_app(
        ProxySettings(stream_urls=("http://pi.test/live.mp3",)),
        client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"live-mp3"))
        ),
    )
    response = _run(
        _asgi_get(app, "/api/live/current.mp3", headers={"Host": "seattleboatradio.com"})
    )
    assert response.status_code == 200
    assert response.content == b"live-mp3"
    assert response.headers["cache-control"] == "no-store"
    excluded = _run(
        _asgi_get(app, "/api/live/74/current.mp3", headers={"Host": "seattleboatradio.com"})
    )
    assert excluded.status_code == 404


def test_prod_cloudfront_origin_can_open_live_audio_stream() -> None:
    app = create_app(
        ProxySettings(channel_stream_urls={"14": ("http://pi.test/live.mp3",)}),
        client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"live-mp3"))
        ),
    )
    response = _run(
        _asgi_get(
            app,
            "/api/live/14/current.mp3",
            headers={
                "Host": "optiplex.tailbea63b.ts.net",
                "X-TalkingBoats-Environment": "prod",
            },
        )
    )
    assert response.status_code == 200
    assert response.content == b"live-mp3"


def test_proxy_static_shell_routes_include_search_tab() -> None:
    app = create_app(ProxySettings())

    response = _run(_asgi_get(app, "/search/"))

    assert response.status_code == 200
    assert re.search(
        r'<button[^>]*id="tab-search"[^>]*type="button"[^>]*data-tab="search"',
        response.text,
        flags=re.S,
    )
    assert "clip-search-form" in response.text


def test_proxy_static_shell_routes_include_hall_of_fame_deep_link() -> None:
    app = create_app(ProxySettings())

    response = _run(_asgi_get(app, "/hall-of-fame/"))

    assert response.status_code == 200
    assert 'id="clips-title">Recent Clips</h2>' in response.text
    assert 'data-tab="clips"' in response.text


def test_proxy_static_shell_routes_include_minimal_creator_credit() -> None:
    app = create_app(ProxySettings())

    response = _run(_asgi_get(app, "/about/"))

    assert response.status_code == 200
    assert 'id="tab-about"' in response.text
    assert 'href="https://robertboscacci.com/"' in response.text
    assert 'target="_blank" rel="noopener"' in response.text
    assert "Created by" in response.text
    assert "Read the full project write-up" not in response.text


def test_proxy_serves_crawler_assets_from_configured_public_site_dir(tmp_path: Path) -> None:
    app = create_app(ProxySettings(public_site_dir=str(tmp_path / "public-site")))

    robots = _run(_asgi_get(app, "/robots.txt"))
    llms = _run(_asgi_get(app, "/llms.txt"))
    sitemap = _run(_asgi_get(app, "/sitemap.xml"))

    assert robots.status_code == 200
    assert "User-agent: *\nAllow: /" in robots.text.replace("\r\n", "\n")
    assert robots.headers["content-type"].startswith("text/plain")
    assert llms.status_code == 200
    assert llms.text.startswith("# Elliott Bay VHF")
    assert sitemap.status_code == 200
    assert sitemap.headers["content-type"].startswith("application/xml")


def test_proxy_performance_disk_snapshot_collapses_duplicate_filesystems(
    tmp_path: Path, monkeypatch
) -> None:
    home_path = tmp_path / "home"
    home_path.mkdir()
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy.PERFORMANCE_DISK_PATHS",
        (("system", tmp_path), ("home", home_path)),
    )

    snapshots = _disk_snapshots()

    assert len(snapshots) == 1
    assert snapshots[0]["label"] == "system"


def test_proxy_local_thermal_snapshot_balances_distinct_sensor_groups(tmp_path: Path) -> None:
    thermal_dir = tmp_path / "thermal"
    hwmon_dir = tmp_path / "hwmon"
    for zone_name, sensor_type, temperature in (
        ("thermal_zone0", "acpitz", "28000"),
        ("thermal_zone1", "pch_cannonlake", "41000"),
        ("thermal_zone2", "x86_pkg_temp", "59000"),
    ):
        zone = thermal_dir / zone_name
        zone.mkdir(parents=True)
        (zone / "type").write_text(sensor_type, encoding="utf-8")
        (zone / "temp").write_text(temperature, encoding="utf-8")

    coretemp = hwmon_dir / "hwmon0"
    coretemp.mkdir(parents=True)
    (coretemp / "name").write_text("coretemp", encoding="utf-8")
    for index, temperature in enumerate(("58000", "52000", "61000"), start=1):
        (coretemp / f"temp{index}_input").write_text(temperature, encoding="utf-8")

    nvme = hwmon_dir / "hwmon1"
    nvme.mkdir(parents=True)
    (nvme / "name").write_text("nvme", encoding="utf-8")
    (nvme / "temp1_input").write_text("23000", encoding="utf-8")
    (nvme / "temp2_input").write_text("99000", encoding="utf-8")

    snapshot = live_radio_proxy._local_thermal_snapshot(thermal_dir, hwmon_dir)

    assert snapshot == {
        "temperatureC": 61.0,
        "pressurePercent": 52.6,
        "sensorCount": 5,
        "partial": False,
        "throttled": "unknown",
        "status": "ok",
        "sensors": [
            {
                "key": "cpuPackage",
                "label": "Processor package",
                "temperatureC": 59.0,
                "watchAtC": 70.0,
                "highAtC": 85.0,
                "status": "ok",
            },
            {
                "key": "cpuCore",
                "label": "Hottest CPU core",
                "temperatureC": 61.0,
                "watchAtC": 70.0,
                "highAtC": 85.0,
                "status": "ok",
            },
            {
                "key": "chipset",
                "label": "Chipset",
                "temperatureC": 41.0,
                "watchAtC": 70.0,
                "highAtC": 85.0,
                "status": "ok",
            },
            {
                "key": "chassis",
                "label": "Chassis / ACPI",
                "temperatureC": 28.0,
                "watchAtC": 50.0,
                "highAtC": 65.0,
                "status": "ok",
            },
            {
                "key": "storage",
                "label": "NVMe storage",
                "temperatureC": 23.0,
                "watchAtC": 60.0,
                "highAtC": 75.0,
                "status": "ok",
            },
        ],
    }


def test_proxy_local_thermal_snapshot_keeps_worst_sensor_status_and_marks_partial(
    tmp_path: Path,
) -> None:
    thermal_dir = tmp_path / "thermal"
    cpu_zone = thermal_dir / "thermal_zone0"
    cpu_zone.mkdir(parents=True)
    (cpu_zone / "type").write_text("x86_pkg_temp", encoding="utf-8")
    (cpu_zone / "temp").write_text("86000", encoding="utf-8")
    invalid_zone = thermal_dir / "thermal_zone1"
    invalid_zone.mkdir()
    (invalid_zone / "type").write_text("acpitz", encoding="utf-8")
    (invalid_zone / "temp").write_text("not-a-temperature", encoding="utf-8")

    snapshot = live_radio_proxy._local_thermal_snapshot(thermal_dir, tmp_path / "missing")

    assert snapshot["temperatureC"] == 86.0
    assert snapshot["pressurePercent"] == 101.2
    assert snapshot["sensorCount"] == 1
    assert snapshot["partial"] is True
    assert snapshot["status"] == "high"
    assert snapshot["sensors"][0]["key"] == "cpuPackage"


def test_proxy_public_thermal_whitelists_combined_sensor_details() -> None:
    public = live_radio_proxy._public_thermal(
        {
            "temperatureC": 61.0,
            "pressurePercent": 49.8,
            "sensorCount": 1,
            "partial": False,
            "throttled": "unknown",
            "status": "watch",
            "sensors": [
                {
                    "key": "cpuCore",
                    "label": "Hottest CPU core",
                    "temperatureC": 61.0,
                    "watchAtC": 70.0,
                    "highAtC": 85.0,
                    "status": "ok",
                    "path": "/sys/class/hwmon/hwmon2/temp3_input",
                }
            ],
            "debugPath": "/sys/class/thermal",
        }
    )

    assert public == {
        "temperatureC": 61.0,
        "pressurePercent": 71.8,
        "sensorCount": 1,
        "partial": True,
        "throttled": "unknown",
        "status": "watch",
        "sensors": [
            {
                "key": "cpuCore",
                "label": "Hottest CPU core",
                "temperatureC": 61.0,
                "watchAtC": 70.0,
                "highAtC": 85.0,
                "status": "ok",
            }
        ],
    }


def test_proxy_performance_snapshot_combines_home_processor_and_pi(monkeypatch) -> None:
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy._load_snapshot",
        lambda: {"oneMinute": 0.4, "perCpu": 0.05, "status": "ok"},
    )
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy._cpu_utilization_snapshot",
        lambda: {"utilizationPercent": 12.5, "status": "ok"},
    )
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy._memory_snapshot",
        lambda: {"usedPercent": 18.0, "status": "ok"},
    )
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy._disk_snapshots",
        lambda: [{"label": "system", "usedPercent": 31.0, "status": "ok"}],
    )
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy._local_thermal_snapshot",
        lambda: {"temperatureC": 45.0, "throttled": "unknown", "status": "ok"},
    )
    monkeypatch.setattr(
        "talkingboats.live_radio_proxy._pi_performance_snapshot",
        lambda _settings: {
            "role": "Raspberry Pi Decoder",
            "status": "watch",
            "cpuCount": 4,
            "cpu": {"utilizationPercent": 62.5, "status": "ok"},
            "load": {"oneMinute": 3.2, "perCpu": 0.8, "status": "watch"},
            "memory": {"usedPercent": 44.0, "status": "ok"},
            "disks": [{"label": "system", "usedPercent": 8.0, "status": "ok"}],
            "thermal": {"temperatureC": 37.0, "throttled": "0x0", "status": "ok"},
        },
    )

    snapshot = collect_performance_snapshot(ProxySettings())

    assert snapshot["status"] == "watch"
    assert "services" not in snapshot
    assert [host["role"] for host in snapshot["hosts"]] == [
        "Ubuntu Micro-Computer",
        "Raspberry Pi Decoder",
    ]
    assert snapshot["host"]["role"] == "Ubuntu Micro-Computer"
    assert snapshot["hosts"][0]["thermal"]["temperatureC"] == 45.0
    assert snapshot["hosts"][1]["thermal"]["temperatureC"] == 37.0


def test_proxy_defaults_to_current_pi_lan_address() -> None:
    settings = ProxySettings()

    assert settings.retune_ssh_target == "192.168.1.114"
    assert settings.performance_sample_interval_seconds == 5.0
    assert settings.performance_memory_history_seconds == 6 * 60 * 60
    assert settings.performance_persist_interval_seconds == 60.0
    assert settings.performance_persist_history_seconds == 24 * 60 * 60
    assert settings.performance_history_db_path.replace("\\", "/").endswith(
        "data/performance_telemetry.sqlite3"
    )


def test_proxy_pi_performance_snapshot_reads_public_safe_ssh_json(monkeypatch) -> None:
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": (
                    '{"role":"Raspberry Pi Decoder","status":"ok","cpuCount":4,'
                    '"cpu":{"utilizationPercent":7.5,"status":"ok"},'
                    '"load":{"oneMinute":0.43,"perCpu":0.11,"status":"ok"},'
                    '"memory":{"usedPercent":32.1,"status":"ok"},'
                    '"disks":[{"label":"system","usedPercent":8.0,"status":"ok"}],'
                    '"thermal":{"temperatureC":37.0,"throttled":"0x0","status":"ok"}}'
                ),
                "stderr": "",
            },
        )()

    monkeypatch.setattr("talkingboats.live_radio_proxy.subprocess.run", fake_run)

    snapshot = _pi_performance_snapshot(ProxySettings(retune_ssh_target="talkingboats-pi"))

    assert calls[0][:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2"]
    assert "talkingboats-pi" in calls[0]
    assert calls[0][-2:] == ["python3", "-"]
    assert snapshot["role"] == "Raspberry Pi Decoder"
    assert snapshot["thermal"]["temperatureC"] == 37.0
    assert "talkingboats-pi" not in str(snapshot)
    assert "TALKINGBOATS" not in str(snapshot)


def test_proxy_pi_performance_snapshot_degrades_when_ssh_fails(monkeypatch) -> None:
    def fake_run(_command, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["ssh", "talkingboats-pi"], timeout=4)

    monkeypatch.setattr("talkingboats.live_radio_proxy.subprocess.run", fake_run)

    snapshot = _pi_performance_snapshot(ProxySettings())

    assert snapshot["role"] == "Raspberry Pi Decoder"
    assert snapshot["status"] == "unknown"
    assert snapshot["reachable"] is False


def test_proxy_recent_clips_endpoint_strips_viewer_auth_and_upstream_cookies() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://private-api.test/api/clips/recent?limit=5"
        assert "cookie" not in request.headers
        assert "x-talkingboats-operator-token" not in request.headers
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Set-Cookie": "talkingboats_operator_token=private-token",
            },
            json={"clips": [{"transcript": "hello"}]},
        )

    app = create_app(
        ProxySettings(private_api_url="http://private-api.test"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    response = _run(
        _asgi_get(
            app,
            "/api/clips/recent?limit=5",
            headers={
                "Cookie": "talkingboats_operator_token=viewer-token",
                "X-TalkingBoats-Operator-Token": "viewer-token",
            },
        )
    )

    assert response.status_code == 200
    assert response.json() == {"clips": [{"transcript": "hello"}]}
    assert "set-cookie" not in response.headers


def test_proxy_debug_endpoints_are_disabled_by_default() -> None:
    app = create_app(ProxySettings())
    route_paths = {getattr(route, "path", None) for route in app.routes}

    assert ProxySettings().restart_transcriber_service is False
    assert "/api/live-transcript" not in route_paths
    assert "/api/channel" not in route_paths
    assert "/talkingboats-live.mp3" not in route_paths


def test_proxy_retune_endpoint_validates_and_calls_retuner() -> None:
    calls: list[ChannelPreset] = []

    def retuner(preset: ChannelPreset, _settings: ProxySettings) -> RetuneResult:
        calls.append(preset)
        return RetuneResult(restarted_transcriber=True)

    app = create_app(ProxySettings(enable_debug_endpoints=True), retuner=retuner)

    response = _run(_asgi_post(app, "/api/channel", json={"id": "vts_14"}))

    assert response.status_code == 200
    assert response.json()["activeChannelId"] == "vts_14"
    assert response.json()["frequencyMhz"] == "156.700"
    assert [call.id for call in calls] == ["vts_14"]


def test_proxy_retune_endpoint_rejects_unknown_channel() -> None:
    def retuner(_preset: ChannelPreset, _settings: ProxySettings) -> RetuneResult:
        raise AssertionError("retuner should not run")

    response = _run(
        _asgi_post(
            create_app(ProxySettings(enable_debug_endpoints=True), retuner=retuner),
            "/api/channel",
            json={"id": "not-a-preset"},
        )
    )

    assert response.status_code == 404


def test_proxy_retune_endpoint_maps_timeout_to_gateway_timeout() -> None:
    def retuner(_preset: ChannelPreset, _settings: ProxySettings) -> RetuneResult:
        raise subprocess.TimeoutExpired(cmd=["ssh", "talkingboats-pi"], timeout=45)

    response = _run(
        _asgi_post(
            create_app(ProxySettings(enable_debug_endpoints=True), retuner=retuner),
            "/api/channel",
            json={"id": "vts_14"},
        )
    )

    assert response.status_code == 504
    assert response.json()["detail"] == "retune timed out"


def test_proxy_retune_endpoint_rejects_overlapping_retunes() -> None:
    started = threading.Event()
    release = threading.Event()

    def retuner(_preset: ChannelPreset, _settings: ProxySettings) -> RetuneResult:
        started.set()
        assert release.wait(timeout=3)
        return RetuneResult(restarted_transcriber=True)

    app = create_app(ProxySettings(enable_debug_endpoints=True), retuner=retuner)

    endpoint = _route_endpoint(app, "/api/channel")

    async def scenario() -> tuple[dict[str, object], HTTPException]:
        first_task = asyncio.create_task(endpoint(RetuneRequest(id="vts_14")))
        assert await _wait_for_event(started, timeout=3)
        second_task = asyncio.create_task(endpoint(RetuneRequest(id="bridge_13")))
        done, _ = await asyncio.wait({second_task}, timeout=0.2)
        release.set()
        first = await asyncio.wait_for(first_task, timeout=3)
        if not done:
            second_task.cancel()
            raise AssertionError("overlapping retune should be rejected immediately")
        try:
            second_task.result()
        except HTTPException as exc:
            second = exc
        else:
            raise AssertionError("overlapping retune should be rejected")
        return first, second

    first, second = _run(scenario())

    assert second.status_code == 409
    assert second.detail == "retune already in progress"
    assert first["activeChannelId"] == "vts_14"


async def _asgi_get(app, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.get(path, **kwargs)


async def _asgi_post(app, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.post(path, **kwargs)


async def _asgi_delete(app, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.request("DELETE", path, **kwargs)


async def _asgi_options(app, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.options(path, **kwargs)


def _run(awaitable):
    return asyncio.run(awaitable)


def _route_endpoint(app, path: str):
    for route in app.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"route not found: {path}")


async def _wait_for_event(event: threading.Event, *, timeout: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if event.is_set():
            return True
        await asyncio.sleep(0.01)
    return event.is_set()


def test_dev_analysis_cache_is_independent_of_production_generated_assets(tmp_path):
    import json

    production = tmp_path / "production"
    dev = tmp_path / "dev"
    for root, channel in [(production, "74"), (dev, "14")]:
        (root / "analysis").mkdir(parents=True)
        (root / "analysis/lexical.json").write_text(
            json.dumps(
                {
                    "status": "ok",
                    "channels": {channel: 2},
                    "source_clip_count": 2,
                }
            )
        )
    app = create_app(ProxySettings(public_site_dir=str(production), analysis_site_dir=str(dev)))
    response = _run(_asgi_get(app, "/api/analysis/lexical", follow_redirects=True))
    assert response.json()["source_clip_count"] == 2
    assert response.json()["channels"] == {"14": 2}
    assert json.loads((production / "analysis/lexical.json").read_text())["channels"] == {"74": 2}
    (production / "analysis/lexical.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "channels": {"14": 5},
                "source_clip_count": 5,
            }
        )
    )
    response = _run(_asgi_get(app, "/analysis/lexical.json"))
    assert response.json()["source_clip_count"] == 5
