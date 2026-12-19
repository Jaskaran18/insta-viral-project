"""Instagram Media Downloader (Module B) — authorised sources only.

Accepted sources:
* ``own_graph``          — media from OUR Professional account. The media URL
                            comes from the official Graph API (``media_url``).
* ``authorized_direct``  — a direct media URL the user has rights to (e.g. a
                            collaborator's file link). Requires
                            ALLOW_THIRD_PARTY_DOWNLOADS=true AND a written
                            authorization note, which is stored.
* ``upload``             — a local file imported from disk.

Third-party Instagram page URLs are NEVER fetched or scraped. They are
recorded as research-only entries (status ``research_only``).

Features: batch import, progress, SHA-256, duplicate detection (URL and
content hash), category folders, atomic writes, retry.
"""
from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path
from typing import Callable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.jobs import PermanentJobError, enqueue, register
from app.core.logging import get_logger
from app.models.entities import MediaFile, OwnMedia, utcnow
from app.services import text_utils as tu

log = get_logger("download")
CATEGORIES = {"hindi", "punjabi", "romantic", "viral", "own_profile", "processed", "approved"}
CHUNK = 1024 * 256


class NotAuthorizedError(PermanentJobError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def target_dir(category: str) -> Path:
    if category not in CATEGORIES:
        raise ValueError(f"unknown category '{category}'. Use one of {sorted(CATEGORIES)}")
    d = get_settings().downloads_dir / category / utcnow().strftime("%Y-%m")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text)[:60].strip("_") or "media"


def _own_media_for(session: Session, url: str) -> OwnMedia | None:
    norm = tu.normalize_instagram_url(url)
    for m in session.scalars(select(OwnMedia).where(OwnMedia.permalink.is_not(None))):
        if tu.normalize_instagram_url(m.permalink or "") == norm:
            return m
    return None


def register_request(session: Session, url: str, *, category: str = "viral", media_url: str | None = None,
                     authorization_note: str | None = None) -> MediaFile:
    """Create (or return existing) download record and decide its source type.
    Does not download — enqueue_download() / process_download() do that."""
    url = url.strip()
    norm = tu.normalize_instagram_url(url)
    existing = session.scalar(select(MediaFile).where(MediaFile.normalized_url == norm,
                                                      MediaFile.status.in_(("pending", "downloading", "completed"))))
    if existing:
        return existing
    category = category if category in CATEGORIES else "viral"
    mf = MediaFile(source_url=url, normalized_url=norm, category=category, authorization_note=authorization_note)
    own = _own_media_for(session, url) if tu.is_instagram_url(url) else None
    settings = get_settings()
    if own is not None:
        mf.source_type, mf.media_url, mf.ig_media_id = "own_graph", own.media_url, own.ig_media_id
        mf.category = "own_profile"
    elif tu.is_instagram_url(url) and not media_url:
        mf.source_type, mf.status = "research_only", "research_only"
        mf.error = ("Third-party Instagram page: stored as a research URL only. Provide an authorised direct "
                    "media URL + authorization note to download.")
    else:
        mf.source_type = "authorized_direct"
        mf.media_url = media_url or url
        if not settings.allow_third_party_downloads:
            mf.status, mf.error = "blocked", "ALLOW_THIRD_PARTY_DOWNLOADS is false"
        elif not (authorization_note and authorization_note.strip()):
            mf.status, mf.error = "blocked", "authorization_note is required for third-party sources"
    session.add(mf)
    session.flush()
    return mf


def enqueue_download(session: Session, mf: MediaFile) -> None:
    if mf.status == "pending":
        enqueue(session, "download.media", {"media_file_id": mf.id}, dedupe_key=f"download:{mf.id}", max_attempts=4)


def batch_import(session: Session, urls: list[str], **kw) -> list[MediaFile]:
    out = []
    for u in urls:
        if not u.strip():
            continue
        mf = register_request(session, u, **kw)
        enqueue_download(session, mf)
        out.append(mf)
    return out


def import_local_file(session: Session, path: Path, category: str = "own_profile") -> MediaFile:
    digest = sha256_file(path)
    dup = session.scalar(select(MediaFile).where(MediaFile.sha256 == digest, MediaFile.status == "completed"))
    if dup:
        return dup
    dest = target_dir(category) / f"{_safe_name(path.stem)}_{digest[:10]}{path.suffix.lower()}"
    shutil.copy2(path, dest)
    mf = MediaFile(source_url=str(path), normalized_url=f"file://{digest}", source_type="upload", category=category,
                   status="completed", progress=1.0, sha256=digest, path=str(dest), bytes_total=dest.stat().st_size,
                   bytes_done=dest.stat().st_size, completed_at=utcnow())
    session.add(mf)
    session.flush()
    return mf


def process_download(session: Session, mf: MediaFile, *, transport: httpx.BaseTransport | None = None,
                     progress_cb: Callable[[MediaFile], None] | None = None) -> MediaFile:
    if mf.status == "completed":
        return mf
    if mf.source_type not in {"own_graph", "authorized_direct"} or mf.status in {"blocked", "research_only"}:
        raise NotAuthorizedError(mf.error or "source not authorised for download")
    if not mf.media_url:
        if mf.source_type == "own_graph" and mf.ig_media_id:
            from app.services.instagram_graph import InstagramGraphClient
            mf.media_url = InstagramGraphClient().get_media(mf.ig_media_id).get("media_url")
        if not mf.media_url:
            raise PermanentJobError("no media URL available")
    mf.status, mf.attempts, mf.error = "downloading", mf.attempts + 1, None
    session.flush()
    folder = target_dir(mf.category)
    tmp = folder / f".part_{mf.id}"
    h = hashlib.sha256()
    try:
        with httpx.Client(timeout=120, follow_redirects=True, transport=transport) as client:
            with client.stream("GET", mf.media_url) as resp:
                if resp.status_code in (401, 403, 404):
                    raise PermanentJobError(f"HTTP {resp.status_code} (expired or unauthorised URL)")
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0) or None
                mf.bytes_total, mf.bytes_done = total, 0
                with open(tmp, "wb") as f:
                    for chunk in resp.iter_bytes(CHUNK):
                        f.write(chunk)
                        h.update(chunk)
                        mf.bytes_done += len(chunk)
                        mf.progress = round(mf.bytes_done / total, 3) if total else 0.0
                        if progress_cb:
                            progress_cb(mf)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        mf.status, mf.error = "failed", f"{type(exc).__name__}: {exc}"
        session.flush()
        raise
    digest = h.hexdigest()
    dup = session.scalar(select(MediaFile).where(MediaFile.sha256 == digest, MediaFile.status == "completed",
                                                 MediaFile.id != mf.id))
    if dup:
        tmp.unlink(missing_ok=True)
        mf.status, mf.duplicate_of_id, mf.sha256, mf.path = "duplicate", dup.id, digest, dup.path
        mf.progress, mf.completed_at = 1.0, utcnow()
        log.info("duplicate download skipped", extra={"media_file_id": mf.id, "duplicate_of": dup.id})
        return mf
    name = _safe_name(mf.ig_media_id or tu.shortcode_from_url(mf.source_url) or Path(mf.source_url).stem)
    dest = folder / f"{name}_{digest[:10]}.mp4"
    tmp.replace(dest)
    mf.sha256, mf.path, mf.status, mf.progress, mf.completed_at = digest, str(dest), "completed", 1.0, utcnow()
    session.flush()
    log.info("download complete", extra={"media_file_id": mf.id, "sha256": digest})
    return mf


def retry_failed(session: Session) -> int:
    n = 0
    for mf in session.scalars(select(MediaFile).where(MediaFile.status == "failed")):
        mf.status, mf.error = "pending", None
        enqueue_download(session, mf)
        n += 1
    return n


@register("download.media")
def _job_download(session: Session, payload: dict) -> dict:
    mf = session.get(MediaFile, payload["media_file_id"])
    if mf is None:
        raise PermanentJobError("media file record missing")
    if mf.status == "failed":
        mf.status = "pending"
    try:
        process_download(session, mf)
    except Exception as exc:
        # the job session rolls back; persist the failure state separately
        from app.database.db import session_scope
        session.rollback()  # release the write lock first (SQLite)
        with session_scope() as s2:
            rec = s2.get(MediaFile, payload["media_file_id"])
            if rec is not None:
                rec.status, rec.error, rec.attempts = "failed", f"{type(exc).__name__}: {exc}", rec.attempts + 1
        raise
    return {"status": mf.status, "path": mf.path}
