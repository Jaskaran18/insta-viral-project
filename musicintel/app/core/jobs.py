"""Database-backed job queue.

* Restart-safe: jobs live in the DB. On startup, jobs left in ``running``
  (process crashed mid-job) are returned to ``pending``.
* Retries with exponential backoff up to ``max_attempts``.
* ``dedupe_key`` prevents enqueuing the same pending/running work twice.
* Every bot registers its handlers; each handler can be invoked directly,
  so bots stay independently testable.
"""
from __future__ import annotations

import threading
import traceback
from datetime import timedelta
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.database.db import session_scope
from app.models.entities import Job, utcnow

log = get_logger("jobs")

Handler = Callable[[Session, dict[str, Any]], dict[str, Any] | None]
_HANDLERS: dict[str, Handler] = {}


class PermanentJobError(Exception):
    """Raise from a handler to fail a job without further retries."""


def register(job_type: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        _HANDLERS[job_type] = fn
        return fn
    return deco


def handlers() -> dict[str, Handler]:
    return dict(_HANDLERS)


def enqueue(session: Session, job_type: str, payload: dict[str, Any] | None = None, *,
            dedupe_key: str | None = None, max_attempts: int = 3, delay_seconds: float = 0) -> Job:
    if dedupe_key:
        existing = session.scalar(select(Job).where(
            Job.dedupe_key == dedupe_key, Job.status.in_(("pending", "running"))))
        if existing:
            return existing
    job = Job(type=job_type, payload=payload or {}, dedupe_key=dedupe_key, max_attempts=max_attempts,
              run_after=utcnow() + timedelta(seconds=delay_seconds))
    session.add(job)
    session.flush()
    log.info("job enqueued", extra={"job_id": job.id, "job_type": job_type})
    return job


def recover_stale_jobs() -> int:
    with session_scope() as s:
        res = s.execute(update(Job).where(Job.status == "running").values(status="pending"))
        return res.rowcount or 0


def _claim_next(session: Session) -> Job | None:
    job = session.scalar(select(Job).where(Job.status == "pending", Job.run_after <= utcnow())
                         .order_by(Job.run_after, Job.id).limit(1))
    if job is None:
        return None
    # optimistic claim (safe across processes)
    res = session.execute(update(Job).where(Job.id == job.id, Job.status == "pending")
                          .values(status="running", started_at=utcnow(), attempts=Job.attempts + 1))
    if not res.rowcount:
        return None
    session.flush()
    session.refresh(job)
    return job


def run_next_job() -> Job | None:
    """Claim and execute one job. Returns the job (or None if queue empty)."""
    with session_scope() as s:
        job = _claim_next(s)
        if job is None:
            return None
        job_id, job_type, payload = job.id, job.type, dict(job.payload or {})

    handler = _HANDLERS.get(job_type)
    result: dict[str, Any] | None = None
    error: Exception | None = None
    tb = ""
    if handler is not None:
        try:
            with session_scope() as work:
                result = handler(work, payload)
        except Exception as exc:  # noqa: BLE001
            error, tb = exc, traceback.format_exc(limit=5)

    with session_scope() as s:
        job = s.get(Job, job_id)
        assert job is not None
        if handler is None:
            job.status, job.last_error, job.finished_at = "failed", f"no handler for {job_type}", utcnow()
            return job
        if error is None:
            job.status, job.result, job.finished_at, job.last_error = "done", result or {}, utcnow(), None
            log.info("job done", extra={"job_id": job_id, "job_type": job_type})
        else:
            exc = error
            job.last_error = f"{type(exc).__name__}: {exc}\n{tb}"
            if isinstance(exc, PermanentJobError) or job.attempts >= job.max_attempts:
                job.status, job.finished_at = "failed", utcnow()
                log.error("job failed", extra={"job_id": job_id, "job_type": job_type, "error": str(exc)})
            else:
                job.status = "pending"
                job.run_after = utcnow() + timedelta(seconds=min(3600, 30 * 2 ** (job.attempts - 1)))
                log.warning("job retry scheduled", extra={"job_id": job_id, "job_type": job_type, "error": str(exc)})
        return job


def drain(max_jobs: int = 100) -> int:
    """Run jobs until the queue has nothing ready (used by CLI & tests)."""
    n = 0
    while n < max_jobs and run_next_job() is not None:
        n += 1
    return n


class Worker:
    """Background thread that polls the queue."""

    def __init__(self, poll_seconds: float = 2.0) -> None:
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        recovered = recover_stale_jobs()
        if recovered:
            log.warning("recovered stale jobs", extra={"count": recovered})
        self._thread = threading.Thread(target=self._loop, name="musicintel-worker", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if run_next_job() is None:
                    self._stop.wait(self.poll_seconds)
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                self._stop.wait(self.poll_seconds)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
