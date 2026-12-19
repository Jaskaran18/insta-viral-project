"""Instagram Viral Reel Discovery Agent (Trend Discovery Bot, Module A).

Pipeline per run:
  1. Batch the target keywords (<=5 per Apify run).
  2. Call the Reel Trend Finder actor (or accept pre-fetched items).
  3. Normalise, de-duplicate (shortcode), snapshot metrics.
  4. Score: Viral Potential Score + why-interesting + suggested adaptation.
  5. Detect repeated audio/hashtags/hooks/formats and emerging trends.
  6. Generate recommendations (feeds Caption Bot / Editing Engine).
  7. Write the daily report (Markdown + JSON) and record the run.

Never downloads third-party videos: only URLs + research metadata.
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings, load_json_config
from app.core.logging import get_logger
from app.models.entities import DiscoveryRun, Reel, utcnow
from app.services import apify_client as ac
from app.services import text_utils as tu
from bots.research_bot.audience import ReferenceProfile, build_reference_profile
from bots.research_bot.recommendations import recommend_for_reel, recommend_for_trend
from bots.trend_bot import scoring
from bots.trend_bot.report import write_daily_report
from bots.trend_bot.store import reel_growth, upsert_reel
from bots.trend_bot.trends import detect_trends

log = get_logger("discovery")
Fetcher = Callable[[list[str]], list[dict[str, Any]]]


def target_batches() -> list[list[dict[str, Any]]]:
    cfg = load_json_config("discovery")
    size = min(5, cfg.get("max_queries_per_run", 5))
    targets = cfg["targets"]
    return [targets[i:i + size] for i in range(0, len(targets), size)]


def apify_fetcher(client: ac.ApifyClient) -> Fetcher:
    niche = load_json_config("discovery")["niche"]
    settings = get_settings()

    def fetch(queries: list[str]) -> list[dict[str, Any]]:
        return client.run_actor(settings.apify_actor_id, ac.build_trend_finder_input(queries, niche=niche))
    return fetch


def explain(reel: Reel, result: scoring.ScoreResult) -> str:
    bits: list[str] = []
    i = result.inputs
    if i.get("views_to_followers") is not None:
        bits.append(f"{i['views_to_followers']:.1f}x views vs followers")
        floor = load_json_config("scoring").get("min_followers_for_ratio", 0)
        if reel.followers_at_capture is not None and reel.followers_at_capture < floor:
            bits.append(f"small account ({reel.followers_at_capture} followers) — ratio damped in score")
    if i.get("outperformance") is not None and i["outperformance"] >= load_json_config("discovery")["outperformance_multiplier"]:
        bits.append(f"{i['outperformance']:.1f}x the creator's usual views")
    if i.get("growth_per_day") is not None and i["growth_per_day"] > 0:
        bits.append(f"views growing {i['growth_per_day'] * 100:.0f}%/day between snapshots")
    if i.get("engagement_rate") is not None:
        bits.append(f"{i['engagement_rate'] * 100:.1f}% engagement/views")
    if reel.audio_track and not reel.is_original_audio:
        bits.append(f"reusable audio '{reel.audio_track}'")
    if reel.hook_pattern and reel.hook_pattern != "plain statement":
        bits.append(f"'{reel.hook_pattern}' hook")
    if (result.components.get("reference_similarity") or 0) >= 0.4:
        bits.append("close to reference-account content")
    if not bits:
        return "Relevant to target categories; performance data incomplete."
    if result.confidence < 0.6:
        bits.append(f"(partial data, confidence {result.confidence:.0%})")
    return "; ".join(bits)


def adaptation(reel: Reel) -> str:
    artist = get_settings().artist_username
    fmt = reel.video_format or "cover"
    song = f"'{reel.audio_track}'" if reel.audio_track else "a song in this style"
    hook = {"question": "open with a sung question line", "pov": "use a POV text hook",
            "underrated": "frame it as an underrated song", "nostalgia": "lean into nostalgia in the first frame"}.get(
        reel.hook_pattern or "", "sing the strongest line in the first 2 seconds")
    return (f"Original {fmt.replace('_', ' ')} by @{artist}: record {song} with own vocals "
            f"(licensed/original audio), {hook}; do not reuse the source video.")


def score_reel(session: Session, reel: Reel, ref: ReferenceProfile) -> scoring.ScoreResult:
    seg_scores = tu.segment_scores(reel.caption, reel.hashtags or [], reel.audio_track)
    relevance = max(seg_scores.values()) if seg_scores else None
    if reel.source_query:  # it came from one of our target categories
        relevance = max(relevance or 0.0, 0.5)
    result = scoring.viral_potential(
        views=reel.views, followers=reel.followers_at_capture, likes=reel.likes, comments=reel.comments,
        growth=reel_growth(session, reel), relevance=relevance,
        reference_similarity=ref.similarity(hashtags=reel.hashtags or [], audio=reel.audio_track,
                                            video_format=reel.video_format, segment=reel.segment,
                                            hook_pattern=reel.hook_pattern),
        outperf=reel.outperformance)
    reel.viral_score = result.score
    reel.score_breakdown = result.as_dict()
    threshold = load_json_config("discovery")["promising_threshold"]
    reel.is_promising = bool(result.score is not None and result.score >= threshold and result.confidence >= 0.5)
    reel.why_interesting = explain(reel, result)
    reel.adaptation = adaptation(reel)
    return result


def ingest_items(session: Session, items: list[dict[str, Any]], run: DiscoveryRun,
                 query_meta: dict[str, dict[str, Any]], ref: ReferenceProfile) -> list[Reel]:
    rows = ac.split_rows(items)
    for d in rows["digest"]:
        run.digests = [*(run.digests or []), {k: d.get(k) for k in ("summary", "digest", "whatsWorking", "ideas",
                                                                    "medianViews", "reelsAnalyzed")}]
    touched: list[Reel] = []
    for item in rows["reel"] + rows["other"]:
        norm = ac.normalize_reel(item)
        if norm is None:
            continue
        run.items_received += 1
        meta = query_meta.get(tu.normalize_tag(norm.source_query or ""), {})
        reel, created = upsert_reel(session, norm, source=run.source, category=meta.get("category"),
                                    segment=meta.get("segment"))
        run.new_reels += int(created)
        run.duplicates += int(not created)
        score_reel(session, reel, ref)
        touched.append(reel)
    return touched


def run_discovery(session: Session, fetcher: Fetcher | None = None, *, source: str = "apify",
                  write_report: bool = True) -> DiscoveryRun:
    if fetcher is None:
        fetcher = apify_fetcher(ac.ApifyClient())
    run = DiscoveryRun(source=source, status="running")
    session.add(run)
    session.flush()
    ref = build_reference_profile(session)
    errors: list[str] = []
    for batch in target_batches():
        queries = [t["query"] for t in batch]
        run.queries = [*(run.queries or []), *queries]
        meta = {tu.normalize_tag(t["query"]): t for t in batch}
        try:
            items = fetcher(queries)
        except Exception as exc:  # one failed batch must not lose the others
            log.error("discovery batch failed", extra={"queries": queries, "error": str(exc)})
            errors.append(f"{queries}: {exc}")
            continue
        ingest_items(session, items, run, meta, ref)
        session.flush()
    finalize_run(session, run, ref, errors, write_report)
    return run


def finalize_run(session: Session, run: DiscoveryRun, ref: ReferenceProfile, errors: list[str],
                 write_report: bool = True) -> None:
    trends = detect_trends(session)
    for t in trends:
        recommend_for_trend(session, t, ref)
    promising = list(session.scalars(select(Reel).where(Reel.is_promising, Reel.last_seen_at >= run.started_at)))
    for r in promising:
        recommend_for_reel(session, r, ref)
    run.promising = len(promising)
    run.finished_at = utcnow()
    run.error = "\n".join(errors) or None
    total_batches = len(target_batches())
    run.status = "failed" if errors and len(errors) >= total_batches and run.items_received == 0 else (
        "partial" if errors else "succeeded")
    session.flush()
    if write_report:
        run.report_path = str(write_daily_report(session, run))
    log.info("discovery finished", extra={"run_id": run.id, "new": run.new_reels, "dupes": run.duplicates,
                                          "promising": run.promising, "status": run.status})


def import_items(session: Session, items: list[dict[str, Any]], *, source: str = "manual",
                 category: str | None = None, segment: str | None = None) -> DiscoveryRun:
    """Manual / URL-collection import path (same scoring + trend pipeline)."""
    run = DiscoveryRun(source=source, status="running", queries=[])
    session.add(run)
    session.flush()
    ref = build_reference_profile(session)
    meta = {"": {"category": category, "segment": segment}} if (category or segment) else {}
    ingest_items(session, items, run, meta, ref)
    finalize_run(session, run, ref, [], write_report=False)
    return run


def top_discoveries(session: Session, limit: int = 50, *, promising_only: bool = False,
                    segment: str | None = None, exclude_competitors: bool = False) -> list[Reel]:
    q = select(Reel).where(Reel.viral_score.is_not(None))
    if promising_only:
        q = q.where(Reel.is_promising)
    if segment:
        q = q.where(Reel.segment == segment)
    if exclude_competitors:
        q = q.where(Reel.is_competitor_content.is_(False))
    return list(session.scalars(q.order_by(Reel.viral_score.desc(), Reel.discovered_at.desc()).limit(limit)))


def reel_output(r: Reel) -> dict[str, Any]:
    """The per-Reel output contract requested for promising Reels."""
    return {
        "url": r.url, "creator": r.creator_username, "views": r.views, "likes": r.likes, "comments": r.comments,
        "followers": r.followers_at_capture, "viral_ratio": r.viral_ratio, "audio": (
            f"{r.audio_track} — {r.audio_artist}" if r.audio_track and r.audio_artist else r.audio_track),
        "caption": r.caption, "hashtags": r.hashtags, "content_category": r.category, "segment": r.segment,
        "viral_score": r.viral_score, "confidence": (r.score_breakdown or {}).get("confidence"),
        "why_interesting": r.why_interesting, "suggested_adaptation": r.adaptation,
        "first_discovered": r.discovered_at.isoformat() if r.discovered_at else None, "times_seen": r.times_seen,
    }
