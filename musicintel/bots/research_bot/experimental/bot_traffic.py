"""EXPERIMENTAL — artificial-engagement research (read-only).

Kept separate from the production pipeline: nothing in discovery, scoring,
publishing or analytics imports this module. It never creates, buys or
simulates engagement. It only analyses already-collected PUBLIC data and
reports *signals* with the evidence behind them. A signal is not proof:
viral spikes, giveaways, collabs and shout-outs produce the same patterns.
Results must not be used to label an account as using bots.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Creator, CreatorSnapshot, Reel
from app.services import text_utils as tu

DISCLAIMER = ("Experimental research signals from observable public data only. Signals have innocent "
              "explanations (viral spikes, collabs, giveaways) and are not evidence of wrongdoing.")


def _mad_outliers(values: dict[str, float], k: float = 3.5) -> dict[str, float]:
    """Robust z-scores (median absolute deviation) above k."""
    if len(values) < 5:
        return {}
    med = median(values.values())
    mad = median(abs(v - med) for v in values.values()) or 1e-9
    return {key: round(0.6745 * (v - med) / mad, 2) for key, v in values.items() if 0.6745 * (v - med) / mad > k}


def engagement_outliers(session: Session) -> list[dict[str, Any]]:
    reels = [r for r in session.scalars(select(Reel)) if r.engagement_rate is not None]
    rates = {r.url: r.engagement_rate for r in reels}
    likes_per_comment = {r.url: r.likes / r.comments for r in reels if r.likes and r.comments}
    out = []
    for url, z in _mad_outliers(rates).items():
        out.append({"url": url, "signal": "engagement_rate_outlier", "robust_z": z, "value": rates[url]})
    for url, z in _mad_outliers(likes_per_comment).items():
        out.append({"url": url, "signal": "likes_to_comments_outlier", "robust_z": z, "value": round(likes_per_comment[url], 1)})
    return out


def follower_jumps(session: Session, threshold: float = 0.25, max_days: float = 2.0) -> list[dict[str, Any]]:
    out = []
    for c in session.scalars(select(Creator)):
        snaps = [s for s in session.scalars(select(CreatorSnapshot).where(CreatorSnapshot.creator_id == c.id)
                                            .order_by(CreatorSnapshot.captured_at)) if s.followers]
        for a, b in zip(snaps, snaps[1:]):
            days = (b.captured_at - a.captured_at).total_seconds() / 86400
            change = (b.followers - a.followers) / a.followers
            if days <= max_days and abs(change) >= threshold:
                out.append({"username": c.username, "signal": "follower_jump", "change": round(change, 3),
                            "from": a.followers, "to": b.followers, "days": round(days, 2)})
    return out


def coordinated_captions(session: Session, window_hours: int = 6, min_accounts: int = 3) -> list[dict[str, Any]]:
    """Near-identical captions posted by >= N distinct accounts within a short window."""
    groups: dict[str, list[Reel]] = defaultdict(list)
    for r in session.scalars(select(Reel).where(Reel.caption.is_not(None), Reel.posted_at.is_not(None))):
        key = " ".join(tu.tokenize(tu.HASHTAG_RE.sub("", r.caption or "")))[:120]
        if len(key) >= 20:
            groups[key].append(r)
    out = []
    for key, reels in groups.items():
        reels.sort(key=lambda r: r.posted_at)
        for i, first in enumerate(reels):
            window = [r for r in reels[i:] if r.posted_at - first.posted_at <= timedelta(hours=window_hours)]
            accounts = {r.creator_username for r in window}
            if len(accounts) >= min_accounts:
                out.append({"signal": "coordinated_caption", "caption_key": key[:80], "accounts": sorted(accounts),
                            "urls": [r.url for r in window]})
                break
    return out


def analyse(session: Session) -> dict[str, Any]:
    return {"disclaimer": DISCLAIMER, "engagement_outliers": engagement_outliers(session),
            "follower_jumps": follower_jumps(session), "coordinated_captions": coordinated_captions(session)}
