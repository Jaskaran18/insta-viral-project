"""Central configuration.

All secrets come from environment variables (or a local ``.env`` file that is
never committed). Non-secret tunables live in ``config/*.json`` files.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parents[2]  # .../musicintel
CONFIG_DIR = BASE_DIR / "config"


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (no extra dependency). Existing env vars win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    try:
        return int(val) if val not in (None, "") else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    val = os.environ.get(name)
    try:
        return float(val) if val not in (None, "") else default
    except ValueError:
        return default


class Settings(BaseModel):
    # General
    env: str = "development"
    base_dir: Path = BASE_DIR
    database_url: str = Field(default_factory=lambda: f"sqlite:///{(BASE_DIR / 'musicintel.db').as_posix()}")
    downloads_dir: Path = BASE_DIR / "downloads"
    reports_dir: Path = BASE_DIR / "reports"
    log_level: str = "INFO"
    log_json: bool = True

    # Artist account
    artist_username: str = "harman.preet_k"
    page_username: str | None = "pb.status18"  # our music-discovery distribution page (publishing target)

    # Meta / Instagram Graph API (own Professional account only)
    meta_access_token: str | None = None
    instagram_business_account_id: str | None = None
    graph_api_version: str = "v21.0"
    # "facebook" = Instagram API with Facebook Login (graph.facebook.com, token "EAA…", Page link needed)
    # "instagram" = Instagram API with Instagram Login (graph.instagram.com, token "IG…", no Page needed)
    meta_login_type: str = "facebook"
    graph_rate_limit_per_hour: int = 180

    # Claude
    anthropic_api_key: str | None = None
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "medium"

    # Apify
    apify_token: str | None = None
    apify_actor_id: str = "samsocial~instagram-reel-trend-finder"
    apify_max_reels_per_tag: int = 15
    apify_top_reels: int = 10
    apify_days_back: int = 7
    apify_lookup_followers: bool = True
    apify_source: str = "recent"
    apify_max_subactor_spend_usd: float = 1.0
    apify_watchlist_name: str = "musicintel"
    apify_run_timeout_secs: int = 900

    # Scheduling
    scheduler_enabled: bool = False
    discovery_cron: str = "0 6 * * *"  # daily 06:00 local
    profile_sync_cron: str = "0 */6 * * *"
    competitor_refresh_cron: str = "30 6 * * *"
    publishing_poll_seconds: int = 60
    worker_poll_seconds: float = 2.0

    # Safety switches
    require_manual_approval: bool = True
    allow_third_party_downloads: bool = False
    public_media_base_url: str | None = None  # e.g. https://media.example.com (serves downloads/approved)

    # Autonomous publishing (autopilot). Off by default; also requires a passed preflight.
    autonomous_mode: bool = False
    autonomous_daily_reels: int = 6
    autonomous_slots: list[str] = ["09:30", "12:30", "15:00", "18:00", "20:30", "22:30"]
    autonomous_timezone: str = "Asia/Kolkata"
    autonomous_prepare_lead_minutes: int = 120
    autonomous_max_duration: float = 30.0
    autonomous_source_reuse_days: int = 14
    autonomous_caption_reuse_days: int = 30
    autonomous_max_consecutive_failures: int = 3
    autonomous_tick_seconds: int = 300
    autonomous_report_time: str = "23:45"
    autonomous_emergency_stop: bool = False
    preflight_max_age_hours: int = 24
    auth_check_interval_minutes: int = 60

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def claude_enabled(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def apify_enabled(self) -> bool:
        return bool(self.apify_token)

    @property
    def graph_enabled(self) -> bool:
        if self.meta_login_type == "instagram":  # account id resolves from the token ("me")
            return bool(self.meta_access_token)
        return bool(self.meta_access_token and self.instagram_business_account_id)

    @property
    def graph_host(self) -> str:
        return "graph.instagram.com" if self.meta_login_type == "instagram" else "graph.facebook.com"


def load_settings() -> Settings:
    _load_dotenv(BASE_DIR / ".env")
    env = os.environ
    data: dict[str, Any] = {
        "env": env.get("MUSICINTEL_ENV", "development"),
        "log_level": env.get("LOG_LEVEL", "INFO"),
        "log_json": _env_bool("LOG_JSON", True),
        "artist_username": env.get("ARTIST_USERNAME", "harman.preet_k").lstrip("@"),
        "page_username": (env.get("PAGE_USERNAME", "pb.status18").lstrip("@") or None),
        "meta_access_token": env.get("META_ACCESS_TOKEN") or None,
        "instagram_business_account_id": env.get("INSTAGRAM_BUSINESS_ACCOUNT_ID") or None,
        "graph_api_version": env.get("GRAPH_API_VERSION", "v21.0"),
        "meta_login_type": (env.get("META_LOGIN_TYPE") or "facebook").strip().lower(),
        "graph_rate_limit_per_hour": _env_int("GRAPH_RATE_LIMIT_PER_HOUR", 180),
        "anthropic_api_key": env.get("ANTHROPIC_API_KEY") or None,
        "claude_model": env.get("CLAUDE_MODEL", "claude-opus-5-5"),
        "claude_effort": env.get("CLAUDE_EFFORT", "medium"),
        "apify_token": env.get("APIFY_TOKEN") or None,
        "apify_actor_id": env.get("APIFY_ACTOR_ID", "samsocial~instagram-reel-trend-finder"),
        "apify_max_reels_per_tag": _env_int("APIFY_MAX_REELS_PER_TAG", 15),
        "apify_top_reels": _env_int("APIFY_TOP_REELS", 10),
        "apify_days_back": _env_int("APIFY_DAYS_BACK", 7),
        "apify_lookup_followers": _env_bool("APIFY_LOOKUP_FOLLOWERS", True),
        "apify_source": env.get("APIFY_SOURCE", "recent"),
        "apify_max_subactor_spend_usd": _env_float("APIFY_MAX_SUBACTOR_SPEND_USD", 1.0),
        "apify_watchlist_name": env.get("APIFY_WATCHLIST_NAME", "musicintel"),
        "apify_run_timeout_secs": _env_int("APIFY_RUN_TIMEOUT_SECS", 900),
        "scheduler_enabled": _env_bool("SCHEDULER_ENABLED", False),
        "discovery_cron": env.get("DISCOVERY_CRON", "0 6 * * *"),
        "profile_sync_cron": env.get("PROFILE_SYNC_CRON", "0 */6 * * *"),
        "competitor_refresh_cron": env.get("COMPETITOR_REFRESH_CRON", "30 6 * * *"),
        "publishing_poll_seconds": _env_int("PUBLISHING_POLL_SECONDS", 60),
        "require_manual_approval": _env_bool("REQUIRE_MANUAL_APPROVAL", True),
        "allow_third_party_downloads": _env_bool("ALLOW_THIRD_PARTY_DOWNLOADS", False),
        "public_media_base_url": (env.get("PUBLIC_MEDIA_BASE_URL") or "").rstrip("/") or None,
        "autonomous_mode": _env_bool("AUTONOMOUS_MODE", False),
        "autonomous_daily_reels": _env_int("AUTONOMOUS_DAILY_REELS", 6),
        "autonomous_timezone": env.get("AUTONOMOUS_TIMEZONE", "Asia/Kolkata"),
        "autonomous_prepare_lead_minutes": _env_int("AUTONOMOUS_PREPARE_LEAD_MINUTES", 120),
        "autonomous_max_duration": _env_float("AUTONOMOUS_MAX_DURATION", 30.0),
        "autonomous_source_reuse_days": _env_int("AUTONOMOUS_SOURCE_REUSE_DAYS", 14),
        "autonomous_caption_reuse_days": _env_int("AUTONOMOUS_CAPTION_REUSE_DAYS", 30),
        "autonomous_max_consecutive_failures": _env_int("AUTONOMOUS_MAX_CONSECUTIVE_FAILURES", 3),
        "autonomous_tick_seconds": _env_int("AUTONOMOUS_TICK_SECONDS", 300),
        "autonomous_report_time": env.get("AUTONOMOUS_REPORT_TIME", "23:45"),
        "autonomous_emergency_stop": _env_bool("AUTONOMOUS_EMERGENCY_STOP", False),
        "preflight_max_age_hours": _env_int("PREFLIGHT_MAX_AGE_HOURS", 24),
        "auth_check_interval_minutes": _env_int("AUTH_CHECK_INTERVAL_MINUTES", 60),
    }
    if env.get("AUTONOMOUS_SLOTS"):
        data["autonomous_slots"] = [x.strip() for x in env["AUTONOMOUS_SLOTS"].split(",") if x.strip()]
    if env.get("DATABASE_URL"):
        data["database_url"] = env["DATABASE_URL"]
    if env.get("DOWNLOADS_DIR"):
        data["downloads_dir"] = Path(env["DOWNLOADS_DIR"])
    if env.get("REPORTS_DIR"):
        data["reports_dir"] = Path(env["REPORTS_DIR"])
    return Settings(**data)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()


@lru_cache(maxsize=None)
def load_json_config(name: str) -> dict[str, Any]:
    """Load a JSON file from ``config/`` (e.g. ``segments``)."""
    path = CONFIG_DIR / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))
