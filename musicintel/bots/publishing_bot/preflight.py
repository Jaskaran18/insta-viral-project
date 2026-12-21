"""Pre-live verification and authentication monitoring.

Full preflight (must pass before the autopilot publishes anything):
  1. credentials configured
  2. access token valid and not about to expire        (GET /debug_token, GET /me)
  3. required permissions granted                      (GET /me/permissions)
  4. Instagram account reachable and is PAGE_USERNAME   (GET /{ig-user-id})
  5. publishing quota endpoint reachable, quota left   (GET /{ig-user-id}/content_publishing_limit)
  6. media accessibility: a probe MP4 placed in downloads/approved is
     reachable over public HTTPS at PUBLIC_MEDIA_BASE_URL
  7. a successful test publish: a Reel published through this system and
     confirmed via GET /{ig-media-id}

Instagram has no draft/sandbox publishing, so check 7 is a REAL post. It is
made only when a person runs ``test_publish`` (dashboard/API/CLI).

Auth monitoring re-runs checks 2–4 on a schedule; failure pauses autopilot.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.entities import PreflightRun, PublishJob, utcnow
from app.services.instagram_graph import GraphError, InstagramGraphClient

log = get_logger("publishing.preflight")
REQUIRED_PERMISSIONS = ["instagram_basic", "instagram_content_publish", "instagram_manage_insights",
                        "pages_show_list", "pages_read_engagement"]
PROBE_NAME = "_preflight_probe.mp4"
MIN_TOKEN_DAYS = 3


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _auth_checks(client: InstagramGraphClient) -> tuple[list[dict[str, Any]], datetime | None]:
    s = get_settings()
    checks: list[dict[str, Any]] = []
    expires: datetime | None = None
    try:
        info = client.debug_token()
        valid = bool(info.get("is_valid"))
        exp = info.get("expires_at") or info.get("data_access_expires_at")
        if exp:
            expires = datetime.fromtimestamp(int(exp), tz=timezone.utc).replace(tzinfo=None)
        soon = expires is not None and expires - utcnow() < timedelta(days=MIN_TOKEN_DAYS)
        detail = "valid" if valid else "token invalid"
        if info.get("_injected"):
            detail += " (token held by secrets proxy; expiry not readable — use a long-lived token and renew within 60 days)"
        if expires:
            detail += f", expires {expires:%Y-%m-%d}"
        checks.append(_check("token_valid", valid and not soon,
                             detail + (" — renew now (expires in < 3 days)" if soon else "")))
    except GraphError as exc:
        checks.append(_check("token_valid", False, f"debug_token failed: {exc}"))
    if getattr(client, "instagram_login", False):
        # graph.instagram.com has no /me/permissions: prove each scope with a harmless read
        probes = [("instagram_business_basic", client.get_profile),
                  ("instagram_business_content_publish", client.publishing_limit),
                  ("instagram_business_manage_insights", lambda: client._call(
                      "GET", f"/{client.ig_user_id}/insights", {"metric": "reach", "period": "day", "metric_type": "total_value"}))]
        missing = []
        for scope, probe in probes:
            try:
                probe()
            except GraphError as exc:
                missing.append(scope if exc.status in (400, 403) or exc.code in (10, 200) else f"{scope} ({exc})")
        checks.append(_check("permissions", not missing, "all scopes usable" if not missing else f"missing: {', '.join(missing)}"))
    else:
        try:
            perms = client.get_permissions()
            missing = [p for p in REQUIRED_PERMISSIONS if perms.get(p) != "granted"]
            checks.append(_check("permissions", not missing,
                                 "all granted" if not missing else f"missing: {', '.join(missing)}"))
        except GraphError as exc:
            checks.append(_check("permissions", False, f"cannot read permissions: {exc}"))
    try:
        prof = client.get_profile()
        expected = (s.page_username or "").lower()
        actual = (prof.get("username") or "").lower()
        ok = bool(actual) and (not expected or actual == expected)
        checks.append(_check("account", ok, f"@{actual}" + ("" if ok else f" (expected @{expected})")))
    except GraphError as exc:
        checks.append(_check("account", False, f"profile unreachable: {exc}"))
    return checks, expires


def _quota_check(client: InstagramGraphClient) -> dict[str, Any]:
    try:
        data = (client.publishing_limit().get("data") or [{}])[0]
        usage, total = data.get("quota_usage"), (data.get("config") or {}).get("quota_total")
        ok = usage is None or total is None or usage < total
        return _check("publishing_quota", ok, f"used {usage} of {total} in last 24h")
    except GraphError as exc:
        return _check("publishing_quota", False, f"quota endpoint failed: {exc}")


def ensure_probe_file() -> str:
    """Create a 1-second 1080x1920 MP4 in downloads/approved for the access test."""
    from bots.editing_bot import media_tools as mt
    approved = get_settings().downloads_dir / "approved"
    approved.mkdir(parents=True, exist_ok=True)
    probe = approved / PROBE_NAME
    if not probe.exists():
        mt.run_ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=1:r=30", "-f", "lavfi", "-i",
                       "anullsrc=channel_layout=stereo:sample_rate=48000", "-t", "1", "-c:v", "libx264",
                       "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(probe)])
    return probe.name


def media_access_check(transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    base = get_settings().public_media_base_url
    if not base:
        return _check("media_access", False, "PUBLIC_MEDIA_BASE_URL not set")
    if not base.startswith("https://"):
        return _check("media_access", False, "PUBLIC_MEDIA_BASE_URL must be https://")
    try:
        name = ensure_probe_file()
    except Exception as exc:  # noqa: BLE001
        return _check("media_access", False, f"could not create probe video: {exc}")
    url = f"{base}/{name}"
    try:
        with httpx.Client(timeout=20, follow_redirects=True, transport=transport) as c:
            r = c.head(url)
            if r.status_code == 405:
                r = c.get(url, headers={"Range": "bytes=0-1023"})
        ctype = r.headers.get("content-type", "")
        ok = r.status_code in (200, 206) and ("video" in ctype or "octet-stream" in ctype)
        return _check("media_access", ok, f"{url} -> HTTP {r.status_code} {ctype}")
    except httpx.HTTPError as exc:
        return _check("media_access", False, f"{url} unreachable: {exc}")


def _test_publish_check(session: Session, client: InstagramGraphClient) -> dict[str, Any]:
    job = session.scalar(select(PublishJob).where(PublishJob.status == "published", PublishJob.ig_media_id.is_not(None))
                         .order_by(PublishJob.published_at.desc()).limit(1))
    if job is None:
        return _check("test_publish", False, "no Reel published through MusicIntel yet — run a test publish")
    try:
        media = client.get_media(job.ig_media_id)
        return _check("test_publish", media.get("id") == job.ig_media_id,
                      f"publish job #{job.id} -> media {job.ig_media_id} {media.get('permalink') or ''}".strip())
    except GraphError as exc:
        return _check("test_publish", False, f"published media {job.ig_media_id} not retrievable: {exc}")


def run_preflight(session: Session, client: InstagramGraphClient | None = None, *,
                  media_transport: httpx.BaseTransport | None = None) -> PreflightRun:
    s = get_settings()
    checks = [_check("credentials", s.graph_enabled, "configured" if s.graph_enabled else
                     "set META_ACCESS_TOKEN and INSTAGRAM_BUSINESS_ACCOUNT_ID")]
    expires = None
    if s.graph_enabled:
        own = client is None
        client = client or InstagramGraphClient()
        try:
            auth, expires = _auth_checks(client)
            checks += auth
            checks.append(_quota_check(client))
            checks.append(media_access_check(media_transport))
            checks.append(_test_publish_check(session, client))
        finally:
            if own:
                client.close()
    run = PreflightRun(kind="full", passed=all(c["ok"] for c in checks), checks=checks, token_expires_at=expires)
    session.add(run)
    session.flush()
    log.info("preflight", extra={"passed": run.passed, "failed": [c["name"] for c in checks if not c["ok"]]})
    return run


def run_auth_check(session: Session, client: InstagramGraphClient | None = None) -> PreflightRun:
    s = get_settings()
    if not s.graph_enabled:
        checks, expires = [_check("credentials", False, "not configured")], None
    else:
        own = client is None
        client = client or InstagramGraphClient()
        try:
            checks, expires = _auth_checks(client)
        finally:
            if own:
                client.close()
    run = PreflightRun(kind="auth", passed=all(c["ok"] for c in checks), checks=checks, token_expires_at=expires)
    session.add(run)
    session.flush()
    if not run.passed:
        log.error("auth check failed", extra={"checks": checks})
    return run


def test_publish(session: Session, edited_video_id: int, client: InstagramGraphClient | None = None, *,
                 video_public_url: str | None = None, caption: str | None = None,
                 approved_by: str = "test-publish") -> PublishJob:
    """REAL publish of one rendered Reel, explicitly requested by a person.
    Bypasses the autopilot gate (that is the point) but not the emergency stop."""
    from bots.publishing_bot import publisher
    from bots.publishing_bot.safety import is_stopped
    if is_stopped(session):
        raise publisher.PublishError("emergency stop is active")
    job = publisher.create_job(session, edited_video_id, video_public_url=video_public_url, caption=caption)
    if job.status == "pending_approval":
        publisher.approve(session, job, approved_by=approved_by)
    own = client is None
    client = client or InstagramGraphClient()
    try:
        publisher.publish_job(session, job, client)
    finally:
        if own:
            client.close()
    return job
