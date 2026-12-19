"""Pydantic I/O schemas shared by bots and API."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class NormalizedReel(BaseModel):
    """A Reel normalised from any source. Unknown metrics stay ``None``."""
    shortcode: str
    url: str
    creator_username: str | None = None
    caption: str | None = None
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    collaborators: list[str] = Field(default_factory=list)
    audio_track: str | None = None
    audio_artist: str | None = None
    audio_id: str | None = None
    is_original_audio: bool | None = None
    video_format: str | None = None
    hook: str | None = None
    hook_pattern: str | None = None
    posted_at: datetime | None = None
    duration_sec: float | None = None
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    followers: int | None = None
    source_query: str | None = None
    raw: dict[str, Any] | None = None


class ReelOut(BaseModel):
    model_config = {"from_attributes": True}
    id: int
    url: str
    creator_username: str | None
    views: int | None
    likes: int | None
    comments: int | None
    followers_at_capture: int | None
    viral_ratio: float | None
    engagement_rate: float | None
    outperformance: float | None
    audio_track: str | None
    audio_artist: str | None
    caption: str | None
    hashtags: list[str]
    category: str | None
    segment: str | None
    viral_score: float | None
    why_interesting: str | None
    adaptation: str | None
    is_promising: bool
    times_seen: int
    discovered_at: datetime


class DownloadRequest(BaseModel):
    urls: list[str]
    category: str = "viral"
    authorization_note: str | None = Field(
        default=None, description="Required for third-party sources: who authorised the download and how.")
    media_url: str | None = Field(default=None, description="Direct media URL (authorised source).")


class GenerateContentRequest(BaseModel):
    language: str = "punjabi"
    song_title: str | None = None
    mood: str | None = "romantic"
    segment: str | None = None
    notes: str | None = None
    recommendation_id: int | None = None


class EditRequest(BaseModel):
    input_path: str
    audio_path: str | None = None
    lyrics: list[str] = Field(default_factory=list)
    image_paths: list[str] = Field(default_factory=list)
    variants: list[str] = Field(default_factory=lambda: ["A", "B", "C"])
    draft_id: int | None = None
    max_duration: float = 30.0


class PublishCreateRequest(BaseModel):
    edited_video_id: int
    video_public_url: str
    caption: str | None = None
    draft_id: int | None = None
    scheduled_at: datetime | None = None


class CompetitorPostsImport(BaseModel):
    username: str
    profile: dict[str, Any] | None = None
    posts: list[dict[str, Any]] = Field(default_factory=list)
