"""Audience Intelligence.

Works purely on observable CONTENT of the reference accounts (hashtags,
audio, formats, captions, public metrics). It does not infer or claim
anything about who follows these accounts — no demographics, no private
follower data. "Audience segment" here means a content-interest cluster.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings, load_json_config
from app.models.entities import Creator, Reel
from app.services import text_utils as tu
from bots.research_bot.competitors import reference_usernames
from bots.trend_bot import scoring

GENERIC_TAGS = {"reels", "reel", "viral", "trending", "explore", "explorepage", "fyp", "foryou", "instagram",
                "instagood", "reelsinstagram", "reelitfeelit", "trend", "viralreels", "instadaily", "love"}
ARTIST_FORMATS = {"cover", "live_performance", "collab", "original_release", "lyric_edit"}
ARTIST_SEGMENTS = {"A", "B", "D"}  # Punjabi + Hindi singer; discovery fits covers


@dataclass
class ReferenceProfile:
    usernames: list[str]
    reels: int = 0
    hashtags: Counter = field(default_factory=Counter)
    audio: Counter = field(default_factory=Counter)
    formats: Counter = field(default_factory=Counter)
    segments: Counter = field(default_factory=Counter)
    hooks: Counter = field(default_factory=Counter)

    @property
    def empty(self) -> bool:
        return self.reels == 0

    def similarity(self, *, hashtags: list[str], audio: str | None, video_format: str | None,
                   segment: str | None, hook_pattern: str | None) -> float | None:
        """0..1 similarity of a piece of content to the reference accounts'
        observed content. None when we have no reference data yet."""
        if self.empty:
            return None
        ref_tags = {t for t, _ in self.hashtags.most_common(60)} - GENERIC_TAGS
        tags = {tu.normalize_tag(h) for h in hashtags} - GENERIC_TAGS
        parts = [tu.jaccard(tags, ref_tags) * 3 if tags and ref_tags else 0.0]  # jaccard is small; amplify
        total = sum(self.segments.values()) or 1
        parts.append(self.segments.get(segment, 0) / total if segment else 0.0)
        ftotal = sum(self.formats.values()) or 1
        parts.append(self.formats.get(video_format, 0) / ftotal if video_format else 0.0)
        parts.append(1.0 if audio and audio.lower() in self.audio else 0.0)
        htotal = sum(self.hooks.values()) or 1
        parts.append(self.hooks.get(hook_pattern, 0) / htotal if hook_pattern else 0.0)
        return round(min(1.0, sum(min(1.0, p) for p in parts) / 3.0), 3)


def build_reference_profile(session: Session) -> ReferenceProfile:
    names = reference_usernames()
    prof = ReferenceProfile(usernames=names)
    for r in session.scalars(select(Reel).where(Reel.creator_username.in_(names))):
        prof.reels += 1
        prof.hashtags.update(tu.normalize_tag(h) for h in (r.hashtags or []))
        if r.audio_track:
            prof.audio[r.audio_track.lower()] += 1
        prof.formats[r.video_format or tu.guess_format(r.caption, r.hashtags) or "unclassified"] += 1
        if r.segment:
            prof.segments[r.segment] += 1
        if r.hook_pattern:
            prof.hooks[r.hook_pattern] += 1
    return prof


def common_interests(session: Session) -> dict[str, Any]:
    """Content interests shared across >=2 reference accounts."""
    names = reference_usernames()
    per_account: dict[str, dict[str, set]] = {n: {"hashtags": set(), "audio": set(), "formats": set(), "segments": set()} for n in names}
    seg_counts: dict[str, Counter] = {n: Counter() for n in names}
    for r in session.scalars(select(Reel).where(Reel.creator_username.in_(names))):
        acc = per_account[r.creator_username]
        acc["hashtags"].update(tu.normalize_tag(h) for h in (r.hashtags or []) if tu.normalize_tag(h) not in GENERIC_TAGS)
        if r.audio_track:
            acc["audio"].add(r.audio_track)
        acc["formats"].add(r.video_format or tu.guess_format(r.caption, r.hashtags) or "unclassified")
        if r.segment:
            acc["segments"].add(r.segment)
            seg_counts[r.creator_username][r.segment] += 1

    def shared(key: str) -> list[tuple[str, int]]:
        c = Counter(x for acc in per_account.values() for x in acc[key])
        return [(k, n) for k, n in c.most_common(25) if n >= 2]

    segments_cfg = load_json_config("segments")["segments"]
    accounts_with_data = [n for n, acc in per_account.items() if any(acc.values())]
    return {
        "accounts": names,
        "accounts_with_data": accounts_with_data,
        "shared_hashtags": shared("hashtags"),
        "shared_audio": shared("audio"),
        "shared_formats": shared("formats"),
        "shared_segments": [(s, n, segments_cfg[s]["name"]) for s, n in shared("segments")],
        "segment_mix_per_account": {n: dict(c) for n, c in seg_counts.items()},
        "disclaimer": "Derived from public content only; says nothing about follower demographics.",
    }


def opportunity_components(*, reel: Reel | None = None, text: str | None = None, hashtags: list[str] | None = None,
                           audio: str | None = None, video_format: str | None = None, segment: str | None = None,
                           hook_pattern: str | None = None, ref: ReferenceProfile | None = None,
                           views_to_followers: float | None = None, engagement: float | None = None,
                           outperf: float | None = None) -> dict[str, float | None]:
    if reel is not None:
        text, hashtags, audio = reel.caption, reel.hashtags or [], reel.audio_track
        video_format, segment, hook_pattern = reel.video_format, reel.segment, reel.hook_pattern
        views_to_followers, engagement, outperf = reel.viral_ratio, reel.engagement_rate, reel.outperformance
    hashtags = hashtags or []
    seg_scores = tu.segment_scores(text, hashtags, audio)
    genre = max(seg_scores.values()) if seg_scores else None
    script = tu.script_hint(text)
    regional = 1.0 if script in {"punjabi", "hindi"} else (seg_scores.get("C") or 0.0) if seg_scores else None
    if segment in {"A", "C"}:
        regional = max(regional or 0.0, 0.7)
    cfg = load_json_config("scoring")
    view_perf = scoring.log_saturate(views_to_followers, cfg["ratio_saturation"])
    if outperf is not None:
        o = scoring.log_saturate(outperf, cfg["ratio_saturation"])
        view_perf = o if view_perf is None else (view_perf + o) / 2
    fmt = video_format or tu.guess_format(text, hashtags)
    promo = 0.0
    if segment in ARTIST_SEGMENTS:
        promo += 0.4
    if fmt in ARTIST_FORMATS:
        promo += 0.4
    if audio:
        promo += 0.2  # an identifiable song the artist can cover/duet
    return {
        "genre_relevance": genre,
        "content_similarity": ref.similarity(hashtags=hashtags, audio=audio, video_format=fmt, segment=segment,
                                             hook_pattern=hook_pattern) if ref else None,
        "engagement": scoring.linear_saturate(engagement, cfg["engagement_saturation"]),
        "view_performance": view_perf,
        "regional_relevance": regional,
        "artist_promotion": round(min(1.0, promo), 3),
    }


def score_opportunity(**kwargs: Any) -> dict[str, Any]:
    comps = opportunity_components(**kwargs)
    score, conf = scoring.opportunity_score(comps)
    return {"score": score, "confidence": conf, "components": comps}


def audience_overview(session: Session) -> dict[str, Any]:
    ref = build_reference_profile(session)
    segments_cfg = load_json_config("segments")["segments"]
    seg_stats = []
    for seg_id, seg in segments_cfg.items():
        reels = list(session.scalars(select(Reel).where(Reel.segment == seg_id)))
        ratios = [r.viral_ratio for r in reels if r.viral_ratio is not None]
        ers = [r.engagement_rate for r in reels if r.engagement_rate is not None]
        seg_stats.append({
            "id": seg_id, "name": seg["name"], "interests": seg["interests"], "reels": len(reels),
            "median_views_to_followers": round(sorted(ratios)[len(ratios) // 2], 3) if ratios else None,
            "median_engagement_rate": round(sorted(ers)[len(ers) // 2], 4) if ers else None,
            "reference_reels": ref.segments.get(seg_id, 0),
        })
    return {"artist": get_settings().artist_username, "segments": seg_stats,
            "common_interests": common_interests(session), "reference_reels": ref.reels,
            "competitors": [c.username for c in session.scalars(select(Creator).where(Creator.is_competitor))]}
