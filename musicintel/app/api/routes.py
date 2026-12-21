"""REST API (JSON). The dashboard uses these same functions."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import enqueue
from app.database.db import get_db
from app.models.entities import (ContentDraft, Creator, DiscoveryRun, EditedVideo, Job, MediaFile, PublishJob,
                                 Recommendation, Reel, Trend)
from app.models.schemas import (CompetitorPostsImport, DownloadRequest, EditRequest, GenerateContentRequest,
                                PublishCreateRequest, ReelOut)

router = APIRouter(prefix="/api")


def _row(obj: Any, fields: list[str]) -> dict[str, Any]:
    out = {}
    for f in fields:
        v = getattr(obj, f)
        out[f] = v.isoformat() if hasattr(v, "isoformat") else v
    return out


# -- system ------------------------------------------------------------------
@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    s = get_settings()
    return {"ok": True, "db": db.scalar(select(func.count(Reel.id))) is not None, "artist": s.artist_username,
            "page": s.page_username,
            "integrations": {"apify": s.apify_enabled, "instagram_graph": s.graph_enabled, "claude": s.claude_enabled},
            "manual_approval": s.require_manual_approval}


@router.get("/jobs")
def list_jobs(limit: int = 50, db: Session = Depends(get_db)) -> list[dict]:
    jobs = db.scalars(select(Job).order_by(Job.id.desc()).limit(limit))
    return [_row(j, ["id", "type", "status", "attempts", "last_error", "created_at", "finished_at", "result"]) for j in jobs]


class EnqueueBody(BaseModel):
    type: str
    payload: dict[str, Any] = {}


ALLOWED_JOBS = {"autopilot.tick", "autopilot.preflight", "autopilot.report", "discovery.run", "competitors.refresh", "profile.sync", "publish.due", "pipeline.after_discovery",
                "pipeline.queue_for_approval", "content.generate", "edit.render"}


@router.post("/jobs")
def enqueue_job(body: EnqueueBody, db: Session = Depends(get_db)) -> dict:
    if body.type not in ALLOWED_JOBS:
        raise HTTPException(400, f"unknown job type; allowed: {sorted(ALLOWED_JOBS)}")
    job = enqueue(db, body.type, body.payload, dedupe_key=f"api:{body.type}" if not body.payload else None)
    return {"job_id": job.id, "status": job.status}


# -- discovery ---------------------------------------------------------------
@router.get("/discoveries", response_model=list[ReelOut])
def discoveries(limit: int = Query(50, le=200), promising_only: bool = False, segment: str | None = None,
                db: Session = Depends(get_db)) -> list[Reel]:
    from bots.trend_bot.discovery_agent import top_discoveries
    return top_discoveries(db, limit, promising_only=promising_only, segment=segment)


@router.get("/discoveries/promising")
def promising(limit: int = 50, db: Session = Depends(get_db)) -> list[dict]:
    from bots.trend_bot.discovery_agent import reel_output, top_discoveries
    return [reel_output(r) for r in top_discoveries(db, limit, promising_only=True)]


class ImportItems(BaseModel):
    items: list[dict[str, Any]] = []
    urls: list[str] = []
    category: str | None = None
    segment: str | None = None


@router.post("/discoveries/import")
def import_discoveries(body: ImportItems, db: Session = Depends(get_db)) -> dict:
    """URL collection / manual import. URLs are stored as research metadata only."""
    from bots.trend_bot.discovery_agent import import_items
    items = list(body.items) + [{"url": u} for u in body.urls if u.strip()]
    run = import_items(db, items, category=body.category, segment=body.segment)
    return {"run_id": run.id, "new": run.new_reels, "duplicates": run.duplicates}


@router.get("/discovery/runs")
def runs(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(DiscoveryRun).order_by(DiscoveryRun.id.desc()).limit(30))
    return [_row(r, ["id", "status", "source", "started_at", "finished_at", "items_received", "new_reels", "duplicates",
                     "promising", "report_path", "error"]) for r in rows]


@router.get("/discovery/cost-estimate")
def cost_estimate() -> dict:
    from app.services.apify_client import estimate_trend_finder_cost
    from bots.trend_bot.discovery_agent import target_batches
    s = get_settings()
    per = [estimate_trend_finder_cost(len(b), reels_per_tag=s.apify_max_reels_per_tag, top_reels=s.apify_top_reels,
                                      lookup_followers=s.apify_lookup_followers) for b in target_batches()]
    return {"batches": per, "per_day_usd": round(sum(p["total_estimate_usd"] for p in per), 3),
            "note": "Estimate from the Actor's published pay-per-event prices; actual Apify billing is authoritative."}


@router.get("/trends")
def trends(emerging_only: bool = False, db: Session = Depends(get_db)) -> list[dict]:
    q = select(Trend).order_by(Trend.is_emerging.desc(), Trend.creator_count.desc()).limit(100)
    if emerging_only:
        q = q.where(Trend.is_emerging)
    return [_row(t, ["id", "kind", "key", "label", "segment", "category", "reel_count", "creator_count", "median_views",
                     "median_ratio", "growth", "is_emerging", "example_urls"]) for t in db.scalars(q)]


@router.get("/trends/patterns")
def patterns(days: int = 7, db: Session = Depends(get_db)) -> dict:
    from bots.trend_bot.trends import repeated_patterns
    return repeated_patterns(db, days)


# -- competitors & audience ---------------------------------------------------
@router.get("/competitors")
def competitors(db: Session = Depends(get_db)) -> list[dict]:
    from bots.research_bot.competitors import comparison
    return comparison(db)


class CompetitorBody(BaseModel):
    username: str
    notes: str | None = None


@router.post("/competitors")
def add_competitor(body: CompetitorBody, db: Session = Depends(get_db)) -> dict:
    from bots.research_bot.competitors import add_competitor as add
    c = add(db, body.username, body.notes)
    return {"username": c.username, "is_permanent": c.is_permanent}


@router.delete("/competitors/{username}")
def delete_competitor(username: str, db: Session = Depends(get_db)) -> dict:
    from bots.research_bot.competitors import ProtectedProfileError, remove_competitor
    try:
        remove_competitor(db, username)
    except ProtectedProfileError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"removed": username}


@router.post("/competitors/import")
def import_competitor(body: CompetitorPostsImport, db: Session = Depends(get_db)) -> dict:
    from bots.research_bot.competitors import import_competitor_data
    return import_competitor_data(db, body.username, body.profile, body.posts, source="manual")


@router.get("/audience")
def audience(db: Session = Depends(get_db)) -> dict:
    from bots.research_bot.audience import audience_overview
    return audience_overview(db)


@router.get("/recommendations")
def recommendations(status: str = "new", db: Session = Depends(get_db)) -> list[dict]:
    q = select(Recommendation).where(Recommendation.status == status).order_by(
        Recommendation.opportunity_score.desc().nulls_last()).limit(100)
    return [_row(r, ["id", "title", "segment", "reel_format", "hook", "caption", "hashtags", "music_category",
                     "artist_connection", "editing_variant", "opportunity_score", "trend_id", "reel_id"]) for r in db.scalars(q)]


@router.get("/research/experimental/bot-signals")
def bot_signals(db: Session = Depends(get_db)) -> dict:
    from bots.research_bot.experimental.bot_traffic import analyse
    return analyse(db)


# -- downloads ---------------------------------------------------------------
@router.post("/downloads")
def downloads_create(body: DownloadRequest, db: Session = Depends(get_db)) -> list[dict]:
    from bots.download_bot.downloader import batch_import
    files = batch_import(db, body.urls, category=body.category, media_url=body.media_url,
                         authorization_note=body.authorization_note)
    return [_row(f, ["id", "source_url", "source_type", "status", "error"]) for f in files]


@router.get("/downloads")
def downloads_list(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(MediaFile).order_by(MediaFile.id.desc()).limit(200))
    return [_row(f, ["id", "source_url", "source_type", "category", "status", "progress", "bytes_done", "bytes_total",
                     "sha256", "path", "error", "duplicate_of_id", "created_at", "completed_at"]) for f in rows]


@router.post("/downloads/retry")
def downloads_retry(db: Session = Depends(get_db)) -> dict:
    from bots.download_bot.downloader import retry_failed
    return {"requeued": retry_failed(db)}


# -- content / editing / publishing ------------------------------------------
@router.post("/content/generate")
def content_generate(body: GenerateContentRequest, db: Session = Depends(get_db)) -> dict:
    from bots.content_bot.generator import generate
    d = generate(db, body)
    return _row(d, ["id", "language", "segment", "hooks", "caption", "hashtags", "description", "cta",
                    "editing_instructions", "source"])


@router.get("/content/drafts")
def drafts(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(ContentDraft).order_by(ContentDraft.id.desc()).limit(100))
    return [_row(d, ["id", "language", "segment", "song_title", "hooks", "caption", "hashtags", "source", "created_at"]) for d in rows]


@router.post("/edits")
def edits_create(body: EditRequest, db: Session = Depends(get_db)) -> dict:
    job = enqueue(db, "edit.render", body.model_dump(), dedupe_key=f"render:{body.input_path}:{body.draft_id}:{''.join(body.variants)}")
    return {"job_id": job.id}


@router.get("/edits")
def edits_list(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(EditedVideo).order_by(EditedVideo.id.desc()).limit(100))
    return [_row(e, ["id", "variant", "status", "input_path", "output_path", "duration_sec", "draft_id", "error"]) for e in rows]


@router.post("/publish")
def publish_create(body: PublishCreateRequest, db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot.publisher import PublishError, create_job
    try:
        job = create_job(db, body.edited_video_id, video_public_url=body.video_public_url, caption=body.caption,
                         draft_id=body.draft_id, scheduled_at=body.scheduled_at)
    except PublishError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": job.id, "status": job.status}


@router.get("/publish")
def publish_list(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(PublishJob).order_by(PublishJob.id.desc()).limit(100))
    return [_row(p, ["id", "edited_video_id", "variant", "status", "caption", "scheduled_at", "approved_at",
                     "ig_media_id", "attempts", "last_error", "published_at", "video_public_url"]) for p in rows]


def _publish_job(db: Session, job_id: int) -> PublishJob:
    job = db.get(PublishJob, job_id)
    if job is None:
        raise HTTPException(404, "publish job not found")
    return job


@router.post("/publish/{job_id}/approve")
def publish_approve(job_id: int, db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot.publisher import PublishError, approve
    try:
        job = approve(db, _publish_job(db, job_id))
    except PublishError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": job.id, "status": job.status, "video_public_url": job.video_public_url}


@router.post("/publish/{job_id}/reject")
def publish_reject(job_id: int, db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot.publisher import PublishError, reject
    try:
        job = reject(db, _publish_job(db, job_id))
    except PublishError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": job.id, "status": job.status}


# -- analytics -----------------------------------------------------------------
@router.get("/analytics/variants")
def analytics_variants(db: Session = Depends(get_db)) -> dict:
    from bots.analytics_bot.analytics import compare_variants
    return compare_variants(db)


@router.get("/analytics/account")
def analytics_account(db: Session = Depends(get_db)) -> dict:
    from bots.analytics_bot.analytics import account_summary
    return account_summary(db)


@router.get("/analytics/benchmark")
def analytics_benchmark(db: Session = Depends(get_db)) -> dict:
    from bots.analytics_bot.analytics import competitor_benchmark
    return competitor_benchmark(db)


@router.get("/creators/{username}")
def creator(username: str, db: Session = Depends(get_db)) -> dict:
    c = db.scalar(select(Creator).where(Creator.username == username.lower()))
    if c is None:
        raise HTTPException(404, "unknown creator")
    return _row(c, ["username", "full_name", "followers", "posts_count", "is_competitor", "is_reference", "is_permanent"])


# -- autonomous publishing ------------------------------------------------------
@router.get("/autopilot")
def autopilot_status(db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot.autopilot import status
    return status(db)


class StopBody(BaseModel):
    reason: str = "manual emergency stop"


@router.post("/autopilot/emergency-stop")
def autopilot_stop(body: StopBody, db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot import safety
    safety.trip(db, body.reason)
    return safety.emergency_status(db)


@router.post("/autopilot/resume")
def autopilot_resume(db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot import safety
    return safety.resume(db)


@router.post("/autopilot/preflight")
def autopilot_preflight(db: Session = Depends(get_db)) -> dict:
    from bots.publishing_bot import preflight
    run = preflight.run_preflight(db)
    return {"passed": run.passed, "checks": run.checks}


class TestPublishBody(BaseModel):
    edited_video_id: int
    video_public_url: str | None = None
    caption: str | None = None
    confirm: bool = False


@router.post("/autopilot/test-publish")
def autopilot_test_publish(body: TestPublishBody, db: Session = Depends(get_db)) -> dict:
    """REAL post to Instagram. Requires confirm=true."""
    from bots.publishing_bot import preflight
    from bots.publishing_bot.publisher import PublishError
    if not body.confirm:
        raise HTTPException(400, "This publishes a real Reel. Resend with confirm=true.")
    if not get_settings().graph_enabled:
        raise HTTPException(400, "Meta credentials are not configured")
    try:
        job = preflight.test_publish(db, body.edited_video_id, video_public_url=body.video_public_url, caption=body.caption)
    except PublishError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"publish_job_id": job.id, "status": job.status, "ig_media_id": job.ig_media_id, "error": job.last_error}
