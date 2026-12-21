"""AUTONOMOUS_MODE — scheduled publishing without per-Reel approval.

Every tick (default 5 min):
  1. auth monitoring (hourly) and preflight refresh (daily)
  2. plan today's slots (AUTONOMOUS_DAILY_REELS, default 6) in AUTONOMOUS_TIMEZONE
  3. sync slot status from publish jobs; trip the emergency stop after N
     consecutive failures
  4. if the gate is open, prepare slots whose time is within the lead window:
     select content -> caption + hashtags -> render -> publish job
     (auto-approved by "autopilot", scheduled at the slot time)
  5. publish autopilot jobs that are due (quota checked per publish)
  6. write the daily publishing + analytics report

Duplicate prevention: one publish job per rendered video (existing), no
re-publish of an identical file (existing hash check), the same source
footage + variant is not reused within AUTONOMOUS_SOURCE_REUSE_DAYS, an
identical caption is not reused within AUTONOMOUS_CAPTION_REUSE_DAYS, and a
recommendation is used for at most one slot.

Source footage comes only from our own / authorised media (downloads in
own_profile, punjabi, hindi, romantic, viral that came from the Graph API,
local upload or an authorised source). Renders are never used as sources.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import register
from app.core.logging import get_logger
from app.models.entities import (AutopilotSlot, ContentDraft, EditedVideo, MediaFile, PublishJob, Recommendation,
                                 utcnow)
from app.models.schemas import EditRequest, GenerateContentRequest
from app.services.instagram_graph import InstagramGraphClient
from bots.content_bot import strategies as st
from bots.publishing_bot import preflight, publisher, safety

log = get_logger("publishing.autopilot")
SOURCE_CATEGORIES = ("own_profile", "punjabi", "hindi", "romantic", "viral")
SOURCE_TYPES = ("own_graph", "upload", "authorized_direct")
SEGMENT_ROTATION = ["A", "B", "D", "C"]
MOOD_ROTATION = ["romantic", "heartbreak", "nostalgic", "attitude", "romantic", "devotional"]
AUTOPILOT = "autopilot"


# ---------------------------------------------------------------- time helpers
def tz() -> ZoneInfo:
    return ZoneInfo(get_settings().autonomous_timezone)


def local_today(now: datetime | None = None) -> date:
    now = now or utcnow()
    return now.replace(tzinfo=timezone.utc).astimezone(tz()).date()


def to_utc_naive(d: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=tz()).astimezone(timezone.utc).replace(tzinfo=None)


def slot_times() -> list[str]:
    s = get_settings()
    n = max(0, s.autonomous_daily_reels)
    slots = sorted(s.autonomous_slots)[:n]
    if len(slots) < n:  # spread the rest evenly between 09:00 and 22:30
        step = (22.5 - 9) / max(1, n - 1)
        slots = [f"{int(9 + i * step):02d}:{int(((9 + i * step) % 1) * 60):02d}" for i in range(n)]
    return slots


# ---------------------------------------------------------------- planning
def plan_day(session: Session, now: datetime | None = None) -> list[AutopilotSlot]:
    now = now or utcnow()
    d = local_today(now)
    out = []
    for i, hhmm in enumerate(slot_times()):
        slot = session.scalar(select(AutopilotSlot).where(AutopilotSlot.local_date == d.isoformat(),
                                                          AutopilotSlot.slot_index == i))
        if slot is None:
            at = to_utc_naive(d, hhmm)
            slot = AutopilotSlot(local_date=d.isoformat(), slot_index=i, scheduled_at=at)
            if at < now - timedelta(minutes=5):
                slot.status, slot.error = "skipped", "slot time had passed when the day was planned"
            session.add(slot)
        out.append(slot)
    session.flush()
    return out


# ---------------------------------------------------------------- selection
def _used_recommendations(session: Session) -> set[int]:
    return {r for r in session.scalars(select(AutopilotSlot.recommendation_id).where(
        AutopilotSlot.recommendation_id.is_not(None)))}


def select_content(session: Session, slot: AutopilotSlot) -> tuple[Recommendation | None, GenerateContentRequest]:
    used = _used_recommendations(session)
    prev = session.scalar(select(AutopilotSlot).where(AutopilotSlot.local_date == slot.local_date,
                                                      AutopilotSlot.slot_index == slot.slot_index - 1))
    candidates = [r for r in session.scalars(
        select(Recommendation).where(Recommendation.status == "new",
                                     Recommendation.created_at >= utcnow() - timedelta(days=7))
        .order_by(Recommendation.opportunity_score.desc().nulls_last()).limit(50)) if r.id not in used]
    if candidates:
        diverse = [r for r in candidates if not prev or r.segment != prev.segment]
        rec = (diverse or candidates)[0]
        return rec, GenerateContentRequest(recommendation_id=rec.id, segment=rec.segment,
                                           language=st.SEGMENT_LANGUAGE.get(rec.segment, "punjabi"))
    seg = SEGMENT_ROTATION[slot.slot_index % len(SEGMENT_ROTATION)]
    return None, GenerateContentRequest(segment=seg, language=st.SEGMENT_LANGUAGE[seg],
                                        mood=MOOD_ROTATION[slot.slot_index % len(MOOD_ROTATION)])


def preferred_variants(session: Session, slot_index: int, rec: Recommendation | None) -> list[str]:
    from bots.analytics_bot.analytics import compare_variants
    order: list[str] = []
    best = compare_variants(session)["recommendation"]
    if best.get("decision") == "produce_more":
        if slot_index % 5 == 4:  # ~20% exploration of the other variants
            order += [v for v in "ABC" if v != best["variant"]]
        order.append(best["variant"])
    if rec and rec.editing_variant:
        order.append(rec.editing_variant)
    order += ["ABC"[(slot_index + i) % 3] for i in range(3)]
    return list(dict.fromkeys(order))


def _source_used(session: Session, source: MediaFile, variant: str) -> datetime | None:
    since = utcnow() - timedelta(days=get_settings().autonomous_source_reuse_days)
    return session.scalar(
        select(func.max(PublishJob.created_at)).join(EditedVideo, EditedVideo.id == PublishJob.edited_video_id)
        .where(EditedVideo.input_sha256 == source.sha256, EditedVideo.variant == variant,
               PublishJob.status.in_(("approved", "publishing", "published")), PublishJob.created_at >= since))


def pick_source(session: Session, variants: list[str]) -> tuple[MediaFile, str] | None:
    sources = [m for m in session.scalars(
        select(MediaFile).where(MediaFile.status == "completed", MediaFile.category.in_(SOURCE_CATEGORIES),
                                MediaFile.source_type.in_(SOURCE_TYPES), MediaFile.sha256.is_not(None))
        .order_by(MediaFile.completed_at.desc())) if m.path and Path(m.path).exists()]
    for variant in variants:
        for src in sources:
            if _source_used(session, src, variant) is None:
                return src, variant
    return None


def _caption_used(session: Session, caption: str) -> bool:
    since = utcnow() - timedelta(days=get_settings().autonomous_caption_reuse_days)
    return session.scalar(select(PublishJob.id).where(PublishJob.caption == caption, PublishJob.created_at >= since,
                                                      PublishJob.status.in_(("approved", "publishing", "published")))
                          .limit(1)) is not None


def unique_caption(session: Session, draft: ContentDraft) -> str | None:
    """Full caption that hasn't been used recently; varies the CTA line if needed."""
    from bots.content_bot.generator import full_caption
    cap = full_caption(draft)
    if not _caption_used(session, cap):
        return cap
    strat = st.strategy_for(draft.language, draft.segment)
    extras = [st.render(c) for c in strat.ctas] + [st.render(h) for h in strat.hooks.values()]
    for extra in extras:
        cand = f"{draft.caption}\n{extra}\n\n{' '.join(draft.hashtags)}".strip()
        if not _caption_used(session, cand):
            return cand
    return None


# ---------------------------------------------------------------- slot lifecycle
def _fail(slot: AutopilotSlot, status: str, error: str) -> AutopilotSlot:
    slot.status, slot.error, slot.updated_at = status, error[:2000], utcnow()
    log.warning("autopilot slot not scheduled", extra={"slot": slot.id, "status": status, "error": error[:200]})
    return slot


def prepare_slot(session: Session, slot: AutopilotSlot) -> AutopilotSlot:
    from bots.content_bot.generator import generate
    from bots.editing_bot.engine import render_request
    s = get_settings()
    slot.status, slot.updated_at = "preparing", utcnow()
    published_today = session.scalar(select(func.count(AutopilotSlot.id)).where(
        AutopilotSlot.local_date == slot.local_date, AutopilotSlot.status.in_(("scheduled", "published"))))
    if published_today >= s.autonomous_daily_reels:
        return _fail(slot, "skipped", f"daily cap of {s.autonomous_daily_reels} reached")
    rec, req = select_content(session, slot)
    pick = pick_source(session, preferred_variants(session, slot.slot_index, rec))
    if pick is None:
        return _fail(slot, "skipped", "no eligible source footage (all own/authorised videos were used with every "
                                      f"variant in the last {s.autonomous_source_reuse_days} days) — add more footage")
    source, variant = pick
    slot.recommendation_id, slot.source_media_id, slot.variant = rec.id if rec else None, source.id, variant
    slot.segment = req.segment
    draft = generate(session, req)
    slot.draft_id = draft.id
    caption = unique_caption(session, draft)
    if caption is None:
        return _fail(slot, "skipped", "caption would duplicate a recent post")
    evs = render_request(session, EditRequest(input_path=source.path, draft_id=draft.id, variants=[variant],
                                              max_duration=s.autonomous_max_duration))
    ev = evs[0]
    slot.edited_video_id = ev.id
    if ev.status != "completed":
        return _fail(slot, "failed", f"render failed: {ev.error}")
    try:
        job = publisher.create_job(session, ev.id, caption=caption, draft_id=draft.id, scheduled_at=slot.scheduled_at)
        if job.status == "pending_approval":
            publisher.approve(session, job, approved_by=AUTOPILOT)
    except publisher.PublishError as exc:
        return _fail(slot, "failed", f"publish job rejected: {exc}")
    slot.publish_job_id = job.id
    if not job.video_public_url:
        job.status, job.last_error = "failed", "no public video URL"
        return _fail(slot, "failed", "media not publicly accessible (PUBLIC_MEDIA_BASE_URL)")
    slot.status, slot.error, slot.updated_at = "scheduled", None, utcnow()
    log.info("autopilot slot scheduled", extra={"slot": slot.id, "variant": variant, "publish_job": job.id})
    return slot


def sync_slots(session: Session, now: datetime | None = None) -> None:
    now = now or utcnow()
    for slot in session.scalars(select(AutopilotSlot).where(AutopilotSlot.status.in_(("planned", "preparing", "scheduled")))):
        if slot.publish_job_id:
            job = session.get(PublishJob, slot.publish_job_id)
            if job and job.status == "published":
                slot.status, slot.error = "published", None
            elif job and job.status in ("failed", "rejected"):
                slot.status, slot.error = "failed", job.last_error or job.status
        elif slot.status in ("planned", "preparing") and slot.scheduled_at < now - timedelta(minutes=30):
            slot.status, slot.error = "missed", slot.error or "not prepared before its time (autopilot blocked or down)"
        slot.updated_at = utcnow()
    session.flush()


def check_consecutive_failures(session: Session) -> bool:
    n = get_settings().autonomous_max_consecutive_failures
    last = list(session.scalars(select(AutopilotSlot).where(AutopilotSlot.status.in_(("published", "failed")))
                                .order_by(AutopilotSlot.scheduled_at.desc()).limit(n)))
    if len(last) == n and all(s.status == "failed" for s in last):
        if not safety.is_stopped(session):
            safety.trip(session, f"{n} consecutive autopilot failures: {last[0].error or ''}"[:500])
        return True
    return False


def publish_due(session: Session, client: InstagramGraphClient | None) -> int:
    due = [j for j in publisher.due_jobs(session) if j.approved_by == AUTOPILOT]
    if not due:
        return 0
    own = client is None
    client = client or InstagramGraphClient()
    try:
        for job in due:
            if safety.is_stopped(session):
                break
            publisher.publish_job(session, job, client)
    finally:
        if own:
            client.close()
    return len(due)


def _maybe_monitor_auth(session: Session, client: InstagramGraphClient | None) -> None:
    s = get_settings()
    if not s.graph_enabled:
        return
    last = safety.latest_preflight(session, "auth")
    if last is None or utcnow() - last.created_at >= timedelta(minutes=s.auth_check_interval_minutes):
        preflight.run_auth_check(session, client)
    full = safety.latest_preflight(session, "full")
    # refresh the full preflight daily, but only once a test publish has ever succeeded
    if full is not None and utcnow() - full.created_at >= timedelta(hours=max(1, s.preflight_max_age_hours - 1)):
        if any(c["name"] == "test_publish" and c["ok"] for c in full.checks):
            preflight.run_preflight(session, client)


def tick(session: Session, client: InstagramGraphClient | None = None, now: datetime | None = None) -> dict[str, Any]:
    s = get_settings()
    now = now or utcnow()
    if not s.autonomous_mode:
        return {"active": False, "reason": "AUTONOMOUS_MODE is false"}
    _maybe_monitor_auth(session, client)
    plan_day(session, now)
    sync_slots(session, now)
    check_consecutive_failures(session)
    gate = safety.autopilot_gate(session)
    result: dict[str, Any] = {"active": True, "ready": gate["ready"], "blockers": gate["blockers"], "prepared": [], "published": 0}
    if gate["ready"]:
        lead = timedelta(minutes=s.autonomous_prepare_lead_minutes)
        for slot in session.scalars(select(AutopilotSlot).where(
                AutopilotSlot.status == "planned", AutopilotSlot.scheduled_at <= now + lead,
                AutopilotSlot.scheduled_at >= now - timedelta(minutes=30)).order_by(AutopilotSlot.scheduled_at)):
            try:
                prepare_slot(session, slot)
            except Exception as exc:  # noqa: BLE001 - one slot must not stop the tick
                _fail(slot, "failed", f"{type(exc).__name__}: {exc}")
            result["prepared"].append({"slot": slot.id, "status": slot.status, "error": slot.error})
        session.flush()
        result["published"] = publish_due(session, client)
        sync_slots(session, now)
        check_consecutive_failures(session)
    _maybe_write_reports(session, now)
    return result


# ---------------------------------------------------------------- reports
def report_path(d: date) -> Path:
    return get_settings().reports_dir / f"autopilot_report_{d.isoformat()}.md"


def daily_report(session: Session, d: date | None = None) -> Path:
    from bots.analytics_bot.analytics import account_summary, compare_variants
    s = get_settings()
    d = d or local_today()
    slots = list(session.scalars(select(AutopilotSlot).where(AutopilotSlot.local_date == d.isoformat())
                                 .order_by(AutopilotSlot.slot_index)))
    counts: dict[str, int] = {}
    for sl in slots:
        counts[sl.status] = counts.get(sl.status, 0) + 1
    gate = safety.autopilot_gate(session)
    full, auth = safety.latest_preflight(session, "full"), safety.latest_preflight(session, "auth")
    variants, account = compare_variants(session), account_summary(session)
    quota = next((c["detail"] for c in (full.checks if full else []) if c["name"] == "publishing_quota"), "n/a")
    lines = [f"# Autopilot report — {d.isoformat()} ({s.autonomous_timezone})", "",
             f"Target {s.autonomous_daily_reels} Reels · " + " · ".join(f"{k} {v}" for k, v in sorted(counts.items())),
             f"Autopilot ready: **{gate['ready']}**" + (f" — blockers: {'; '.join(gate['blockers'])}" if gate["blockers"] else ""),
             f"Emergency stop: {'ACTIVE' if safety.is_stopped(session) else 'off'}",
             f"Auth: {'ok' if auth and auth.passed else 'FAILING' if auth else 'not checked'}"
             + (f", token expires {full.token_expires_at:%Y-%m-%d}" if full and full.token_expires_at else ""),
             f"Publishing quota: {quota}", "", "## Slots", "",
             "| # | Time (UTC) | Status | Variant | Segment | Publish job | IG media | Note |", "|---|---|---|---|---|---|---|---|"]
    for sl in slots:
        job = session.get(PublishJob, sl.publish_job_id) if sl.publish_job_id else None
        lines.append(f"| {sl.slot_index + 1} | {sl.scheduled_at:%H:%M} | {sl.status} | {sl.variant or '—'} | {sl.segment or '—'} | "
                     f"{job.id if job else '—'} | {job.ig_media_id if job and job.ig_media_id else '—'} | {(sl.error or '')[:100]} |")
    lines += ["", "## Analytics", "", f"Followers {account.get('followers')} (change {account.get('follower_change')}), "
              f"profile views {account.get('profile_views')}, follower conversion {account.get('follower_conversion')}",
              f"Variant decision: {variants['recommendation'].get('message')}"]
    for v in "ABC":
        vs = variants["variants"][v]
        lines.append(f"- {v}: n={vs['samples']}, median views {vs['views']['median']}, "
                     f"saves+shares/reach {vs['shares_saves_per_reach']['median']}")
    p = report_path(d)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    p.with_suffix(".json").write_text(json.dumps({
        "date": d.isoformat(), "counts": counts, "gate": gate, "variants": variants, "account": account,
        "slots": [{"index": sl.slot_index, "scheduled_at": sl.scheduled_at.isoformat(), "status": sl.status,
                   "variant": sl.variant, "publish_job_id": sl.publish_job_id, "error": sl.error} for sl in slots],
    }, indent=2, default=str), encoding="utf-8")
    return p


def _maybe_write_reports(session: Session, now: datetime) -> None:
    today = local_today(now)
    yesterday = today - timedelta(days=1)
    if session.scalar(select(AutopilotSlot.id).where(AutopilotSlot.local_date == yesterday.isoformat()).limit(1)) \
            and not report_path(yesterday).exists():
        daily_report(session, yesterday)  # catch-up if the app was down at report time
    h, m = (int(x) for x in get_settings().autonomous_report_time.split(":"))
    local_now = now.replace(tzinfo=timezone.utc).astimezone(tz())
    if (local_now.hour, local_now.minute) >= (h, m):
        daily_report(session, today)


def status(session: Session) -> dict[str, Any]:
    s = get_settings()
    d = local_today()
    slots = list(session.scalars(select(AutopilotSlot).where(AutopilotSlot.local_date == d.isoformat())
                                 .order_by(AutopilotSlot.slot_index)))
    full, auth = safety.latest_preflight(session, "full"), safety.latest_preflight(session, "auth")
    return {
        "autonomous_mode": s.autonomous_mode, "daily_reels": s.autonomous_daily_reels, "timezone": s.autonomous_timezone,
        "slot_times": slot_times(), "gate": safety.autopilot_gate(session), "emergency": safety.emergency_status(session),
        "kill_file": str(safety.kill_file()),
        "preflight": {"passed": full.passed, "at": full.created_at.isoformat(), "checks": full.checks,
                      "token_expires_at": full.token_expires_at.isoformat() if full.token_expires_at else None} if full else None,
        "auth": {"passed": auth.passed, "at": auth.created_at.isoformat(), "checks": auth.checks} if auth else None,
        "today": [{"id": sl.id, "index": sl.slot_index, "scheduled_at": sl.scheduled_at.isoformat(), "status": sl.status,
                   "variant": sl.variant, "segment": sl.segment, "publish_job_id": sl.publish_job_id, "error": sl.error}
                  for sl in slots],
    }


# ---------------------------------------------------------------- job handlers
@register("autopilot.tick")
def _job_tick(session: Session, payload: dict[str, Any]) -> dict:
    return tick(session)


@register("autopilot.preflight")
def _job_preflight(session: Session, payload: dict[str, Any]) -> dict:
    run = preflight.run_preflight(session)
    return {"passed": run.passed, "checks": run.checks}


@register("autopilot.report")
def _job_report(session: Session, payload: dict[str, Any]) -> dict:
    return {"path": str(daily_report(session))}
