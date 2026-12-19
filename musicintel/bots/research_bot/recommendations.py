"""Content Recommendation Engine.

For every discovered trend (and every promising Reel) produce:
 1. target audience segment   2. Reel format   3. opening hook
 4. caption                   5. hashtags      6. music category
 7. connection to the artist account (@harman.preet_k)
plus a suggested editing variant (A/B/C) for the Video Editing Engine.

Recommendations are ORIGINAL adaptations — never re-uploads of the source.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings, load_json_config
from app.models.entities import Recommendation, Reel, Trend
from app.services import text_utils as tu
from bots.content_bot import strategies as st
from bots.research_bot.audience import GENERIC_TAGS, ReferenceProfile, score_opportunity

FORMAT_LABEL = {
    "cover": "Face-to-camera cover (first line sung in the first 2 seconds), lyric captions",
    "lyric_edit": "Cinematic lyric edit: slow zoom, highlighted words, dark grade",
    "beatbox": "Beatbox + vocal layering, beat-synced cuts",
    "collab": "Split-screen duet / collab invite",
    "comedy": "Short skit that resolves into a singing moment",
    "live_performance": "Live jam / riyaz clip with natural room sound",
    "original_release": "Snippet teaser of an original with a strong hook line",
}
MUSIC_CATEGORY = {"A": "Punjabi romantic / Sufi vocals", "B": "Hindi romantic / heartbreak / nostalgic",
                  "C": "Haryanvi & regional beats", "D": "Covers & emerging music"}


def _artist() -> str:
    return get_settings().artist_username


def _hook(segment: str, mood: str | None, hook_pattern: str | None, label: str) -> str:
    strat = st.strategy_for(segment=segment)
    base = strat.hooks.get(mood or "", strat.hooks["default"])
    if hook_pattern == "question" and "?" not in base:
        return base.rstrip(" .!") + "?"
    if hook_pattern == "pov":
        return f"POV: {label} hits different in live vocals"
    if hook_pattern == "underrated":
        return "Underrated gaana alert 🚨 " + base
    return base


def build_recommendation(*, title: str, segment: str | None, video_format: str | None, mood: str | None,
                         hook_pattern: str | None, audio_track: str | None, audio_artist: str | None,
                         hashtags: list[str], reason: str) -> dict[str, Any]:
    segment = segment or "D"
    strat = st.strategy_for(segment=segment)
    fmt = video_format if video_format in FORMAT_LABEL else None
    reel_format = FORMAT_LABEL.get(fmt or "", load_json_config("segments")["segments"][segment]["default_format"])
    caption_tmpl = strat.captions.get(mood or "", strat.captions["default"])
    caption = st.render(caption_tmpl, song=audio_track, song_artist=audio_artist)
    trend_tags = [h for h in (tu.normalize_tag(x) for x in hashtags) if h not in GENERIC_TAGS][:4]
    variant = st.FORMAT_VARIANT.get(fmt or "") or st.VARIANT_FOR_MOOD.get(mood or "", "C")
    if audio_track:
        connection = (f"@{_artist()} records an original vocal cover of '{audio_track}'"
                      f"{f' by {audio_artist}' if audio_artist else ''} (licensed/original audio only), "
                      f"posts with the trend hashtags, and pins a comment linking the full version.")
    else:
        connection = (f"@{_artist()} adapts the trend with original vocals in a {segment}-segment style; "
                      f"use an original or properly licensed track and end with a follow CTA.")
    return {
        "title": title[:255],
        "segment": segment,
        "reel_format": reel_format,
        "hook": _hook(segment, mood, hook_pattern, audio_track or title),
        "caption": caption + "\n\n" + st.render(strat.ctas[0]),
        "hashtags": st.hashtags_for(segment, trend_tags),
        "music_category": MUSIC_CATEGORY.get(segment, "Covers & emerging music"),
        "artist_connection": connection + f" Why: {reason}",
        "editing_variant": variant,
    }


def recommend_for_trend(session: Session, trend: Trend, ref: ReferenceProfile | None) -> Recommendation:
    examples = list(session.scalars(select(Reel).where(Reel.url.in_(trend.example_urls or []))))
    hashtags = [h for r in examples for h in (r.hashtags or [])]
    sample = examples[0] if examples else None
    mood = tu.detect_mood(" ".join(r.caption or "" for r in examples), hashtags)
    reason = (f"{trend.kind} '{trend.label}' used by {trend.creator_count} creators in {trend.reel_count} Reels"
              + (f", median views/followers {trend.median_ratio:.2f}" if trend.median_ratio else "")
              + (" — emerging" if trend.is_emerging else ""))
    data = build_recommendation(
        title=f"{trend.kind.title()} trend: {trend.label}",
        segment=trend.segment or (sample.segment if sample else None),
        video_format=trend.key if trend.kind == "format" else (sample.video_format if sample else None),
        mood=mood, hook_pattern=trend.key if trend.kind == "hook" else (sample.hook_pattern if sample else None),
        audio_track=trend.label if trend.kind == "audio" else (sample.audio_track if sample else None),
        audio_artist=sample.audio_artist if (sample and trend.kind == "audio") else None,
        hashtags=hashtags + ([trend.key] if trend.kind == "hashtag" else []), reason=reason)
    opp = score_opportunity(text=" ".join(r.caption or "" for r in examples), hashtags=hashtags,
                            audio=sample.audio_track if sample else None, video_format=sample.video_format if sample else None,
                            segment=data["segment"], hook_pattern=sample.hook_pattern if sample else None, ref=ref,
                            views_to_followers=trend.median_ratio)
    rec = session.scalar(select(Recommendation).where(Recommendation.trend_id == trend.id, Recommendation.status == "new"))
    if rec is None:
        rec = Recommendation(trend_id=trend.id, **data)
        session.add(rec)
    else:
        for k, v in data.items():
            setattr(rec, k, v)
    rec.opportunity_score = opp["score"]
    return rec


def recommend_for_reel(session: Session, reel: Reel, ref: ReferenceProfile | None) -> Recommendation:
    data = build_recommendation(
        title=f"Adapt: {reel.audio_track or reel.hook or reel.shortcode}",
        segment=reel.segment, video_format=reel.video_format, mood=tu.detect_mood(reel.caption, reel.hashtags),
        hook_pattern=reel.hook_pattern, audio_track=reel.audio_track, audio_artist=reel.audio_artist,
        hashtags=reel.hashtags or [], reason=reel.why_interesting or "promising discovery")
    rec = session.scalar(select(Recommendation).where(Recommendation.reel_id == reel.id, Recommendation.status == "new"))
    if rec is None:  # one open idea per song/hook: don't repeat it for every Reel using the same audio
        rec = session.scalar(select(Recommendation).where(Recommendation.title == data["title"][:255],
                                                          Recommendation.reel_id.is_not(None),
                                                          Recommendation.status == "new"))
        if rec is not None and (rec.opportunity_score or 0) >= (score_opportunity(reel=reel, ref=ref)["score"] or 0):
            return rec
    if rec is None:
        rec = Recommendation(reel_id=reel.id, **data)
        session.add(rec)
    else:
        for k, v in data.items():
            setattr(rec, k, v)
    rec.opportunity_score = score_opportunity(reel=reel, ref=ref)["score"]
    return rec
