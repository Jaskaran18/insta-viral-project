"""Competitor Intelligence Bot.

* The three reference accounts are permanent rows (``is_permanent``),
  re-seeded idempotently on every start and protected from deletion.
* Data comes only from observable public content: Apify scraper output,
  or a manual JSON import. Nothing is invented; unknown values stay NULL
  and analyses report their data coverage.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from statistics import mean, median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import load_json_config
from app.core.logging import get_logger
from app.models.entities import Creator, CreatorSnapshot, Reel, utcnow
from app.services import apify_client as ac
from app.services import text_utils as tu
from bots.trend_bot import scoring

log = get_logger("research.competitors")
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2764\uFE0F]")
CTA_RE = re.compile(r"\b(follow|share|save|tag|comment|link in bio|subscribe|stream|out now)\b", re.I)


class ProtectedProfileError(Exception):
    pass


def reference_usernames() -> list[str]:
    return [c["username"].lower() for c in load_json_config("competitors")["competitors"]]


def seed_competitors(session: Session) -> list[Creator]:
    out = []
    for c in load_json_config("competitors")["competitors"]:
        username = c["username"].lower()
        creator = session.scalar(select(Creator).where(Creator.username == username))
        if creator is None:
            creator = Creator(username=username)
            session.add(creator)
        creator.profile_url = c.get("url") or f"https://www.instagram.com/{username}/"
        creator.is_competitor = True
        creator.is_reference = bool(c.get("is_reference", True))
        creator.is_permanent = True
        creator.notes = creator.notes or c.get("notes")
        out.append(creator)
    session.flush()
    return out


def add_competitor(session: Session, username: str, notes: str | None = None) -> Creator:
    username = username.lstrip("@").lower()
    creator = session.scalar(select(Creator).where(Creator.username == username))
    if creator is None:
        creator = Creator(username=username, profile_url=f"https://www.instagram.com/{username}/")
        session.add(creator)
    creator.is_competitor = True
    creator.notes = notes or creator.notes
    session.flush()
    return creator


def remove_competitor(session: Session, username: str) -> None:
    creator = session.scalar(select(Creator).where(Creator.username == username.lower()))
    if creator is None:
        return
    if creator.is_permanent:
        raise ProtectedProfileError(f"@{username} is a permanent reference profile")
    creator.is_competitor = False


# ---------------------------------------------------------------------------
# Ingestion (shared by Apify collector and manual import)
# ---------------------------------------------------------------------------
def get_or_create_creator(session: Session, username: str) -> Creator:
    username = username.lower()
    creator = session.scalar(select(Creator).where(Creator.username == username))
    if creator is None:
        creator = Creator(username=username, profile_url=f"https://www.instagram.com/{username}/")
        session.add(creator)
        session.flush()
    return creator


def record_profile(session: Session, creator: Creator, profile: dict[str, Any], source: str) -> None:
    followers = ac._to_int(ac._first(profile, "followersCount", "followers", "follower_count", "followers_count"))
    following = ac._to_int(ac._first(profile, "followsCount", "following", "follows_count"))
    posts = ac._to_int(ac._first(profile, "postsCount", "posts", "media_count"))
    creator.full_name = ac._first(profile, "fullName", "full_name", "name") or creator.full_name
    creator.biography = ac._first(profile, "biography", "bio") or creator.biography
    creator.external_url = ac._first(profile, "externalUrl", "external_url") or creator.external_url
    if followers is not None:
        creator.followers = followers
    if following is not None:
        creator.following = following
    if posts is not None:
        creator.posts_count = posts
    creator.profile_refreshed_at = utcnow()
    if followers is not None or posts is not None:
        session.add(CreatorSnapshot(creator_id=creator.id, followers=followers, posts_count=posts, source=source))


def import_competitor_data(session: Session, username: str, profile: dict[str, Any] | None,
                           posts: list[dict[str, Any]], source: str = "manual") -> dict[str, int]:
    from bots.trend_bot.store import upsert_reel  # local import avoids cycle
    creator = get_or_create_creator(session, username)
    creator.last_seen_at = utcnow()
    if profile:
        record_profile(session, creator, profile, source)
    new = dup = 0
    for item in posts:
        item = dict(item)
        item.setdefault("ownerUsername", creator.username)
        norm = ac.normalize_reel(item)
        if norm is None:
            continue
        if norm.followers is None:
            norm.followers = creator.followers
        reel, created = upsert_reel(session, norm, source=source, competitor=creator.is_competitor)
        new += int(created)
        dup += int(not created)
    session.flush()
    return {"new": new, "updated": dup}


def collect_competitors(session: Session, client: ac.ApifyClient, usernames: list[str] | None = None) -> dict[str, Any]:
    """Refresh competitor profiles + recent posts via a configurable Apify scraper.
    The actor and its input template live in config/competitor_collector.json."""
    cfg = load_json_config("competitor_collector")
    usernames = usernames or [c.username for c in session.scalars(select(Creator).where(Creator.is_competitor))]
    urls = [f"https://www.instagram.com/{u}/" for u in usernames]
    summary: dict[str, Any] = {"profiles": 0, "posts": 0}
    for mode in ("details", "posts"):
        tmpl = dict(cfg["inputs"][mode])
        tmpl[cfg["url_field"]] = urls
        items = client.run_actor(cfg["actor_id"], tmpl)
        if mode == "details":
            for prof in items:
                u = (ac._first(prof, "username", "ownerUsername") or "").lower()
                if u in usernames:
                    record_profile(session, get_or_create_creator(session, u), prof, "apify")
                    summary["profiles"] += 1
                    latest = prof.get("latestPosts") or []
                    if latest:
                        summary["posts"] += import_competitor_data(session, u, None, latest, "apify")["new"]
        else:
            by_user: dict[str, list[dict]] = {}
            for it in items:
                u = (ac._first(it, "ownerUsername", "owner.username", "username") or "").lower()
                if u in usernames:
                    by_user.setdefault(u, []).append(it)
            for u, posts in by_user.items():
                summary["posts"] += import_competitor_data(session, u, None, posts, "apify")["new"]
    return summary


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
def _median(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(median(xs), 4) if xs else None


def posting_frequency(dates: list[datetime]) -> dict[str, float | None]:
    dates = sorted(d for d in dates if d)
    if len(dates) < 2:
        return {"posts_per_week": None, "median_gap_days": None, "observed_span_days": None}
    span = (dates[-1] - dates[0]).total_seconds() / 86400
    gaps = [(b - a).total_seconds() / 86400 for a, b in zip(dates, dates[1:])]
    return {"posts_per_week": round(len(dates) / max(span, 1) * 7, 2),
            "median_gap_days": round(median(gaps), 2), "observed_span_days": round(span, 1)}


def caption_patterns(captions: list[str]) -> dict[str, Any]:
    caps = [c for c in captions if c]
    if not caps:
        return {"count": 0}
    first_words = Counter((tu.tokenize(c) or [""])[0] for c in caps)
    repeated = Counter(c.strip().lower() for c in caps)
    lines = Counter(l.strip().lower() for c in caps for l in c.splitlines() if 3 < len(l.strip()) < 80)
    scripts = Counter(tu.script_hint(c) or "latin" for c in caps)
    return {
        "count": len(caps),
        "avg_length": round(mean(len(c) for c in caps), 1),
        "emoji_share": round(sum(bool(EMOJI_RE.search(c)) for c in caps) / len(caps), 3),
        "question_share": round(sum("?" in c for c in caps) / len(caps), 3),
        "cta_share": round(sum(bool(CTA_RE.search(c)) for c in caps) / len(caps), 3),
        "hashtags_per_caption": round(mean(len(tu.extract_hashtags(c)) for c in caps), 2),
        "top_first_words": first_words.most_common(5),
        "repeated_captions": [(c[:80], n) for c, n in repeated.most_common(3) if n > 1],
        "recurring_lines": [(l[:80], n) for l, n in lines.most_common(5) if n > 1],
        "script_mix": dict(scripts),
    }


def analyse_competitor(session: Session, creator: Creator) -> dict[str, Any]:
    reels = list(session.scalars(select(Reel).where(Reel.creator_username == creator.username)))
    snaps = list(session.scalars(select(CreatorSnapshot).where(CreatorSnapshot.creator_id == creator.id)
                                 .order_by(CreatorSnapshot.captured_at)))
    follower_growth = None
    fs = [s for s in snaps if s.followers is not None]
    if len(fs) >= 2 and fs[0].followers:
        follower_growth = round((fs[-1].followers - fs[0].followers) / fs[0].followers, 4)
    views = [r.views for r in reels if r.views is not None]
    ers = [scoring.engagement_rate(r.likes, r.comments, r.views) for r in reels]
    ratios = [scoring.views_to_followers(r.views, creator.followers) for r in reels]
    seg_counter = Counter(r.segment for r in reels if r.segment)
    competitors = set(reference_usernames()) | {c.username for c in session.scalars(select(Creator).where(Creator.is_competitor))}
    mentions = Counter(m for r in reels for m in (r.mentions or []))
    collabs = Counter(c for r in reels for c in (r.collaborators or []))
    audio = Counter(f"{r.audio_track} — {r.audio_artist}" if r.audio_artist else r.audio_track
                    for r in reels if r.audio_track)
    original_known = [r.is_original_audio for r in reels if r.is_original_audio is not None]
    return {
        "username": creator.username,
        "profile_url": creator.profile_url,
        "is_reference": creator.is_reference,
        "full_name": creator.full_name,
        "biography": creator.biography,
        "followers": creator.followers,
        "following": creator.following,
        "posts_count": creator.posts_count,
        "follower_growth": follower_growth,
        "profile_refreshed_at": creator.profile_refreshed_at.isoformat() if creator.profile_refreshed_at else None,
        "reels_observed": len(reels),
        "posting": posting_frequency([r.posted_at for r in reels if r.posted_at]),
        "formats": Counter(r.video_format or tu.guess_format(r.caption, r.hashtags) or "unclassified" for r in reels).most_common(6),
        "hook_patterns": Counter(r.hook_pattern for r in reels if r.hook_pattern).most_common(5),
        "captions": caption_patterns([r.caption for r in reels if r.caption]),
        "top_hashtags": tu.top_counts([h for r in reels for h in (r.hashtags or [])], 15),
        "top_audio": audio.most_common(8),
        "original_audio_share": round(sum(original_known) / len(original_known), 3) if original_known else None,
        "segments": dict(seg_counter),
        "median_views": _median(views),
        "median_likes": _median([r.likes for r in reels if r.likes is not None]),
        "median_comments": _median([r.comments for r in reels if r.comments is not None]),
        "median_engagement_rate": _median([e for e in ers if e is not None]),
        "median_views_to_followers": _median([r for r in ratios if r is not None]),
        "collaborations": collabs.most_common(10),
        "mentions": mentions.most_common(10),
        "cross_competitor_mentions": sorted({m for m in list(mentions) + list(collabs) if m in competitors and m != creator.username}),
        "data_coverage": {
            "has_profile": creator.followers is not None,
            "reels_with_views": len(views),
            "reels_with_dates": sum(1 for r in reels if r.posted_at),
            "note": "Only public, observed data. Empty fields mean not yet collected — not zero.",
        },
    }


def comparison(session: Session) -> list[dict[str, Any]]:
    creators = session.scalars(select(Creator).where(Creator.is_competitor)
                               .order_by(Creator.is_permanent.desc(), Creator.username))
    return [analyse_competitor(session, c) for c in creators]
