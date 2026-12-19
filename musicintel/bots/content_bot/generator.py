"""Caption Generation Bot (Module E).

Generates hooks, caption, hashtags, description, CTAs and editing
instructions. Uses Claude when ANTHROPIC_API_KEY is set; otherwise (or on
failure) uses the deterministic language strategies, and records which
source produced the draft. Hindi and Punjabi audiences get different
strategies (see strategies.py).
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import register
from app.core.logging import get_logger
from app.models.entities import ContentDraft, Recommendation
from app.models.schemas import GenerateContentRequest
from bots.content_bot import strategies as st

log = get_logger("content")


class EditingInstructions(BaseModel):
    variant: str = Field(description="A (emotional cinematic), B (Punjabi attitude) or C (viral fast edit)")
    pacing: str
    text_overlays: list[str]
    color_grade: str
    notes: str


class ContentPackage(BaseModel):
    hooks: list[str]
    caption: str
    hashtags: list[str]
    description: str
    cta: list[str]
    editing_instructions: EditingInstructions


SYSTEM = """You write Instagram Reel copy for an Indian music-discovery page that promotes the independent singer @{artist}.
Audience strategy for this request ({language}): tone = {tone}; caption style = {style}.
Rules: original copy only (never copy other creators' captions); no false claims about chart positions, streams or follower counts;
credit the original song/artist when a cover is used; 8-14 relevant hashtags, mixing broad and niche; hooks must work as on-screen text
in the first 2 seconds (max 9 words each); captions under 300 characters before hashtags."""


def _template_package(req: GenerateContentRequest, rec: Recommendation | None) -> ContentPackage:
    strat = st.strategy_for(req.language, req.segment)
    mood = (req.mood or "default").lower()
    hooks = [rec.hook] if rec else []
    hooks += [strat.hooks.get(mood, strat.hooks["default"]), strat.hooks["default"]]
    hooks = list(dict.fromkeys(hooks))[:3]
    caption = st.render(strat.captions.get(mood, strat.captions["default"]), song=req.song_title)
    variant = (rec.editing_variant if rec and rec.editing_variant else st.VARIANT_FOR_MOOD.get(mood, "C"))
    tags = rec.hashtags if rec else st.hashtags_for(req.segment or {"punjabi": "A", "hindi": "B", "haryanvi": "C"}.get(strat.language))
    return ContentPackage(
        hooks=hooks, caption=caption, hashtags=tags,
        description=f"{req.song_title or 'Cover'} — {mood} {strat.language} vocals by @{get_settings().artist_username}.",
        cta=[st.render(c) for c in strat.ctas],
        editing_instructions=EditingInstructions(
            variant=variant,
            pacing={"A": "slow, 2-3s shots, smooth zoom", "B": "cuts on every beat", "C": "0.5-1s shots, loop ending"}[variant],
            text_overlays=hooks[:1] + ([req.song_title] if req.song_title else []),
            color_grade={"A": "dark teal/orange, low saturation", "B": "high contrast, warm", "C": "punchy, bright"}[variant],
            notes="Put the strongest sung line in the first 2 seconds; end on a frame that loops into the start."))


def _claude_package(req: GenerateContentRequest, rec: Recommendation | None) -> ContentPackage:
    from app.services.claude_client import ClaudeClient
    strat = st.strategy_for(req.language, req.segment)
    settings = get_settings()
    prompt = [f"Language/audience: {strat.language}", f"Song: {req.song_title or 'unknown (generic music post)'}",
              f"Mood: {req.mood or 'any'}"]
    if rec:
        prompt += [f"Trend context: {rec.title}", f"Recommended format: {rec.reel_format}",
                   f"Suggested hook: {rec.hook}", f"Suggested hashtags: {' '.join(rec.hashtags)}",
                   f"Artist angle: {rec.artist_connection}", f"Preferred editing variant: {rec.editing_variant}"]
    if req.notes:
        prompt.append(f"Notes from the team: {req.notes}")
    prompt.append("Return 3 hooks, one caption, hashtags (with #), a one-paragraph description, 3 CTAs and editing instructions.")
    system = SYSTEM.format(artist=settings.artist_username, language=strat.language, tone=strat.tone, style=strat.caption_style)
    return ClaudeClient().generate(system, "\n".join(prompt), ContentPackage)


def generate(session: Session, req: GenerateContentRequest) -> ContentDraft:
    rec = session.get(Recommendation, req.recommendation_id) if req.recommendation_id else None
    if rec and not req.segment:
        req.segment = rec.segment
        req.language = st.SEGMENT_LANGUAGE.get(rec.segment, req.language)
    source = "template"
    package: ContentPackage
    if get_settings().claude_enabled:
        try:
            package = _claude_package(req, rec)
            source = "claude"
        except Exception as exc:  # noqa: BLE001 - fall back, but record it
            log.warning("claude generation failed; using templates", extra={"error": str(exc)})
            package = _template_package(req, rec)
    else:
        package = _template_package(req, rec)
    hashtags = ["#" + h.lstrip("#") for h in package.hashtags][:15]
    draft = ContentDraft(recommendation_id=rec.id if rec else None, language=req.language, segment=req.segment,
                         song_title=req.song_title, mood=req.mood, hooks=package.hooks, caption=package.caption,
                         hashtags=hashtags, description=package.description, cta=package.cta,
                         editing_instructions=package.editing_instructions.model_dump(), source=source)
    session.add(draft)
    if rec:
        rec.status = "drafted"
    session.flush()
    return draft


def full_caption(draft: ContentDraft) -> str:
    return f"{draft.caption}\n\n{' '.join(draft.hashtags)}".strip()


@register("content.generate")
def _job_generate(session: Session, payload: dict[str, Any]) -> dict:
    draft = generate(session, GenerateContentRequest(**payload))
    return {"draft_id": draft.id, "source": draft.source}
