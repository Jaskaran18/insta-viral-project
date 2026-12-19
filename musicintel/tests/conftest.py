import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Never let a developer's real .env/credentials leak into tests.
for var in ("APIFY_TOKEN", "META_ACCESS_TOKEN", "INSTAGRAM_BUSINESS_ACCOUNT_ID", "ANTHROPIC_API_KEY",
            "PUBLIC_MEDIA_BASE_URL", "ALLOW_THIRD_PARTY_DOWNLOADS", "SCHEDULER_ENABLED"):
    os.environ[var] = ""


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("DOWNLOADS_DIR", str(tmp_path / "downloads"))
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("LOG_JSON", "false")
    from app.core import config
    config.reset_settings_cache()
    from app.database import db
    db.configure(config.get_settings().database_url)
    import app.orchestrator  # noqa: F401  (register job handlers)
    db.init_db()
    yield tmp_path
    config.reset_settings_cache()


@pytest.fixture
def session():
    from app.database.db import SessionLocal
    s = SessionLocal()
    try:
        yield s
        s.commit()
    finally:
        s.close()


@pytest.fixture
def settings_override(monkeypatch):
    """Set env vars and refresh the cached settings."""
    from app.core import config

    def apply(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        config.reset_settings_cache()
        return config.get_settings()
    return apply


def trend_row(shortcode, creator, plays, followers, likes=None, comments=None, track=None, caption="",
              tag="punjabisongs", **extra):
    """An item shaped like the Reel Trend Finder's documented 'reel' row."""
    row = {"type": "reel", "url": f"https://www.instagram.com/reel/{shortcode}/", "creator": creator, "plays": plays,
           "followers": followers, "likes": likes, "comments": comments, "track": track, "caption": caption,
           "tag": tag, "postedAt": "2026-12-15T10:00:00.000Z", "isOriginalAudio": False, "hookPattern": None}
    row.update(extra)
    return row
