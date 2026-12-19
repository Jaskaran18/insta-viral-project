import json

import httpx
import pytest

from app.core.ratelimit import RateLimiter
from app.services import apify_client as ac

# Example 'reel' row as published on the Actor page (values trimmed)
PAGE_EXAMPLE = {"type": "reel", "rank": 1, "creator": "dashora.usa", "plays": 3959797, "followers": 26669,
                "viewsToFollowers": 148.48, "likes": 45648, "comments": 10162, "format": "motivation",
                "formatGuess": "unknown", "hookPattern": "plain statement", "track": "All I Want for Christmas Is You",
                "artist": "Mariah Carey", "audioId": "241218059790539", "isOriginalAudio": False, "tag": "homeworkout",
                "postedAt": "2026-12-06T13:43:11.000Z", "ageDays": 5.8, "durationSec": 13.8, "inWindow": True,
                "feed": "recent", "isNew": True, "url": "https://www.instagram.com/reel/DSabc123/", "caption": "Do this #fit"}


def test_normalize_trend_finder_row():
    n = ac.normalize_reel(PAGE_EXAMPLE)
    assert n.shortcode == "DSabc123" and n.creator_username == "dashora.usa"
    assert (n.views, n.followers, n.likes, n.comments) == (3959797, 26669, 45648, 10162)
    assert n.audio_track.startswith("All I Want") and n.audio_artist == "Mariah Carey" and n.audio_id == "241218059790539"
    assert n.source_query == "homeworkout" and n.hashtags == ["fit"] and n.duration_sec == 13.8


def test_normalize_scraper_row_and_hidden_likes():
    row = {"shortCode": "XYZ", "url": "https://www.instagram.com/p/XYZ/", "ownerUsername": "Some.One",
           "videoPlayCount": 1200, "likesCount": -1, "commentsCount": 4, "timestamp": "2026-12-01T00:00:00Z",
           "musicInfo": {"song_name": "Kesariya", "artist_name": "Arijit Singh", "uses_original_audio": False},
           "hashtags": ["#Hindi"], "coauthorProducers": [{"username": "collab.acc"}]}
    n = ac.normalize_reel(row)
    assert n.likes is None  # -1 means hidden, never 0
    assert n.views == 1200 and n.creator_username == "some.one" and n.hashtags == ["hindi"]
    assert n.audio_track == "Kesariya" and n.collaborators == ["collab.acc"]


def test_non_reel_rows_skipped():
    assert ac.normalize_reel({"type": "digest", "summary": "x"}) is None
    assert ac.normalize_reel({"type": "audio", "track": "x"}) is None
    assert ac.normalize_reel({"caption": "no url"}) is None


def test_input_builder_limits(settings_override):
    s = settings_override(APIFY_DAYS_BACK=3)
    inp = ac.build_trend_finder_input(["a", "b"], niche="music", settings=s)
    assert inp["hashtags"] == ["a", "b"] and inp["daysBack"] == 3 and "anthropicApiKey" not in inp
    with pytest.raises(ValueError):
        ac.build_trend_finder_input(["a"] * 6, niche="x", settings=s)


def test_run_actor_flow_with_mock_transport():
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path))
        assert req.headers["authorization"] == "Bearer tok"
        assert "token=" not in str(req.url)
        if req.method == "POST":
            assert json.loads(req.content)["hashtags"] == ["x"]
            return httpx.Response(201, json={"data": {"id": "run1", "status": "RUNNING"}})
        if req.url.path.endswith("/actor-runs/run1"):
            return httpx.Response(200, json={"data": {"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1"}})
        if req.url.path.endswith("/datasets/ds1/items"):
            return httpx.Response(200, json=[PAGE_EXAMPLE])
        return httpx.Response(404)

    client = ac.ApifyClient("tok", transport=httpx.MockTransport(handler),
                            limiter=RateLimiter(100, 1), poll_sleep=0)
    items = client.run_actor("samsocial~instagram-reel-trend-finder", {"hashtags": ["x"]})
    assert items == [PAGE_EXAMPLE]
    assert calls[0] == ("POST", "/v2/acts/samsocial~instagram-reel-trend-finder/runs")


def test_run_actor_failure_raises():
    def handler(req):
        if req.method == "POST":
            return httpx.Response(201, json={"data": {"id": "r", "status": "RUNNING"}})
        return httpx.Response(200, json={"data": {"id": "r", "status": "FAILED"}})
    client = ac.ApifyClient("tok", transport=httpx.MockTransport(handler), limiter=RateLimiter(100, 1), poll_sleep=0)
    with pytest.raises(ac.ApifyError):
        client.run_actor("a~b", {})


def test_client_requires_token():
    with pytest.raises(ac.ApifyNotConfigured):
        ac.ApifyClient()


def test_cost_estimate_positive():
    est = ac.estimate_trend_finder_cost(5, reels_per_tag=15, top_reels=10, lookup_followers=True)
    assert 0.2 < est["total_estimate_usd"] < 1.0
