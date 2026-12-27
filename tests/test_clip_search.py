from __future__ import annotations

import json

from talkingboats.clip_search import read_search_index, search_clips


def test_read_search_index_reuses_unchanged_parsed_payload(tmp_path, monkeypatch) -> None:
    index_path = tmp_path / "search_index.json"
    index_path.write_text(
        json.dumps(
            {
                "status": "ok",
                "embedding_model": "example/model",
                "clips": [{"transcript": "Seattle Traffic"}],
            }
        ),
        encoding="utf-8",
    )

    first = read_search_index(index_path)

    def fail_reparse(_payload: str):
        raise AssertionError("unchanged search index should be served from memory")

    monkeypatch.setattr("talkingboats.clip_search.json.loads", fail_reparse)

    second = read_search_index(index_path)

    assert second is first


def test_read_search_index_reloads_when_generated_file_changes(tmp_path) -> None:
    index_path = tmp_path / "search_index.json"
    index_path.write_text(
        json.dumps(
            {
                "status": "ok",
                "embedding_model": "example/model",
                "clips": [{"transcript": "first"}],
            }
        ),
        encoding="utf-8",
    )
    first = read_search_index(index_path)

    index_path.write_text(
        json.dumps(
            {
                "status": "ok",
                "embedding_model": "example/model",
                "clips": [
                    {"transcript": "second"},
                    {"transcript": "third"},
                ],
            }
        ),
        encoding="utf-8",
    )

    second = read_search_index(index_path)

    assert second is not first
    assert [clip["transcript"] for clip in second["clips"]] == ["second", "third"]


def test_search_clips_suppresses_low_relevance_top_n_fillers() -> None:
    index = {
        "status": "ok",
        "generated_at": "2026-08-02T01:00:00Z",
        "embedding_model": "example/model",
        "source_clip_count": 2,
        "clips": [
            {
                "channel": "14",
                "started_at": "2026-08-02T00:30:00Z",
                "transcript": "Unrelated recent radio traffic.",
                "embedding": [0.25, 0.97],
            },
            {
                "channel": "14",
                "started_at": "2026-07-31T00:30:00Z",
                "transcript": "Roger, Wenatchee.",
                "embedding": [0.99, 0.01],
            },
        ],
    }

    payload = search_clips(
        index,
        query="Wenatchee",
        limit=10,
        recency="24h",
        query_vector=[1.0, 0.0],
    )

    assert payload["minimum_score"] == 0.35
    assert payload["count"] == 0
    assert payload["results"] == []


def test_search_clips_builds_one_compact_vector_runtime_and_reuses_it(monkeypatch) -> None:
    index = {
        "status": "ok",
        "generated_at": "2026-08-02T01:00:00Z",
        "embedding_model": "example/model",
        "vector_dimension": 2,
        "source_clip_count": 2,
        "clips": [
            {
                "channel": "14",
                "started_at": "2026-08-02T00:30:00Z",
                "transcript": "Roger, Wenatchee.",
                "embedding": [0.99, 0.01],
            },
            {
                "channel": "13",
                "started_at": "2026-08-01T23:30:00Z",
                "transcript": "Bridge arrangement.",
                "embedding": [0.1, 0.99],
            },
        ],
    }

    first = search_clips(
        index,
        query="Wenatchee",
        limit=10,
        recency="24h",
        query_vector=[1.0, 0.0],
    )

    assert first["count"] == 1
    assert first["results"][0]["transcript"] == "Roger, Wenatchee."
    assert all("embedding" not in clip for clip in index["clips"])
    assert "_vector_search_runtime" in index

    monkeypatch.setattr(
        "talkingboats.clip_search._build_vector_search_runtime",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("vector runtime should be reused")
        ),
    )

    second = search_clips(
        index,
        query="Wenatchee",
        limit=10,
        recency="24h",
        query_vector=[1.0, 0.0],
    )

    assert second["results"] == first["results"]


def test_compiled_search_survives_process_restart_and_invalidates(tmp_path, monkeypatch):
    import pytest

    from talkingboats import clip_search as cs

    monkeypatch.setattr(cs, "_CACHE_MIN_BYTES", 0)
    monkeypatch.setattr(cs, "_CACHE_DIR", tmp_path / "private")
    path = tmp_path / "search_index.json"
    item = {
        "channel": "13",
        "started_at": "2026-08-01T01:02:03Z",
        "embedding": [1.0, 0.1],
        "transcript": "A",
    }
    clips = [item, {**item, "channel": "74"}, {**item, "embedding": [0.0, 0.0]}]
    path.write_text(json.dumps({"status": "ok", "clips": clips}))

    def query():
        cs._SEARCH_INDEX_CACHE.clear()
        return search_clips(
            read_search_index(path), query="test", limit=5, recency="24h", query_vector=[1.0, 0.0]
        )

    first = query()
    assert first["count"] == 1
    assert first["index"]["source_clip_count"] == 2
    (cache,) = (tmp_path / "private").glob("*.npz")
    assert cache.stat().st_mode & 0o077 == 0
    with monkeypatch.context() as patch:
        patch.setattr(cs, "_build_vector_search_runtime", lambda *args: pytest.fail("rebuilt"))
        assert query() == first
        # Hourly publication copies the same index to a new inode.
        copy = path.with_suffix(".new")
        copy.write_bytes(path.read_bytes())
        copy.replace(path)
        assert query() == first
    cache.write_bytes(b"broken")
    assert query() == first
    item["transcript"] = "B"
    path.write_text(json.dumps({"status": "ok", "clips": clips}))
    assert query()["results"][0]["transcript"] == "B"
    item["embedding"] = [1.0, {"private_notes": "hidden"}]
    path.write_text(json.dumps({"status": "ok", "clips": clips}))
    with pytest.raises(ValueError, match="forbidden public field"):
        query()


def test_warm_search_does_not_rescan_the_archive():
    class CountedClips(list):
        passes = 0

        def __iter__(self):
            self.passes += 1
            return super().__iter__()

    clips = CountedClips(
        [{"channel": "13", "started_at": "2026-09-01T00:00:00Z", "embedding": [1.0, 0.0]}]
    )
    index = {"status": "ok", "clips": clips}
    for _ in range(3):
        assert (
            search_clips(index, query="test", limit=1, recency="24h", query_vector=[1.0, 0.0])[
                "count"
            ]
            == 1
        )
    assert clips.passes == 1


def test_compiled_unchanged_index_does_not_hash_or_parse_source(tmp_path, monkeypatch):
    import pytest

    from talkingboats import clip_search as cs

    monkeypatch.setattr(cs, "_CACHE_MIN_BYTES", 0)
    monkeypatch.setattr(cs, "_CACHE_DIR", tmp_path / "private")
    path = tmp_path / "search_index.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "clips": [
                    {"channel": "13", "started_at": "2026-09-01T00:00:00Z", "embedding": [1.0, 0.0]}
                ],
            }
        )
    )
    read_search_index(path)
    cs._SEARCH_INDEX_CACHE.clear()
    monkeypatch.setattr(cs.hashlib, "file_digest", lambda *args: pytest.fail("rehashed"))
    assert read_search_index(path)["_vector_search_runtime"].source_count == 1


def test_top_k_preserves_recency_ties_and_excludes_corrections():
    clips = [
        {
            "channel": "13",
            "started_at": f"2026-09-0{day}T00:00:00Z",
            "transcript": text,
            "embedding": [1.0, 0.0],
        }
        for day, text in [(1, "old"), (2, "first"), (2, "second"), (3, "new")]
    ]
    index = {"status": "ok", "clips": clips}
    for recency in ("all", "24h"):
        result = search_clips(index, query="test", limit=2, recency=recency, query_vector=[1, 0])
        assert [r["transcript"] for r in result["results"]] == ["new", "first"]
        result = search_clips(
            index,
            query="test",
            limit=2,
            recency=recency,
            query_vector=[1, 0],
            excluded_clips={("13", clips[-1]["started_at"])},
        )
        assert [r["transcript"] for r in result["results"]] == ["first", "second"]


def test_non_private_cache_directory_is_ignored(tmp_path, monkeypatch):
    from talkingboats import clip_search as cs

    monkeypatch.setattr(cs, "_CACHE_DIR", tmp_path)
    tmp_path.chmod(0o755)
    assert cs._compiled_path(tmp_path / "index.json") is None


def test_compiled_write_failure_keeps_valid_search_available(tmp_path, monkeypatch):
    from talkingboats import clip_search as cs

    def no_space(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(cs, "_CACHE_MIN_BYTES", 0)
    monkeypatch.setattr(cs, "_CACHE_DIR", tmp_path / "private")
    monkeypatch.setattr(cs.np, "savez", no_space)
    path = tmp_path / "search_index.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "clips": [
                    {"channel": "13", "started_at": "2026-09-01T00:00:00Z", "embedding": [1.0, 0.0]}
                ],
            }
        )
    )
    assert (
        search_clips(
            read_search_index(path), query="test", limit=1, recency="all", query_vector=[1, 0]
        )["count"]
        == 1
    )
    assert not list((tmp_path / "private").iterdir())
