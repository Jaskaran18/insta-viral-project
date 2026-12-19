import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.core.ratelimit import RateLimiter
from app.models.entities import AccountSnapshot, ContentDraft, EditedVideo, OwnMedia, OwnMediaSnapshot, PublishJob
from app.models.schemas import GenerateContentRequest
from app.services.instagram_graph import GraphNotConfigured, InstagramGraphClient
from bots.analytics_bot import analytics
from bots.content_bot import generator
from bots.profile_bot import monitor
from bots.publishing_bot import publisher


@pytest.fixture
def graph_settings(settings_override):
    return settings_override(META_ACCESS_TOKEN="tok", INSTAGRAM_BUSINESS_ACCOUNT_ID="1784")


def fake_graph(state):
    def handler(req: httpx.Request):
        path = req.url.path.split("/v21.0")[-1]
        q = dict(req.url.params)
        if req.method == "POST":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            if path == "/1784/media":
                state["created"] = form
                return httpx.Response(200, json={"id": "cont1"})
            if path == "/1784/media_publish":
                return httpx.Response(200, json={"id": "ig999"})
        if path == "/1784":
            return httpx.Response(200, json={"id": "1784", "username": "harman.preet_k", "followers_count": 1200,
                                             "follows_count": 10, "media_count": 2})
        if path == "/1784/media":
            if q.get("after") == "c2":
                return httpx.Response(200, json={"data": [{"id": "m2", "media_product_type": "REELS",
                                                           "permalink": "https://www.instagram.com/reel/B/", "like_count": 5}]})
            return httpx.Response(200, json={"data": [{"id": "m1", "media_product_type": "REELS", "like_count": 50,
                                                       "comments_count": 3, "permalink": "https://www.instagram.com/reel/A/",
                                                       "timestamp": "2026-12-10T10:00:00+0000"}],
                                             "paging": {"cursors": {"after": "c2"}, "next": "https://next"}})
        if path.endswith("/insights"):
            metrics = q["metric"].split(",")
            if "ig_reels_video_view_total_time" in metrics:
                return httpx.Response(400, json={"error": {"message": "metric ig_reels_video_view_total_time invalid", "code": 100}})
            return httpx.Response(200, json={"data": [{"name": m, "values": [{"value": 10}]} for m in metrics]})
        if path == "/1784/content_publishing_limit":
            return httpx.Response(200, json={"data": [{"quota_usage": 1, "config": {"quota_total": 100}}]})
        if path == "/cont1":
            return httpx.Response(200, json={"status_code": state.get("container_status", "FINISHED")})
        return httpx.Response(404, json={"error": {"message": "unknown", "code": 803}})
    return httpx.MockTransport(handler)


def client(state):
    return InstagramGraphClient(transport=fake_graph(state), limiter=RateLimiter(1000, 1), sleep=0)


def test_graph_requires_credentials():
    with pytest.raises(GraphNotConfigured):
        InstagramGraphClient()


def test_profile_sync_snapshots_and_unavailable_metrics(session, graph_settings):
    res = monitor.sync_profile(session, client({}))
    assert res["followers"] == 1200 and res["media_synced"] == 2 and set(res["new_reels"]) == {"m1", "m2"}
    snap = session.scalar(select(OwnMediaSnapshot))
    assert "ig_reels_video_view_total_time" in snap.metrics["_unavailable"] and snap.metrics["reach"] == 10
    assert session.scalar(select(AccountSnapshot)).followers_count == 1200
    res2 = monitor.sync_profile(session, client({}))
    assert res2["new_reels"] == []  # already known


def _edited(session, tmp_path, sha="abc"):
    out = tmp_path / f"v_{sha}.mp4"
    out.write_bytes(b"video")
    draft = ContentDraft(language="punjabi", caption="Sohna gaana", hashtags=["#punjabisongs"], hooks=["h"])
    session.add(draft)
    session.flush()
    ev = EditedVideo(input_path="in.mp4", variant="A", status="completed", output_path=str(out), output_sha256=sha,
                     draft_id=draft.id)
    session.add(ev)
    session.flush()
    return ev


def test_publish_requires_approval_and_prevents_duplicates(session, graph_settings, tmp_path):
    ev = _edited(session, tmp_path)
    job = publisher.create_job(session, ev.id, video_public_url="https://media.example/v.mp4")
    assert job.status == "pending_approval" and job.caption.endswith("#punjabisongs")
    with pytest.raises(publisher.PublishError):
        publisher.publish_job(session, job, client({}))
    assert publisher.create_job(session, ev.id).id == job.id  # one job per video
    publisher.approve(session, job)
    state = {}
    publisher.publish_job(session, job, client(state))
    assert job.status == "published" and job.ig_media_id == "ig999"
    assert state["created"]["media_type"] == "REELS"
    ev2 = EditedVideo(input_path="x", variant="B", status="completed", output_path=ev.output_path, output_sha256="abc")
    session.add(ev2)
    session.flush()
    with pytest.raises(publisher.PublishError, match="duplicate"):
        publisher.create_job(session, ev2.id)


def test_publish_transient_failure_keeps_approved_and_reuses_container(session, graph_settings, tmp_path, settings_override):
    ev = _edited(session, tmp_path, sha="zzz")
    job = publisher.create_job(session, ev.id, video_public_url="https://media.example/v.mp4")
    publisher.approve(session, job)
    c = client({"container_status": "IN_PROGRESS"})
    c.wait_for_container = lambda cid, **kw: "TIMEOUT"
    publisher.publish_job(session, job, c)
    assert job.status == "approved" and job.container_id == "cont1" and "processing" in job.last_error
    publisher.publish_job(session, job, client({}))
    assert job.status == "published"


def test_approve_derives_public_url(session, settings_override, tmp_path):
    s = settings_override(PUBLIC_MEDIA_BASE_URL="https://media.example.com/")
    ev = _edited(session, tmp_path, sha="pub")
    job = publisher.approve(session, publisher.create_job(session, ev.id))
    assert job.video_public_url == "https://media.example.com/v_pub.mp4"
    assert (s.downloads_dir / "approved" / "v_pub.mp4").exists()


def test_caption_limits(session, tmp_path):
    ev = _edited(session, tmp_path, sha="lim")
    with pytest.raises(publisher.PublishError):
        publisher.create_job(session, ev.id, caption=" ".join(f"#t{i}" for i in range(31)))


# ---------------------------------------------------------------- content
def test_template_strategies_differ_by_language(session):
    pa = generator.generate(session, GenerateContentRequest(language="punjabi", mood="romantic", song_title="Sohneya"))
    hi = generator.generate(session, GenerateContentRequest(language="hindi", mood="heartbreak"))
    assert pa.source == "template" and hi.source == "template"
    assert pa.caption != hi.caption and "@harman.preet_k" in pa.caption and "Sohneya" in pa.caption
    assert any("punjabi" in h for h in pa.hashtags) and any("hindi" in h for h in hi.hashtags)
    assert pa.editing_instructions["variant"] == "A"


class FakeAnthropic:
    def __init__(self, payload=None, stop="end_turn"):
        self.payload, self.stop, self.kwargs = payload, stop, None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.kwargs = kw
        return SimpleNamespace(stop_reason=self.stop, stop_details=SimpleNamespace(category="cyber"), model=kw["model"],
                               usage=SimpleNamespace(output_tokens=10),
                               content=[SimpleNamespace(type="text", text=json.dumps(self.payload or {}))])


PACKAGE = {"hooks": ["Eh gaana sun ke?"], "caption": "Dil ton", "hashtags": ["punjabisongs"], "description": "d",
           "cta": ["Follow"], "editing_instructions": {"variant": "B", "pacing": "fast", "text_overlays": ["x"],
                                                        "color_grade": "warm", "notes": "n"}}


def test_claude_path_structured_output(session, settings_override, monkeypatch):
    settings_override(ANTHROPIC_API_KEY="sk-test")
    fake = FakeAnthropic(PACKAGE)
    from app.services import claude_client
    monkeypatch.setattr(claude_client.ClaudeClient, "__init__",
                        lambda self, settings=None, client=None: (setattr(self, "_client", fake),
                                                                  setattr(self, "settings", claude_client.get_settings()))[0])
    d = generator.generate(session, GenerateContentRequest(language="punjabi"))
    assert d.source == "claude" and d.hashtags == ["#punjabisongs"]
    assert fake.kwargs["model"] == "claude-opus-5-5"
    schema = fake.kwargs["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False and "editing_instructions" in schema["required"]


def test_claude_refusal_falls_back_to_templates(session, settings_override, monkeypatch):
    settings_override(ANTHROPIC_API_KEY="sk-test")
    fake = FakeAnthropic(stop="refusal")
    from app.services import claude_client
    monkeypatch.setattr(claude_client.ClaudeClient, "__init__",
                        lambda self, settings=None, client=None: (setattr(self, "_client", fake),
                                                                  setattr(self, "settings", claude_client.get_settings()))[0])
    d = generator.generate(session, GenerateContentRequest(language="hindi"))
    assert d.source == "template"


# ---------------------------------------------------------------- analytics
def test_variant_comparison(session):
    assert analytics.compare_variants(session)["recommendation"]["decision"] == "insufficient_data"
    for i, (variant, saves) in enumerate([("A", 50)] * 3 + [("C", 5)] * 3):
        m = OwnMedia(ig_media_id=f"x{i}", media_product_type="REELS", variant=variant)
        session.add(m)
        session.flush()
        session.add(OwnMediaSnapshot(own_media_id=m.id, metrics={"reach": 1000, "views": 2000, "saved": saves,
                                                                  "shares": 10, "likes": 100, "comments": 5}))
    session.flush()
    rec = analytics.compare_variants(session)["recommendation"]
    assert rec["decision"] == "produce_more" and rec["variant"] == "A"


def test_token_sent_in_header_not_url(session, settings_override):
    settings_override(META_ACCESS_TOKEN="proxy-injected", INSTAGRAM_BUSINESS_ACCOUNT_ID="1784")
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"id": "1", "name": "me", "data": []})
    c = InstagramGraphClient(transport=httpx.MockTransport(handler), limiter=RateLimiter(100, 1), sleep=0)
    info = c.debug_token()
    assert info["is_valid"] and info["_injected"]
    assert seen[0].headers["authorization"] == "Bearer proxy-injected"
    assert "access_token" not in str(seen[0].url)
