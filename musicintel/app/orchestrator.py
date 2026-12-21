"""Central orchestrator.

Registers every bot's job handlers, wires the end-to-end pipeline and owns
the schedule. Pipeline (each step is its own restartable job):

  discovery.run ─► trends + recommendations ─► content.generate (drafts)
      │                                             │
      └─► competitors.refresh                       ▼
                                   edit.render (A/B/C from own media)
                                                    │
                                                    ▼
                         publish jobs (pending_approval) ─► publish.due
                                                    │
  profile.sync ─► analytics (variant comparison) ◄──┘
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import Worker, enqueue, register
from app.core.logging import get_logger
from app.models.entities import EditedVideo, MediaFile, PublishJob, Recommendation

# importing bot modules registers their job handlers
from bots.content_bot import generator as content_gen  # noqa: F401
from bots.download_bot import downloader  # noqa: F401
from bots.editing_bot import engine as editing  # noqa: F401
from bots.profile_bot import monitor  # noqa: F401
from bots.publishing_bot import autopilot  # noqa: F401
from bots.publishing_bot import publisher

log = get_logger("orchestrator")


@register("discovery.run")
def _job_discovery(session: Session, payload: dict[str, Any]) -> dict:
    from bots.trend_bot.discovery_agent import run_discovery
    run = run_discovery(session)
    if payload.get("continue_pipeline", True):
        enqueue(session, "pipeline.after_discovery", {"run_id": run.id}, dedupe_key=f"after_discovery:{run.id}")
    return {"run_id": run.id, "status": run.status, "new": run.new_reels, "promising": run.promising,
            "report": run.report_path}


@register("competitors.refresh")
def _job_competitors(session: Session, payload: dict[str, Any]) -> dict:
    from app.services.apify_client import ApifyClient
    from bots.research_bot.competitors import collect_competitors
    client = ApifyClient()
    try:
        return collect_competitors(session, client, payload.get("usernames"))
    finally:
        client.close()


def latest_own_video(session: Session) -> MediaFile | None:
    return session.scalar(select(MediaFile).where(MediaFile.status == "completed",
                                                  MediaFile.category.in_(("own_profile", "approved")))
                          .order_by(MediaFile.completed_at.desc()).limit(1))


@register("pipeline.after_discovery")
def _job_after_discovery(session: Session, payload: dict[str, Any]) -> dict:
    """Turn the best new recommendations into drafts and (if we have our own
    source footage) render edits. Publishing still waits for approval."""
    top_n = int(payload.get("top_n", 3))
    recs = list(session.scalars(select(Recommendation).where(Recommendation.status == "new")
                                .order_by(Recommendation.opportunity_score.desc().nulls_last()).limit(top_n)))
    source = latest_own_video(session)
    drafted = []
    for rec in recs:
        draft = content_gen.generate(session, content_gen.GenerateContentRequest(recommendation_id=rec.id))
        drafted.append(draft.id)
        if source and source.path and Path(source.path).exists():
            enqueue(session, "edit.render", {"input_path": source.path, "draft_id": draft.id,
                                             "variants": [rec.editing_variant or "C"]},
                    dedupe_key=f"render:{source.id}:{draft.id}")
    enqueue(session, "pipeline.queue_for_approval", {}, dedupe_key="queue_for_approval", delay_seconds=5)
    return {"drafts": drafted, "source_video": source.path if source else None}


@register("pipeline.queue_for_approval")
def _job_queue_for_approval(session: Session, payload: dict[str, Any]) -> dict:
    """Create pending-approval publish jobs for finished renders that have none."""
    created = 0
    for ev in session.scalars(select(EditedVideo).where(EditedVideo.status == "completed")):
        if session.scalar(select(PublishJob).where(PublishJob.edited_video_id == ev.id)):
            continue
        try:
            publisher.create_job(session, ev.id, draft_id=ev.draft_id)
            created += 1
        except publisher.PublishError as exc:
            log.info("skip publish job", extra={"edited_video_id": ev.id, "reason": str(exc)})
    return {"created": created}


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------
class Orchestrator:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.worker = Worker(self.settings.worker_poll_seconds)
        self.scheduler = None

    def _enqueue(self, job_type: str, payload: dict | None = None) -> None:
        from app.database.db import session_scope
        with session_scope() as s:
            enqueue(s, job_type, payload or {}, dedupe_key=f"sched:{job_type}")

    def start(self) -> None:
        self.worker.start()
        if not (self.settings.scheduler_enabled or self.settings.autonomous_mode):
            log.info("scheduler disabled (SCHEDULER_ENABLED=false); worker running for manual jobs")
            return
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.interval import IntervalTrigger
        sched = BackgroundScheduler()
        s = self.settings
        if s.apify_enabled:
            sched.add_job(self._enqueue, CronTrigger.from_crontab(s.discovery_cron), args=["discovery.run"], id="discovery")
            sched.add_job(self._enqueue, CronTrigger.from_crontab(s.competitor_refresh_cron), args=["competitors.refresh"], id="competitors")
        if s.graph_enabled:
            sched.add_job(self._enqueue, CronTrigger.from_crontab(s.profile_sync_cron), args=["profile.sync"], id="profile")
            sched.add_job(self._enqueue, IntervalTrigger(seconds=s.publishing_poll_seconds), args=["publish.due"], id="publish")
        if s.autonomous_mode:
            h, m = (int(x) for x in s.autonomous_report_time.split(":"))
            sched.add_job(self._enqueue, IntervalTrigger(seconds=s.autonomous_tick_seconds), args=["autopilot.tick"], id="autopilot")
            sched.add_job(self._enqueue, CronTrigger(hour=h, minute=m, timezone=s.autonomous_timezone),
                          args=["autopilot.report"], id="autopilot_report")
        sched.start()
        self.scheduler = sched
        log.info("scheduler started", extra={"jobs": [j.id for j in sched.get_jobs()]})

    def stop(self) -> None:
        if self.scheduler:
            self.scheduler.shutdown(wait=False)
        self.worker.stop()

    def status(self) -> dict[str, Any]:
        return {"scheduler_enabled": self.settings.scheduler_enabled,
                "scheduled": [{"id": j.id, "next_run": str(j.next_run_time)} for j in (self.scheduler.get_jobs() if self.scheduler else [])],
                "autonomous_mode": self.settings.autonomous_mode,
                "integrations": {"apify": self.settings.apify_enabled, "instagram_graph": self.settings.graph_enabled,
                                 "claude": self.settings.claude_enabled}}

