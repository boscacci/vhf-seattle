from talkingboats.clip_search import search_clips


def test_quoted_phrase_search_requires_a_case_insensitive_transcript_match() -> None:
    index = {
        "status": "ok",
        "embedding_model": "test-model",
        "clips": [
            {
                "channel": "14",
                "started_at": "2026-07-16T12:00:00Z",
                "transcript": "Seattle Traffic, the BAY LADY is departing the lock.",
                "embedding": [1.0, 0.0],
            },
            {
                "channel": "14",
                "started_at": "2026-07-16T12:01:00Z",
                "transcript": "A bay escort is following a lady on the waterfront.",
                "embedding": [0.99, 0.01],
            },
            {
                "channel": "14",
                "started_at": "2026-07-16T12:02:00Z",
                "transcript": "BAY LADY is clear of the terminal.",
                "embedding": [0.8, 0.2],
            },
        ],
    }

    payload = search_clips(
        index,
        query='"Bay lady"',
        limit=10,
        recency="all",
        query_vector=[1.0, 0.0],
    )

    assert payload["count"] == 2
    assert [result["transcript"] for result in payload["results"]] == [
        "Seattle Traffic, the BAY LADY is departing the lock.",
        "BAY LADY is clear of the terminal.",
    ]
