import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import jobs
from app.database.db import session_scope
from app.models.entities import ContentDraft, EditedVideo, MediaFile, PublishJob, Reel, utcnow
from app.models.schemas import EditRequest
from bots.editing_bot import engine, media_tools as mt
from tests.conftest import trend_row

HAS_FFMPEG = shutil.which("ffmpeg") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")


@pytest.fixture(scope="module")
def source_video(tmp_path_factory):
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("media")
    out = d / "src.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=640x360:rate=30:duration=4", "-f", "lavfi", "-i", "sine=frequency=220:duration=4",
                    "-af", "volume='if(lt(mod(t,0.5),0.08),1,0.1)':eval=frame", "-c:v", "libx264", "-c:a", "aac",
                    "-shortest", str(out)], check=True)
    img = d / "img.png"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=400x400",
                    "-frames:v", "1", str(img)], check=True)
    return out, img


def test_beat_detection_on_clicks():
    sr = 22050
    x = np.zeros(sr * 3, dtype=np.float32)
    for t in (0.5, 1.0, 1.5, 2.0, 2.5):
        i = int(t * sr)
        x[i:i + 200] = np.random.default_rng(0).uniform(-1, 1, 200)
    beats = mt.detect_beats(x, sr)
    assert len(beats) >= 4 and all(abs(b - round(b * 2) / 2) < 0.06 for b in beats)


def test_ass_karaoke_and_bold_typography():
    a = engine.build_ass("A", 10, ["Tere bina dil"], "Hook {x}", [])
    assert r"\kf" in a and "Hook (x)" in a
    b = engine.build_ass("B", 5, ["tere bina"], None, [1.0, 2.0])
    assert "TERE" in b and "BINA" in b


def test_plans_respect_variant_rules():
    analysis = [{"start": i * 0.5, "score": s} for i, s in enumerate([0.1, 0.9, 0.3, 0.5, 0.2, 0.4, 0.6, 0.7])]
    c = engine.plan_variant("C", "v.mp4", 4.0, 8.0, beats=[], analysis=analysis, images=["i.png"])
    assert c.segments[0].start == 0.5  # strongest shot first
    assert c.segments[-1].start == c.segments[0].start  # loop-friendly ending
    assert abs(c.duration - 8.0) < 0.05 and any(s.image for s in c.segments)
    b = engine.plan_variant("B", "v.mp4", 4.0, 4.0, beats=[0.5, 1.0, 1.6, 2.2, 3.0], analysis=analysis, images=[])
    assert [round(s.length, 2) for s in b.segments][:3] == [0.5, 0.5, 0.6]


@needs_ffmpeg
def test_render_all_variants_instagram_spec(session, source_video):
    src, img = source_video
    evs = engine.render_request(session, EditRequest(input_path=str(src), lyrics=["Tere bina", "Dil nahi lagda"],
                                                     image_paths=[str(img)], max_duration=5))
    assert [e.status for e in evs] == ["completed"] * 3, [e.error for e in evs]
    for e in evs:
        info = mt.probe(e.output_path)
        assert (info["width"], info["height"]) == (1080, 1920)
        assert info["vcodec"] == "h264" and info["pix_fmt"] == "yuv420p" and info["acodec"] == "aac"
        assert 4.5 <= info["duration"] <= 5.5
    # re-render request is deduplicated
    again = engine.render_request(session, EditRequest(input_path=str(src), variants=["A"], max_duration=5))
    assert again[0].id == evs[0].id


# ---------------------------------------------------------------- API
@pytest.fixture
def api():
    from app.api.server import create_app
    with TestClient(create_app(start_background=False)) as c:
        yield c


def test_dashboard_pages_render(api):
    for page in ["/", "/discoveries", "/competitors", "/recommendations", "/downloader", "/studio", "/analytics",
                 "/reports/latest"]:
        r = api.get(page)
        assert r.status_code == 200, page
    assert "manlaganjot_kaurr" in api.get("/competitors").text


def test_api_flow(api):
    h = api.get("/api/health").json()
    assert h["artist"] == "harman.preet_k" and h["integrations"]["apify"] is False
    r = api.post("/api/discoveries/import", json={"items": [trend_row("API1", "c.a", 50_000, 2_000, 4000, 100,
                                                                      caption="#punjabisongs cover")],
                                                  "urls": ["https://www.instagram.com/reel/API2/"]})
    assert r.json()["new"] == 2
    top = api.get("/api/discoveries").json()
    assert top[0]["url"].endswith("/API1/")
    assert api.delete("/api/competitors/xerr.jr").status_code == 409
    assert api.post("/api/competitors", json={"username": "@New.Page"}).json()["username"] == "new.page"
    assert api.delete("/api/competitors/new.page").status_code == 200
    d = api.post("/api/downloads", json={"urls": ["https://www.instagram.com/reel/API2/"]}).json()
    assert d[0]["status"] == "research_only"
    assert api.post("/api/jobs", json={"type": "rm -rf"}).status_code == 400
    assert api.post("/api/content/generate", json={"language": "hindi"}).json()["source"] == "template"
    assert "disclaimer" in api.get("/api/research/experimental/bot-signals").json()


# ---------------------------------------------------------------- end to end
@needs_ffmpeg
def test_end_to_end_pipeline(source_video):
    """discovery -> recommendations -> drafts -> render (own media) -> pending approval."""
    from bots.download_bot.downloader import import_local_file
    from bots.trend_bot import discovery_agent as da
    src, _ = source_video
    with session_scope() as s:
        import_local_file(s, src, category="own_profile")
        rows = [trend_row("E1", "a.one", 100_000, 5_000, 9000, 200, track="Sohneya", caption="#punjabisongs cover"),
                trend_row("E2", "b.two", 80_000, 4_000, 7000, 150, track="Sohneya", caption="#punjabisongs cover")]
        calls = iter([rows, []])
        run = da.run_discovery(s, lambda q: next(calls), write_report=False)
        jobs.enqueue(s, "pipeline.after_discovery", {"run_id": run.id, "top_n": 1})
    # the render job can be slow; process the queue
    for _ in range(10):
        with session_scope() as s:
            for j in s.scalars(select(jobs.Job).where(jobs.Job.status == "pending")):
                j.run_after = utcnow()
        if not jobs.drain(20):
            break
    with session_scope() as s:
        assert s.scalar(select(ContentDraft)) is not None
        ev = s.scalar(select(EditedVideo))
        assert ev is not None and ev.status == "completed", ev and ev.error
        pj = s.scalar(select(PublishJob))
        assert pj is not None and pj.status == "pending_approval"  # never auto-published


def test_experimental_signals_are_separate(session):
    root = Path(__file__).resolve().parents[1]
    prod_files = list((root / "bots/trend_bot").glob("*.py")) + list((root / "bots/publishing_bot").glob("*.py")) + \
        list((root / "bots/analytics_bot").glob("*.py"))
    for f in prod_files:
        assert "experimental" not in f.read_text(encoding="utf-8"), f
    from bots.research_bot.experimental.bot_traffic import analyse
    for i in range(3):
        session.add(Reel(shortcode=f"C{i}", url=f"https://www.instagram.com/reel/C{i}/", creator_username=f"acct{i}",
                         caption="Same exact promo caption for everyone here", posted_at=datetime(2026, 12, 1, 10, i)))
    session.flush()
    res = analyse(session)
    assert res["coordinated_captions"] and "not evidence" in res["disclaimer"]
