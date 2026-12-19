"""Repeated-pattern and emerging-trend detection over discovered Reels.

Groups recent Reels by audio, hashtag, hook pattern and editing format.
A group is a trend when >= N distinct creators use it. It is *emerging*
when its count in the current window grew vs the previous window (or it
is new) and its median views/followers is not below the overall median.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import load_json_config
from app.models.entities import Reel, Trend, utcnow
from app.services import text_utils as tu
from bots.research_bot.audience import GENERIC_TAGS


def _keys(r: Reel) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    if r.audio_id or r.audio_track:
        if not r.is_original_audio:
            key = r.audio_id or (r.audio_track or "").lower()
            label = r.audio_track + (f" — {r.audio_artist}" if r.audio_artist else "") if r.audio_track else key
            out.append(("audio", key, label))
    for h in r.hashtags or []:
        h = tu.normalize_tag(h)
        if h and h not in GENERIC_TAGS:
            out.append(("hashtag", h, "#" + h))
    if r.hook_pattern and r.hook_pattern != "plain statement":
        out.append(("hook", r.hook_pattern, r.hook_pattern.replace("_", " ")))
    if r.video_format:
        out.append(("format", r.video_format, r.video_format.replace("_", " ")))
    return out


def detect_trends(session: Session, window_days: int = 7) -> list[Trend]:
    cfg = load_json_config("discovery")
    min_creators = cfg.get("emerging_trend_min_creators", 2)
    now = utcnow()
    cur_start, prev_start = now - timedelta(days=window_days), now - timedelta(days=2 * window_days)
    recent = list(session.scalars(select(Reel).where(Reel.last_seen_at >= prev_start)))

    groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(lambda: {"cur": [], "prev": [], "label": ""})
    for r in recent:
        bucket = "cur" if r.last_seen_at >= cur_start else "prev"
        for kind, key, label in _keys(r):
            g = groups[(kind, key)]
            g[bucket].append(r)
            g["label"] = label

    all_ratios = [r.viral_ratio for r in recent if r.viral_ratio is not None and r.last_seen_at >= cur_start]
    overall_ratio = median(all_ratios) if all_ratios else None
    trends: list[Trend] = []
    for (kind, key), g in groups.items():
        cur: list[Reel] = g["cur"]
        creators = {r.creator_username for r in cur if r.creator_username}
        if len(creators) < min_creators:
            continue
        views = [r.views for r in cur if r.views is not None]
        ratios = [r.viral_ratio for r in cur if r.viral_ratio is not None]
        med_ratio = round(median(ratios), 3) if ratios else None
        prev_count = len(g["prev"])
        growth = round((len(cur) - prev_count) / prev_count, 3) if prev_count else None
        trend = session.scalar(select(Trend).where(Trend.kind == kind, Trend.key == key[:255]))
        is_new_trend = trend is None
        if trend is None:
            trend = Trend(kind=kind, key=key[:255], label=g["label"][:255], first_seen_at=now)
            session.add(trend)
        trend.label = g["label"][:255]
        trend.reel_count = len(cur)
        trend.creator_count = len(creators)
        trend.previous_reel_count = prev_count
        trend.growth = growth
        trend.median_views = float(median(views)) if views else None
        trend.median_ratio = med_ratio
        seg = Counter(r.segment for r in cur if r.segment).most_common(1)
        trend.segment = seg[0][0] if seg else None
        cat = Counter(r.category for r in cur if r.category).most_common(1)
        trend.category = cat[0][0] if cat else None
        trend.example_urls = [r.url for r in sorted(cur, key=lambda x: x.viral_score or 0, reverse=True)[:5]]
        trend.last_seen_at = now
        growing = (prev_count == 0) or (growth is not None and growth >= 0.5)
        performing = overall_ratio is None or med_ratio is None or med_ratio >= overall_ratio
        trend.is_emerging = bool(growing and performing and (is_new_trend or (now - trend.first_seen_at).days <= 14))
        trends.append(trend)
    session.flush()
    return trends


def repeated_patterns(session: Session, days: int = 7, n: int = 10) -> dict[str, list[tuple[str, int]]]:
    since = utcnow() - timedelta(days=days)
    reels = list(session.scalars(select(Reel).where(Reel.last_seen_at >= since)))
    return {
        "audio": tu.top_counts([r.audio_track for r in reels if r.audio_track and not r.is_original_audio], n),
        "hashtags": tu.top_counts([h for r in reels for h in (r.hashtags or []) if h not in GENERIC_TAGS], n),
        "hooks": tu.top_counts([r.hook_pattern for r in reels if r.hook_pattern], n),
        "formats": tu.top_counts([r.video_format for r in reels if r.video_format], n),
    }
