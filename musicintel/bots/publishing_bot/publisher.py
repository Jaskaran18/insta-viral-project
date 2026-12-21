"""Instagram Publishing Bot (Module F) — official Content Publishing API.

Lifecycle: pending_approval -> approved (manual) -> publishing -> published
           (or rejected / failed). Nothing is published without approval
           while REQUIRE_MANUAL_APPROVAL=true (default).

Safety: one publish job per edited video, and a video whose content hash
was already published is refused (no duplicate uploads). Restart-safe: a
job interrupted after container creation reuses its container.

The Graph API fetches the video from a PUBLIC HTTPS URL. Set
PUBLIC_MEDIA_BASE_URL to a host that serves ``downloads/approved/`` (CDN,
object storage, or a tunnel to this app's /media route), or pass
``video_public_url`` explicitly.
"""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import register
from app.core.logging import get_logger
from app.models.entities import ContentDraft, EditedVideo, PublishJob, utcnow
from app.services.instagram_graph import GraphError, InstagramGraphClient
from bots.content_bot.generator import full_caption

log = get_logger("publishing")
MAX_ATTEMPTS = 5


class PublishError(Exception):
    pass


def create_job(session: Session, edited_video_id: int, *, video_public_url: str | None = None, caption: str | None = None,
               draft_id: int | None = None, scheduled_at: datetime | None = None) -> PublishJob:
    ev = session.get(EditedVideo, edited_video_id)
    if ev is None or ev.status != "completed":
        raise PublishError("edited video not found or not rendered")
    existing = session.scalar(select(PublishJob).where(PublishJob.edited_video_id == edited_video_id))
    if existing:
        return existing
    if ev.output_sha256 and session.scalar(select(PublishJob).where(
            PublishJob.video_sha256 == ev.output_sha256, PublishJob.status.in_(("published", "publishing", "approved")))):
        raise PublishError("this exact video is already approved/published (duplicate upload prevented)")
    draft = session.get(ContentDraft, draft_id or ev.draft_id) if (draft_id or ev.draft_id) else None
    if caption is None:
        caption = full_caption(draft) if draft else ""
    if len(caption) > 2200:
        raise PublishError("caption exceeds Instagram's 2200 character limit")
    if caption.count("#") > 30:
        raise PublishError("caption has more than 30 hashtags")
    job = PublishJob(edited_video_id=ev.id, draft_id=draft.id if draft else None, video_sha256=ev.output_sha256,
                     video_public_url=video_public_url, caption=caption, variant=ev.variant, scheduled_at=scheduled_at,
                     status="pending_approval" if get_settings().require_manual_approval else "approved")
    session.add(job)
    session.flush()
    return job


def approve(session: Session, job: PublishJob, approved_by: str = "dashboard") -> PublishJob:
    if job.status not in {"pending_approval", "rejected"}:
        raise PublishError(f"cannot approve a job in status {job.status}")
    ev = session.get(EditedVideo, job.edited_video_id) if job.edited_video_id else None
    settings = get_settings()
    if ev and ev.output_path and Path(ev.output_path).exists():
        approved_dir = settings.downloads_dir / "approved"
        approved_dir.mkdir(parents=True, exist_ok=True)
        dest = approved_dir / Path(ev.output_path).name
        if not dest.exists():
            shutil.copy2(ev.output_path, dest)
        if not job.video_public_url and settings.public_media_base_url:
            job.video_public_url = f"{settings.public_media_base_url}/{dest.name}"
    job.status, job.approved_at, job.approved_by = "approved", utcnow(), approved_by
    session.flush()
    return job


def reject(session: Session, job: PublishJob) -> PublishJob:
    if job.status in {"published", "publishing"}:
        raise PublishError("already publishing/published")
    job.status = "rejected"
    return job


def publish_job(session: Session, job: PublishJob, client: InstagramGraphClient) -> PublishJob:
    if job.status == "published":
        return job
    if job.status != "approved":
        raise PublishError("job must be approved before publishing")
    if not job.video_public_url:
        job.last_error = "video_public_url missing (set PUBLIC_MEDIA_BASE_URL or provide a URL)"
        return job
    job.attempts += 1
    job.status = "publishing"
    session.flush()
    try:
        limit = client.publishing_limit()
        usage = (limit.get("data") or [{}])[0].get("quota_usage")
        quota = ((limit.get("data") or [{}])[0].get("config") or {}).get("quota_total")
        if usage is not None and quota is not None and usage >= quota:
            raise GraphError("publishing quota reached for the last 24h", transient=True)
        if not job.container_id:
            job.container_id = client.create_reel_container(job.video_public_url, job.caption)
            session.flush()
        status = client.wait_for_container(job.container_id)
        if status in {"ERROR", "EXPIRED"}:
            job.container_id = None
            raise GraphError(f"container {status}", transient=status == "EXPIRED")
        if status == "TIMEOUT":
            raise GraphError("container still processing", transient=True)
        job.ig_media_id = client.publish_container(job.container_id)
        job.status, job.published_at, job.last_error = "published", utcnow(), None
        log.info("published", extra={"publish_job_id": job.id, "ig_media_id": job.ig_media_id})
    except GraphError as exc:
        job.last_error = str(exc)
        job.status = "approved" if (exc.transient and job.attempts < MAX_ATTEMPTS) else "failed"
        log.warning("publish failed", extra={"publish_job_id": job.id, "error": str(exc), "status": job.status})
    session.flush()
    return job


def due_jobs(session: Session) -> list[PublishJob]:
    now = utcnow()
    return [j for j in session.scalars(select(PublishJob).where(PublishJob.status == "approved"))
            if j.scheduled_at is None or j.scheduled_at <= now]


@register("publish.due")
def _job_publish_due(session: Session, payload: dict[str, Any]) -> dict:
    from bots.publishing_bot import safety
    if safety.is_stopped(session):  # emergency stop halts all publishing
        return {"published": 0, "stopped": safety.emergency_status(session)["reasons"]}
    jobs = due_jobs(session)
    if any(j.approved_by == "autopilot" for j in jobs) and not safety.autopilot_gate(session)["ready"]:
        jobs = [j for j in jobs if j.approved_by != "autopilot"]  # autopilot jobs wait until the gate reopens
    if not jobs:
        return {"published": 0}
    client = InstagramGraphClient()
    try:
        done = [publish_job(session, j, client) for j in jobs]
    finally:
        client.close()
    return {"published": sum(j.status == "published" for j in done), "attempted": len(done)}
