"""Emergency shutdown switch and the autopilot readiness gate.

The emergency stop halts ALL publishing (autopilot and manual) and can be
triggered three independent ways, any one of which is enough:
  1. env           AUTONOMOUS_EMERGENCY_STOP=true
  2. kill file     a file named STOP_PUBLISHING in the musicintel folder
  3. DB flag       dashboard button / POST /api/autopilot/emergency-stop
                   (also tripped automatically after repeated failures)
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BASE_DIR, get_settings
from app.core.logging import get_logger
from app.models.entities import PreflightRun, SystemFlag, utcnow

log = get_logger("publishing.safety")
KILL_FILE_NAME = "STOP_PUBLISHING"
FLAG_STOP = "emergency_stop"


def kill_file() -> Path:
    return BASE_DIR / KILL_FILE_NAME


def _flag(session: Session, key: str) -> SystemFlag | None:
    return session.get(SystemFlag, key)


def emergency_status(session: Session) -> dict[str, Any]:
    reasons = []
    if get_settings().autonomous_emergency_stop:
        reasons.append("AUTONOMOUS_EMERGENCY_STOP=true")
    if kill_file().exists():
        reasons.append(f"kill file present: {kill_file()}")
    flag = _flag(session, FLAG_STOP)
    if flag and flag.value:
        reasons.append(f"emergency stop: {flag.value} (since {flag.updated_at:%Y-%m-%d %H:%M} UTC)")
    return {"stopped": bool(reasons), "reasons": reasons}


def is_stopped(session: Session) -> bool:
    return emergency_status(session)["stopped"]


def trip(session: Session, reason: str) -> None:
    flag = _flag(session, FLAG_STOP) or SystemFlag(key=FLAG_STOP)
    flag.value, flag.updated_at = reason or "manual", utcnow()
    session.merge(flag)
    session.flush()
    log.error("EMERGENCY STOP", extra={"reason": reason})


def resume(session: Session) -> dict[str, Any]:
    """Clears the DB flag only; env var and kill file must be removed by a human."""
    flag = _flag(session, FLAG_STOP)
    if flag:
        flag.value, flag.updated_at = None, utcnow()
    session.flush()
    return emergency_status(session)


def latest_preflight(session: Session, kind: str = "full") -> PreflightRun | None:
    return session.scalar(select(PreflightRun).where(PreflightRun.kind == kind)
                          .order_by(PreflightRun.created_at.desc(), PreflightRun.id.desc()).limit(1))


def autopilot_gate(session: Session) -> dict[str, Any]:
    """Every condition that must hold before the autopilot may publish."""
    s = get_settings()
    blockers: list[str] = []
    if not s.autonomous_mode:
        blockers.append("AUTONOMOUS_MODE is false")
    em = emergency_status(session)
    blockers += em["reasons"]
    if not s.graph_enabled:
        blockers.append("Meta credentials missing (META_ACCESS_TOKEN / INSTAGRAM_BUSINESS_ACCOUNT_ID)")
    if not s.public_media_base_url:
        blockers.append("PUBLIC_MEDIA_BASE_URL not set (Instagram must be able to fetch the video)")
    pf = latest_preflight(session, "full")
    if pf is None:
        blockers.append("preflight never run")
    elif not pf.passed:
        failed = [c["name"] for c in pf.checks if not c["ok"]]
        blockers.append(f"last preflight failed: {', '.join(failed)}")
    elif utcnow() - pf.created_at > timedelta(hours=s.preflight_max_age_hours):
        blockers.append(f"preflight older than {s.preflight_max_age_hours}h")
    auth = latest_preflight(session, "auth")
    if auth is not None and pf is not None and auth.created_at >= pf.created_at and not auth.passed:
        blockers.append("authentication check failing (token expired/revoked or permissions removed)")
    return {"ready": not blockers, "blockers": blockers}
