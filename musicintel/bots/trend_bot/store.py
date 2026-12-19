"""Reel persistence: duplicate detection, snapshots and derived metrics."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Creator, CreatorSnapshot, Reel, ReelSnapshot, utcnow
from app.models.schemas import NormalizedReel
from app.services import text_utils as tu
from bots.trend_bot import scoring

_METRIC_FIELDS = ("views", "likes", "comments")
_TEXT_FIELDS = ("caption", "audio_track", "audio_artist", "audio_id", "is_original_audio", "video_format",
                "hook", "hook_pattern", "posted_at", "duration_sec")


def is_known(session: Session, shortcode: str) -> bool:
    return session.scalar(select(Reel.id).where(Reel.shortcode == shortcode)) is not None


def _touch_creator(session: Session, username: str, followers: int | None) -> Creator:
    creator = session.scalar(select(Creator).where(Creator.username == username))
    if creator is None:
        creator = Creator(username=username, profile_url=f"https://www.instagram.com/{username}/")
        session.add(creator)
        session.flush()
    creator.last_seen_at = utcnow()
    if followers is not None:
        changed = creator.followers != followers
        creator.followers = followers
        recent = session.scalar(select(CreatorSnapshot).where(
            CreatorSnapshot.creator_id == creator.id,
            CreatorSnapshot.captured_at >= utcnow() - timedelta(hours=12)))
        if changed or recent is None:
            session.add(CreatorSnapshot(creator_id=creator.id, followers=followers, source="discovery"))
    return creator


def creator_history_views(session: Session, username: str, exclude_id: int | None = None) -> list[int]:
    q = select(Reel.views).where(Reel.creator_username == username, Reel.views.is_not(None))
    if exclude_id is not None:
        q = q.where(Reel.id != exclude_id)
    return [v for v in session.scalars(q)]


def upsert_reel(session: Session, norm: NormalizedReel, *, source: str = "apify", competitor: bool = False,
                category: str | None = None, segment: str | None = None) -> tuple[Reel, bool]:
    reel = session.scalar(select(Reel).where(Reel.shortcode == norm.shortcode))
    created = reel is None
    if created:
        reel = Reel(shortcode=norm.shortcode, url=norm.url, source=source, discovered_at=utcnow())
        session.add(reel)
    else:
        reel.times_seen = (reel.times_seen or 1) + 1
    reel.last_seen_at = utcnow()
    reel.source_query = norm.source_query or reel.source_query
    if norm.creator_username:
        reel.creator_username = norm.creator_username
    for f in _TEXT_FIELDS:
        val = getattr(norm, f)
        if val is not None:
            setattr(reel, f, val)
    for f in _METRIC_FIELDS:
        val = getattr(norm, f)
        if val is not None:
            setattr(reel, f, val)
    reel.hashtags = norm.hashtags or reel.hashtags or []
    reel.mentions = norm.mentions or reel.mentions or []
    reel.collaborators = norm.collaborators or reel.collaborators or []
    if norm.followers is not None:
        reel.followers_at_capture = norm.followers
    if norm.raw is not None:
        reel.raw = norm.raw
    reel.is_competitor_content = reel.is_competitor_content or competitor

    if reel.creator_username:
        creator = _touch_creator(session, reel.creator_username, norm.followers)
        reel.creator_id = creator.id
        reel.is_competitor_content = reel.is_competitor_content or creator.is_competitor
        if reel.followers_at_capture is None and creator.followers is not None:
            reel.followers_at_capture = creator.followers

    # classification
    if not reel.video_format:
        reel.video_format = tu.guess_format(reel.caption, reel.hashtags)
    seg, _ = tu.classify_segment(reel.caption, reel.hashtags, reel.audio_track, default=segment)
    reel.segment = segment if (segment and not seg) else (seg or reel.segment)
    if category:
        reel.category = category
    elif not reel.category:
        mood = tu.detect_mood(reel.caption, reel.hashtags)
        reel.category = mood if mood in {"romantic", "heartbreak", "nostalgic"} else (
            {"A": "punjabi", "B": "hindi", "C": "haryanvi", "D": "discovery"}.get(reel.segment or ""))

    session.flush()
    # derived metrics
    reel.viral_ratio = scoring.views_to_followers(reel.views, reel.followers_at_capture)
    reel.engagement_rate = scoring.engagement_rate(reel.likes, reel.comments, reel.views)
    if reel.creator_username:
        reel.outperformance = scoring.outperformance(
            reel.views, creator_history_views(session, reel.creator_username, exclude_id=reel.id))
    if any(getattr(norm, f) is not None for f in _METRIC_FIELDS) or norm.followers is not None:
        session.add(ReelSnapshot(reel_id=reel.id, views=norm.views, likes=norm.likes,
                                 comments=norm.comments, followers=norm.followers))
    session.flush()
    return reel, created


def reel_growth(session: Session, reel: Reel) -> float | None:
    snaps = session.scalars(select(ReelSnapshot).where(ReelSnapshot.reel_id == reel.id))
    return scoring.growth_rate((s.captured_at.timestamp(), s.views) for s in snaps)
