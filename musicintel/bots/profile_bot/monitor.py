"""Profile Monitoring Bot (Module C) — our own account via the Graph API."""
from __future__ import annotations

from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.jobs import register
from app.core.logging import get_logger
from app.models.entities import AccountSnapshot, OwnMedia, OwnMediaSnapshot, PublishJob, utcnow
from app.services.apify_client import _to_dt
from app.services.instagram_graph import InstagramGraphClient

log = get_logger("profile")


def sync_profile(session: Session, client: InstagramGraphClient, *, insights_for_last: int = 25,
                 download_new: bool = False) -> dict[str, Any]:
    profile = client.get_profile()
    account_insights = client.get_account_insights()
    session.add(AccountSnapshot(username=profile.get("username"), followers_count=profile.get("followers_count"),
                                follows_count=profile.get("follows_count"), media_count=profile.get("media_count"),
                                insights=account_insights))
    new_reels: list[str] = []
    media = client.list_media()
    published_variants = {p.ig_media_id: p.variant for p in session.scalars(select(PublishJob).where(PublishJob.ig_media_id.is_not(None)))}
    for i, m in enumerate(media):
        rec = session.scalar(select(OwnMedia).where(OwnMedia.ig_media_id == m["id"]))
        if rec is None:
            rec = OwnMedia(ig_media_id=m["id"], is_new=True)
            session.add(rec)
            if m.get("media_product_type") == "REELS":
                new_reels.append(m["id"])
        else:
            rec.is_new = False
        rec.media_type = m.get("media_type")
        rec.media_product_type = m.get("media_product_type")
        rec.caption = m.get("caption")
        rec.permalink = m.get("permalink")
        rec.media_url = m.get("media_url") or rec.media_url
        rec.thumbnail_url = m.get("thumbnail_url")
        rec.posted_at = _to_dt(m.get("timestamp"))
        rec.like_count = m.get("like_count")
        rec.comments_count = m.get("comments_count")
        rec.variant = rec.variant or published_variants.get(m["id"])
        rec.last_synced_at = utcnow()
        session.flush()
        if i < insights_for_last:
            metrics = client.get_media_insights(m["id"])
            metrics.setdefault("likes", m.get("like_count"))
            metrics.setdefault("comments", m.get("comments_count"))
            session.add(OwnMediaSnapshot(own_media_id=rec.id, metrics=metrics))
    session.flush()
    if download_new and new_reels:
        from bots.download_bot.downloader import batch_import
        urls = [r.permalink for r in session.scalars(select(OwnMedia).where(OwnMedia.ig_media_id.in_(new_reels))) if r.permalink]
        batch_import(session, urls, category="own_profile")
    log.info("profile synced", extra={"media": len(media), "new_reels": len(new_reels)})
    return {"followers": profile.get("followers_count"), "media_synced": len(media), "new_reels": new_reels}


def latest_metrics(session: Session, media: OwnMedia) -> dict[str, Any]:
    snap = session.scalar(select(OwnMediaSnapshot).where(OwnMediaSnapshot.own_media_id == media.id)
                          .order_by(OwnMediaSnapshot.captured_at.desc()).limit(1))
    return dict(snap.metrics) if snap else {}


def follower_growth(session: Session) -> list[dict[str, Any]]:
    snaps = session.scalars(select(AccountSnapshot).order_by(AccountSnapshot.captured_at))
    return [{"at": s.captured_at.isoformat(), "followers": s.followers_count} for s in snaps]


def high_performers(session: Session, metric: str = "views", factor: float = 1.5) -> list[dict[str, Any]]:
    rows = []
    for m in session.scalars(select(OwnMedia)):
        val = latest_metrics(session, m).get(metric)
        if isinstance(val, (int, float)):
            rows.append((m, val))
    if len(rows) < 3:
        return [{"permalink": m.permalink, metric: v} for m, v in sorted(rows, key=lambda x: -x[1])]
    med = median(v for _, v in rows)
    return [{"permalink": m.permalink, "caption": (m.caption or "")[:80], metric: v, "x_median": round(v / med, 2) if med else None}
            for m, v in sorted(rows, key=lambda x: -x[1]) if med and v >= factor * med]


@register("profile.sync")
def _job_sync(session: Session, payload: dict) -> dict:
    client = InstagramGraphClient()
    try:
        return sync_profile(session, client, download_new=payload.get("download_new", True))
    finally:
        client.close()
