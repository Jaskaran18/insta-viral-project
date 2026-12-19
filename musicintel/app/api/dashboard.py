"""HTML dashboard pages."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import BASE_DIR, get_settings, load_json_config
from app.database.db import get_db
from app.models.entities import (ContentDraft, DiscoveryRun, EditedVideo, Job, MediaFile, PublishJob, Recommendation,
                                 Reel, Trend)

templates = Jinja2Templates(directory=str(BASE_DIR / "dashboard" / "templates"))


def _fmt(v, kind: str = "") -> str:
    from jinja2 import Undefined
    if v is None or isinstance(v, Undefined):
        return "n/a"
    if kind == "pct":
        return f"{v * 100:.1f}%"
    if isinstance(v, float):
        return f"{v:,.2f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


templates.env.filters["fmt"] = _fmt
router = APIRouter(include_in_schema=False)


def _ctx(request: Request, page: str, **kw):
    s = get_settings()
    return {"request": request, "page": page, "settings": s, **kw}


@router.get("/", response_class=HTMLResponse)
def overview(request: Request, db: Session = Depends(get_db)):
    counts = {
        "reels": db.scalar(select(func.count(Reel.id))),
        "promising": db.scalar(select(func.count(Reel.id)).where(Reel.is_promising)),
        "trends": db.scalar(select(func.count(Trend.id)).where(Trend.is_emerging)),
        "recommendations": db.scalar(select(func.count(Recommendation.id)).where(Recommendation.status == "new")),
        "downloads": db.scalar(select(func.count(MediaFile.id)).where(MediaFile.status == "completed")),
        "pending_approval": db.scalar(select(func.count(PublishJob.id)).where(PublishJob.status == "pending_approval")),
    }
    last_run = db.scalar(select(DiscoveryRun).order_by(DiscoveryRun.id.desc()).limit(1))
    jobs = list(db.scalars(select(Job).order_by(Job.id.desc()).limit(12)))
    return templates.TemplateResponse(request, "overview.html", _ctx(request, "overview", counts=counts, last_run=last_run, jobs=jobs))


@router.get("/discoveries", response_class=HTMLResponse)
def discoveries(request: Request, segment: str | None = None, promising: bool = False, db: Session = Depends(get_db)):
    from bots.trend_bot.discovery_agent import top_discoveries
    from bots.trend_bot.trends import repeated_patterns
    reels = top_discoveries(db, 50, promising_only=promising, segment=segment or None)
    trends = list(db.scalars(select(Trend).where(Trend.is_emerging).order_by(Trend.creator_count.desc()).limit(15)))
    return templates.TemplateResponse(request, "discoveries.html", _ctx(
        request, "discoveries", reels=reels, trends=trends, patterns=repeated_patterns(db),
        segments=load_json_config("segments")["segments"], segment=segment, promising=promising))


@router.get("/competitors", response_class=HTMLResponse)
def competitors(request: Request, db: Session = Depends(get_db)):
    from bots.research_bot.audience import audience_overview
    from bots.research_bot.competitors import comparison
    return templates.TemplateResponse(request, "competitors.html", _ctx(
        request, "competitors", rows=comparison(db), audience=audience_overview(db)))


@router.get("/recommendations", response_class=HTMLResponse)
def recommendations(request: Request, db: Session = Depends(get_db)):
    recs = list(db.scalars(select(Recommendation).where(Recommendation.status.in_(("new", "drafted")))
                           .order_by(Recommendation.opportunity_score.desc().nulls_last()).limit(60)))
    return templates.TemplateResponse(request, "recommendations.html", _ctx(request, "recommendations", recs=recs,
                                      segments=load_json_config("segments")["segments"]))


@router.get("/downloader", response_class=HTMLResponse)
def downloader(request: Request, db: Session = Depends(get_db)):
    files = list(db.scalars(select(MediaFile).order_by(MediaFile.id.desc()).limit(100)))
    return templates.TemplateResponse(request, "downloader.html", _ctx(request, "downloader", files=files))


@router.get("/studio", response_class=HTMLResponse)
def studio(request: Request, db: Session = Depends(get_db)):
    drafts = list(db.scalars(select(ContentDraft).order_by(ContentDraft.id.desc()).limit(30)))
    edits = list(db.scalars(select(EditedVideo).order_by(EditedVideo.id.desc()).limit(30)))
    pubs = list(db.scalars(select(PublishJob).order_by(PublishJob.id.desc()).limit(30)))
    sources = list(db.scalars(select(MediaFile).where(MediaFile.status == "completed").order_by(MediaFile.id.desc()).limit(30)))
    return templates.TemplateResponse(request, "studio.html", _ctx(request, "studio", drafts=drafts, edits=edits,
                                                                    pubs=pubs, sources=sources))


@router.get("/analytics", response_class=HTMLResponse)
def analytics(request: Request, db: Session = Depends(get_db)):
    from bots.analytics_bot.analytics import account_summary, compare_variants, competitor_benchmark
    from bots.profile_bot.monitor import high_performers
    return templates.TemplateResponse(request, "analytics.html", _ctx(
        request, "analytics", variants=compare_variants(db), account=account_summary(db),
        bench=competitor_benchmark(db), top=high_performers(db)))


@router.get("/reports/latest", response_class=HTMLResponse)
def latest_report(request: Request):
    from bots.trend_bot.report import latest_report as lr
    p = lr(get_settings().reports_dir)
    text = Path(p).read_text(encoding="utf-8") if p else "No report yet — run discovery first."
    return templates.TemplateResponse(request, "report.html", _ctx(request, "overview", text=text, path=str(p) if p else None))


@router.get("/autopilot", response_class=HTMLResponse)
def autopilot_page(request: Request, db: Session = Depends(get_db)):
    from bots.publishing_bot.autopilot import status
    edits = list(db.scalars(select(EditedVideo).where(EditedVideo.status == "completed").order_by(EditedVideo.id.desc()).limit(20)))
    return templates.TemplateResponse(request, "autopilot.html", _ctx(request, "autopilot", st=status(db), edits=edits))
