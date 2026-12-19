"""ORM models. Portable types only (works on SQLite and PostgreSQL).

Convention: any metric that is not publicly available is stored as NULL,
never as 0, so the UI and scoring can tell "unknown" from "zero".
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------
# Job queue
# --------------------------------------------------------------------------
class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending|running|done|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# --------------------------------------------------------------------------
# Creators, competitors and discovered Reels
# --------------------------------------------------------------------------
class Creator(Base):
    __tablename__ = "creators"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    biography: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    external_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    followers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    following: Mapped[int | None] = mapped_column(Integer, nullable=True)
    posts_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_competitor: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_reference: Mapped[bool] = mapped_column(Boolean, default=False)
    is_permanent: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    profile_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    snapshots: Mapped[list["CreatorSnapshot"]] = relationship(back_populates="creator", cascade="all, delete-orphan")


class CreatorSnapshot(Base):
    __tablename__ = "creator_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    creator_id: Mapped[int] = mapped_column(ForeignKey("creators.id", ondelete="CASCADE"), index=True)
    followers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    posts_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="apify")
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    creator: Mapped[Creator] = relationship(back_populates="snapshots")


class Reel(Base):
    __tablename__ = "reels"
    id: Mapped[int] = mapped_column(primary_key=True)
    shortcode: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    url: Mapped[str] = mapped_column(String(512))
    creator_username: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    creator_id: Mapped[int | None] = mapped_column(ForeignKey("creators.id"), nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    hashtags: Mapped[list[str]] = mapped_column(JSON, default=list)
    mentions: Mapped[list[str]] = mapped_column(JSON, default=list)
    collaborators: Mapped[list[str]] = mapped_column(JSON, default=list)
    audio_track: Mapped[str | None] = mapped_column(String(255), nullable=True)
    audio_artist: Mapped[str | None] = mapped_column(String(255), nullable=True)
    audio_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    is_original_audio: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    video_format: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hook: Mapped[str | None] = mapped_column(Text, nullable=True)
    hook_pattern: Mapped[str | None] = mapped_column(String(64), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    followers_at_capture: Mapped[int | None] = mapped_column(Integer, nullable=True)
    viral_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    engagement_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    outperformance: Mapped[float | None] = mapped_column(Float, nullable=True)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    segment: Mapped[str | None] = mapped_column(String(4), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(32), default="apify")
    source_query: Mapped[str | None] = mapped_column(String(128), nullable=True)
    viral_score: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    score_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    why_interesting: Mapped[str | None] = mapped_column(Text, nullable=True)
    adaptation: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_promising: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_competitor_content: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    times_seen: Mapped[int] = mapped_column(Integer, default=1)
    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    snapshots: Mapped[list["ReelSnapshot"]] = relationship(back_populates="reel", cascade="all, delete-orphan")


class ReelSnapshot(Base):
    __tablename__ = "reel_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    reel_id: Mapped[int] = mapped_column(ForeignKey("reels.id", ondelete="CASCADE"), index=True)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    followers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    reel: Mapped[Reel] = relationship(back_populates="snapshots")


class Trend(Base):
    __tablename__ = "trends"
    __table_args__ = (UniqueConstraint("kind", "key", name="uq_trend_kind_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)  # audio|hashtag|hook|format
    key: Mapped[str] = mapped_column(String(255))
    label: Mapped[str] = mapped_column(String(255))
    segment: Mapped[str | None] = mapped_column(String(4), nullable=True)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reel_count: Mapped[int] = mapped_column(Integer, default=0)
    creator_count: Mapped[int] = mapped_column(Integer, default=0)
    median_views: Mapped[float | None] = mapped_column(Float, nullable=True)
    median_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    previous_reel_count: Mapped[int] = mapped_column(Integer, default=0)
    growth: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_emerging: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    example_urls: Mapped[list[str]] = mapped_column(JSON, default=list)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DiscoveryRun(Base):
    __tablename__ = "discovery_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running")
    source: Mapped[str] = mapped_column(String(32), default="apify")
    queries: Mapped[list[str]] = mapped_column(JSON, default=list)
    items_received: Mapped[int] = mapped_column(Integer, default=0)
    new_reels: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    promising: Mapped[int] = mapped_column(Integer, default=0)
    digests: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    report_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Recommendation(Base):
    __tablename__ = "recommendations"
    id: Mapped[int] = mapped_column(primary_key=True)
    trend_id: Mapped[int | None] = mapped_column(ForeignKey("trends.id", ondelete="SET NULL"), nullable=True, index=True)
    reel_id: Mapped[int | None] = mapped_column(ForeignKey("reels.id", ondelete="SET NULL"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    segment: Mapped[str] = mapped_column(String(4))
    reel_format: Mapped[str] = mapped_column(Text)
    hook: Mapped[str] = mapped_column(Text)
    caption: Mapped[str] = mapped_column(Text)
    hashtags: Mapped[list[str]] = mapped_column(JSON, default=list)
    music_category: Mapped[str] = mapped_column(String(64))
    artist_connection: Mapped[str] = mapped_column(Text)
    editing_variant: Mapped[str | None] = mapped_column(String(1), nullable=True)
    opportunity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="rules")
    status: Mapped[str] = mapped_column(String(16), default="new")  # new|drafted|dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------
# Downloads
# --------------------------------------------------------------------------
class MediaFile(Base):
    __tablename__ = "media_files"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_url: Mapped[str] = mapped_column(String(1024))
    normalized_url: Mapped[str] = mapped_column(String(1024), index=True)
    media_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_type: Mapped[str] = mapped_column(String(32))  # own_graph|authorized_direct|upload
    authorization_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(32), default="viral")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    bytes_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bytes_done: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    ig_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# --------------------------------------------------------------------------
# Own profile monitoring
# --------------------------------------------------------------------------
class OwnMedia(Base):
    __tablename__ = "own_media"
    id: Mapped[int] = mapped_column(primary_key=True)
    ig_media_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    media_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    media_product_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    permalink: Mapped[str | None] = mapped_column(String(512), nullable=True)
    media_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    like_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(1), nullable=True)  # A/B/C if we produced it
    is_new: Mapped[bool] = mapped_column(Boolean, default=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    snapshots: Mapped[list["OwnMediaSnapshot"]] = relationship(back_populates="media", cascade="all, delete-orphan")


class OwnMediaSnapshot(Base):
    __tablename__ = "own_media_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    own_media_id: Mapped[int] = mapped_column(ForeignKey("own_media.id", ondelete="CASCADE"), index=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    media: Mapped[OwnMedia] = relationship(back_populates="snapshots")


class AccountSnapshot(Base):
    __tablename__ = "account_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    followers_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    follows_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    media_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    insights: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


# --------------------------------------------------------------------------
# Content generation, editing and publishing
# --------------------------------------------------------------------------
class ContentDraft(Base):
    __tablename__ = "content_drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    recommendation_id: Mapped[int | None] = mapped_column(ForeignKey("recommendations.id", ondelete="SET NULL"), nullable=True)
    language: Mapped[str] = mapped_column(String(16))  # hindi|punjabi|haryanvi|mixed
    segment: Mapped[str | None] = mapped_column(String(4), nullable=True)
    song_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mood: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hooks: Mapped[list[str]] = mapped_column(JSON, default=list)
    caption: Mapped[str] = mapped_column(Text)
    hashtags: Mapped[list[str]] = mapped_column(JSON, default=list)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    cta: Mapped[list[str]] = mapped_column(JSON, default=list)
    editing_instructions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(16), default="template")  # claude|template
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EditedVideo(Base):
    __tablename__ = "edited_videos"
    __table_args__ = (UniqueConstraint("input_sha256", "variant", "draft_id", name="uq_edit_input_variant"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    input_path: Mapped[str] = mapped_column(String(1024))
    input_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    audio_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    draft_id: Mapped[int | None] = mapped_column(ForeignKey("content_drafts.id", ondelete="SET NULL"), nullable=True)
    variant: Mapped[str] = mapped_column(String(1))  # A|B|C
    status: Mapped[str] = mapped_column(String(16), default="pending")
    output_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PublishJob(Base):
    __tablename__ = "publish_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    edited_video_id: Mapped[int | None] = mapped_column(ForeignKey("edited_videos.id", ondelete="SET NULL"), nullable=True, unique=True)
    draft_id: Mapped[int | None] = mapped_column(ForeignKey("content_drafts.id", ondelete="SET NULL"), nullable=True)
    video_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    video_public_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    caption: Mapped[str] = mapped_column(Text, default="")
    variant: Mapped[str | None] = mapped_column(String(1), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending_approval", index=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    container_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ig_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# --------------------------------------------------------------------------
# Autonomous publishing (autopilot)
# --------------------------------------------------------------------------
class SystemFlag(Base):
    """Key/value runtime flags (e.g. emergency stop) that survive restarts."""
    __tablename__ = "system_flags"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PreflightRun(Base):
    __tablename__ = "preflight_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="full")  # full|auth
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AutopilotSlot(Base):
    __tablename__ = "autopilot_slots"
    __table_args__ = (UniqueConstraint("local_date", "slot_index", name="uq_autopilot_day_slot"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    local_date: Mapped[str] = mapped_column(String(10), index=True)  # YYYY-MM-DD in AUTONOMOUS_TIMEZONE
    slot_index: Mapped[int] = mapped_column(Integer)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    status: Mapped[str] = mapped_column(String(16), default="planned", index=True)
    # planned|preparing|scheduled|published|failed|skipped|missed
    recommendation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    draft_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_media_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    edited_video_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    publish_job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(1), nullable=True)
    segment: Mapped[str | None] = mapped_column(String(4), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
