"""Daily trend report (Markdown + JSON) written to ``reports/``."""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import DiscoveryRun, Recommendation, Trend


def _fmt(n: float | int | None, pct: bool = False) -> str:
    if n is None:
        return "n/a"
    if pct:
        return f"{n * 100:.1f}%"
    if isinstance(n, float):
        return f"{n:.2f}"
    return f"{n:,}"


def write_daily_report(session: Session, run: DiscoveryRun) -> Path:
    from bots.trend_bot.discovery_agent import reel_output, top_discoveries
    from bots.trend_bot.trends import repeated_patterns

    settings = get_settings()
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    day = (run.finished_at or run.started_at).strftime("%Y-%m-%d")
    stem = settings.reports_dir / f"trend_report_{day}_run{run.id}"
    top = top_discoveries(session, 20, promising_only=False)
    emerging = list(session.scalars(select(Trend).where(Trend.is_emerging).order_by(Trend.creator_count.desc()).limit(15)))
    recs = list(session.scalars(select(Recommendation).where(Recommendation.status == "new")
                                .order_by(Recommendation.opportunity_score.desc().nulls_last()).limit(10)))
    patterns = repeated_patterns(session)

    lines = [f"# MusicIntel daily trend report — {day}", "",
             f"Run #{run.id} · status **{run.status}** · queries: {', '.join(run.queries or []) or 'manual import'}",
             f"Reels received {run.items_received} · new {run.new_reels} · previously seen {run.duplicates} · promising {run.promising}",
             "", "> Scores use views relative to followers, engagement relative to views, snapshot growth and "
             "relevance. Raw views alone are never treated as virality. `n/a` = not publicly available.", ""]
    if run.error:
        lines += ["**Errors:**", "```", run.error, "```", ""]
    lines += ["## Top discoveries", "", "| # | Score | Creator | Views | Followers | V/F | Eng. | Audio | Category | Why |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(top, 1):
        lines.append(f"| {i} | {_fmt(r.viral_score)} | [@{r.creator_username}]({r.url}) | {_fmt(r.views)} | "
                     f"{_fmt(r.followers_at_capture)} | {_fmt(r.viral_ratio)} | {_fmt(r.engagement_rate, True)} | "
                     f"{(r.audio_track or '—')[:30]} | {r.category or '—'} | {(r.why_interesting or '')[:80]} |")
    lines += ["", "## Emerging trends", ""]
    lines += [f"- **{t.kind}** {t.label} — {t.creator_count} creators / {t.reel_count} Reels, median V/F {_fmt(t.median_ratio)}"
              for t in emerging] or ["- none detected yet (needs >=2 creators using the same pattern)"]
    lines += ["", "## Repeated patterns (7 days)", ""]
    for k, vals in patterns.items():
        lines.append(f"- **{k}**: " + (", ".join(f"{v} ({n})" for v, n in vals) or "—"))
    if run.digests:
        lines += ["", "## Apify actor digest (AI-written by the actor; treat as a hint)", ""]
        for d in run.digests:
            lines.append(f"- {d.get('summary') or d.get('digest') or ''}"[:600])
    lines += ["", f"## Recommendations for @{settings.artist_username}", ""]
    for rec in recs:
        lines += [f"### {rec.title}", f"- Segment: {rec.segment} · Music: {rec.music_category} · Variant: {rec.editing_variant}",
                  f"- Format: {rec.reel_format}", f"- Hook: {rec.hook}", f"- Hashtags: {' '.join(rec.hashtags)}",
                  f"- Artist connection: {rec.artist_connection}", ""]
    stem.with_suffix(".md").write_text("\n".join(lines), encoding="utf-8")
    stem.with_suffix(".json").write_text(json.dumps({
        "run": {"id": run.id, "status": run.status, "new": run.new_reels, "duplicates": run.duplicates},
        "top": [reel_output(r) for r in top],
        "emerging_trends": [{"kind": t.kind, "label": t.label, "creators": t.creator_count, "reels": t.reel_count,
                             "median_ratio": t.median_ratio} for t in emerging],
        "patterns": patterns,
    }, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return stem.with_suffix(".md")


def latest_report(reports_dir: Path) -> Path | None:
    files = sorted(reports_dir.glob("trend_report_*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None

