from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models.entities import Creator, Recommendation, Reel, ReelSnapshot, Trend
from bots.research_bot import audience, competitors
from bots.trend_bot import discovery_agent as da
from tests.conftest import trend_row


def make_fetcher(rows_by_call):
    calls = {"n": 0}

    def fetch(queries):
        i = calls["n"]
        calls["n"] += 1
        rows = rows_by_call[i] if i < len(rows_by_call) else []
        if isinstance(rows, Exception):
            raise rows
        return rows
    return fetch


BATCH1 = [
    {"type": "digest", "summary": "Covers are working", "medianViews": 5000},
    trend_row("R1", "singer.one", 200_000, 10_000, 15_000, 400, track="Tere Bina", caption="Tere bina dil 💔 #punjabisongs #punjabicover",
              hookPattern="question"),
    trend_row("R2", "singer.two", 90_000, 8_000, 6_000, 200, track="Tere Bina", caption="ishq cover #punjabisongs #sufimusic"),
    trend_row("R3", "big.page", 300_000, 3_000_000, 2_000, 30, track="Other", caption="#reels"),
]
BATCH2 = [trend_row("R4", "hindi.voice", 50_000, 5_000, 4_000, 90, track="Kesariya", caption="#hindisongs #sadsongs heartbreak",
                    tag="sadsongs")]


def test_discovery_run_scores_dedupes_and_reports(session):
    run = da.run_discovery(session, make_fetcher([BATCH1, BATCH2]))
    session.commit()
    assert run.status == "succeeded"
    assert run.new_reels == 4 and run.duplicates == 0
    assert run.digests and run.digests[0]["summary"] == "Covers are working"
    r1 = session.scalar(select(Reel).where(Reel.shortcode == "R1"))
    r3 = session.scalar(select(Reel).where(Reel.shortcode == "R3"))
    assert r1.viral_ratio == 20.0 and r1.segment == "A" and r1.category == "punjabi"
    assert r1.viral_score > r3.viral_score  # ratio, not raw views
    assert r1.is_promising and not r3.is_promising
    assert "views vs followers" in r1.why_interesting
    assert "@harman.preet_k" in r1.adaptation and "do not reuse the source video" in r1.adaptation
    # trend: same audio by 2 creators
    t = session.scalar(select(Trend).where(Trend.kind == "audio"))
    assert t and t.creator_count == 2 and t.is_emerging
    recs = list(session.scalars(select(Recommendation)))
    assert recs
    for rec in recs:  # all 7 required recommendation fields present
        assert rec.segment and rec.reel_format and rec.hook and rec.caption and rec.hashtags
        assert rec.music_category and "@harman.preet_k" in rec.artist_connection
    assert Path(run.report_path).exists()
    assert Path(run.report_path).with_suffix(".json").exists()
    assert "Top discoveries" in Path(run.report_path).read_text(encoding="utf-8")

    # second run: previously discovered reels detected, snapshot history grows
    run2 = da.run_discovery(session, make_fetcher([[trend_row("R1", "singer.one", 400_000, 10_000, 30_000, 800,
                                                              track="Tere Bina")], []]), write_report=False)
    assert run2.duplicates == 1 and run2.new_reels == 0
    r1 = session.scalar(select(Reel).where(Reel.shortcode == "R1"))
    assert r1.times_seen == 2 and r1.views == 400_000
    assert session.scalar(select(func.count(ReelSnapshot.id)).where(ReelSnapshot.reel_id == r1.id)) == 2


def test_growth_from_snapshots(session):
    da.run_discovery(session, make_fetcher([[trend_row("G1", "c.one", 10_000, 10_000, 500, 10)], []]), write_report=False)
    reel = session.scalar(select(Reel).where(Reel.shortcode == "G1"))
    snap = session.scalar(select(ReelSnapshot).where(ReelSnapshot.reel_id == reel.id))
    snap.captured_at -= timedelta(days=1)
    session.flush()
    da.run_discovery(session, make_fetcher([[trend_row("G1", "c.one", 30_000, 10_000, 1500, 30)], []]), write_report=False)
    assert session.scalar(select(Reel).where(Reel.shortcode == "G1")).score_breakdown["inputs"]["growth_per_day"] == pytest.approx(2.0, rel=0.01)


def test_outperformance_needs_history(session):
    rows = [trend_row(f"H{i}", "steady.creator", 10_000, None, 100, 5) for i in range(4)]
    rows.append(trend_row("HX", "steady.creator", 60_000, None, 3000, 50))
    da.run_discovery(session, make_fetcher([rows, []]), write_report=False)
    hx = session.scalar(select(Reel).where(Reel.shortcode == "HX"))
    assert hx.outperformance == 6.0
    assert "creator's usual views" in hx.why_interesting


def test_failed_batch_marks_partial(session):
    run = da.run_discovery(session, make_fetcher([RuntimeError("apify down"), BATCH2]), write_report=False)
    assert run.status == "partial" and "apify down" in run.error and run.new_reels == 1


def test_top_discoveries_and_output_contract(session):
    da.run_discovery(session, make_fetcher([BATCH1, BATCH2]), write_report=False)
    top = da.top_discoveries(session, 50)
    assert len(top) <= 50 and top == sorted(top, key=lambda r: -r.viral_score)
    out = da.reel_output(top[0])
    for key in ("url", "creator", "views", "likes", "comments", "followers", "viral_ratio", "audio", "caption",
                "hashtags", "content_category", "why_interesting", "suggested_adaptation"):
        assert key in out


# ---------------------------------------------------------------- competitors
def test_reference_accounts_are_permanent(session):
    refs = {c.username for c in session.scalars(select(Creator).where(Creator.is_permanent))}
    assert refs == {"manlaganjot_kaurr", "aryan.bawaaa", "xerr.jr"}
    for c in session.scalars(select(Creator).where(Creator.is_permanent)):
        assert c.followers is None  # nothing invented
    with pytest.raises(competitors.ProtectedProfileError):
        competitors.remove_competitor(session, "xerr.jr")
    competitors.seed_competitors(session)  # idempotent
    assert session.scalar(select(func.count(Creator.id)).where(Creator.is_permanent)) == 3


def _import_refs(session):
    competitors.import_competitor_data(session, "manlaganjot_kaurr", {"followersCount": 20000, "biography": "Punjabi vocals 🎶"}, [
        {"url": "https://www.instagram.com/reel/M1/", "caption": "Sohneya cover 💛 #punjabicover #sufimusic @aryan.bawaaa",
         "videoPlayCount": 40000, "likesCount": 3000, "commentsCount": 80, "timestamp": "2026-12-01T10:00:00Z",
         "musicInfo": {"song_name": "Sohneya"}},
        {"url": "https://www.instagram.com/reel/M2/", "caption": "Ishq live riyaz #punjabicover #livevocals",
         "videoPlayCount": 25000, "likesCount": 2000, "commentsCount": 40, "timestamp": "2026-12-04T10:00:00Z"},
    ])
    competitors.import_competitor_data(session, "aryan.bawaaa", {"followersCount": 50000}, [
        {"url": "https://www.instagram.com/reel/A1/", "caption": "Desi beatbox x punjabi #punjabicover #beatbox",
         "videoPlayCount": 90000, "likesCount": 7000, "commentsCount": 120, "timestamp": "2026-12-02T10:00:00Z",
         "musicInfo": {"song_name": "Sohneya"}, "coauthorProducers": [{"username": "xerr.jr"}]},
    ])


def test_competitor_analysis_uses_observed_data(session):
    _import_refs(session)
    rows = {r["username"]: r for r in competitors.comparison(session)}
    m = rows["manlaganjot_kaurr"]
    assert m["followers"] == 20000 and m["reels_observed"] == 2
    assert m["posting"]["posts_per_week"] is not None and m["posting"]["median_gap_days"] == 3.0
    assert m["captions"]["emoji_share"] == 0.5
    assert ("punjabicover", 2) in m["top_hashtags"]
    assert "aryan.bawaaa" in m["cross_competitor_mentions"]
    assert rows["aryan.bawaaa"]["collaborations"][0][0] == "xerr.jr"
    x = rows["xerr.jr"]
    assert x["followers"] is None and x["reels_observed"] == 0 and x["median_views"] is None


def test_common_interests_and_no_demographics(session):
    _import_refs(session)
    ci = audience.common_interests(session)
    assert ("punjabicover", 2) in ci["shared_hashtags"]
    assert ("Sohneya", 2) in ci["shared_audio"]
    overview = audience.audience_overview(session)
    flat = str(overview).lower()
    for word in ("age", "gender", "female", "male", "city"):
        assert f"'{word}'" not in flat
    ref = audience.build_reference_profile(session)
    sim = ref.similarity(hashtags=["punjabicover", "sufimusic"], audio="Sohneya", video_format="cover",
                         segment="A", hook_pattern=None)
    unrelated = ref.similarity(hashtags=["gym"], audio=None, video_format=None, segment=None, hook_pattern=None)
    assert sim > unrelated


def test_opportunity_score_components(session):
    _import_refs(session)
    ref = audience.build_reference_profile(session)
    res = audience.score_opportunity(text="Punjabi sufi cover", hashtags=["punjabicover"], audio="Sohneya",
                                     video_format="cover", segment="A", ref=ref, views_to_followers=5.0, engagement=0.08)
    assert set(res["components"]) == {"genre_relevance", "content_similarity", "engagement", "view_performance",
                                      "regional_relevance", "artist_promotion"}
    assert res["score"] > 50


def test_reference_similarity_feeds_discovery_scoring(session):
    _import_refs(session)
    da.run_discovery(session, make_fetcher([[trend_row("S1", "new.singer", 20_000, 5_000, 1000, 20, track="Sohneya",
                                                       caption="#punjabicover #sufimusic cover")], []]), write_report=False)
    reel = session.scalar(select(Reel).where(Reel.shortcode == "S1"))
    assert reel.score_breakdown["components"]["reference_similarity"] > 0.3
