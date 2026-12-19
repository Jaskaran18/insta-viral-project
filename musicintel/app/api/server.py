"""FastAPI application factory."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.config import BASE_DIR, get_settings
from app.core.logging import configure_logging, get_logger
from app.database.db import init_db

log = get_logger("server")


def create_app(start_background: bool = True) -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    for sub in ("hindi", "punjabi", "romantic", "viral", "own_profile", "processed", "approved", "metadata"):
        (settings.downloads_dir / sub).mkdir(parents=True, exist_ok=True)
    settings.reports_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db()
        orch = None
        if start_background:
            from app.orchestrator import Orchestrator
            orch = Orchestrator()
            orch.start()
        app.state.orchestrator = orch
        log.info("musicintel started", extra={"artist": settings.artist_username})
        yield
        if orch:
            orch.stop()

    import app.orchestrator  # noqa: F401  (register job handlers)
    from app.api.dashboard import router as dashboard_router
    from app.api.routes import router as api_router

    application = FastAPI(title="MusicIntel", version="0.3.0", lifespan=lifespan)
    application.include_router(api_router)
    application.include_router(dashboard_router)
    application.mount("/static", StaticFiles(directory=str(BASE_DIR / "dashboard" / "static")), name="static")
    # Only APPROVED renders are served (Graph API needs a public URL to fetch the video).
    application.mount("/media", StaticFiles(directory=str(settings.downloads_dir / "approved")), name="media")
    return application
