"""Run one discovery cycle + pipeline from an OS scheduler (Task Scheduler / cron)
instead of the in-app scheduler:  python scripts/run_daily.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.jobs import drain, enqueue  # noqa: E402
from app.database.db import init_db, session_scope  # noqa: E402
import app.orchestrator  # noqa: E402,F401

init_db()
with session_scope() as s:
    enqueue(s, "discovery.run", {}, dedupe_key="daily:discovery")
    enqueue(s, "competitors.refresh", {}, dedupe_key="daily:competitors")
print("jobs processed:", drain(500))
