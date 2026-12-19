# PROJECT_STATUS — MusicIntel

_Last updated: 2026-12-19_

## Current milestone
**Phases 1–6 are implemented and tested offline (mocked APIs, real FFmpeg).**
Next milestone: **live credential verification**, then Phase 7 (cloud deployment).

## Completed modules
| Module | Status | Notes |
|---|---|---|
| Phase 1: foundation (config, JSON logs, DB, job queue, dashboard) | ✅ tested | SQLite/WAL; PostgreSQL via `DATABASE_URL` |
| A: Trend Discovery Bot / Viral Reel Discovery Agent (Apify) | ✅ tested with mocks | batching ≤5, dedupe, snapshots, growth, outperformance, trends, daily report, top-50 dashboard |
| Competitor Intelligence (3 permanent reference profiles) | ✅ tested | Apify collector **unverified live**; manual JSON import works |
| Audience Intelligence + scoring | ✅ tested | content-interest clusters only, no demographics |
| Content Recommendation Engine (7 required fields + edit variant) | ✅ tested | rule-based; Claude refines via the Caption Bot |
| B: Media Downloader | ✅ tested | own media + authorised sources only; SHA-256, dedupe, progress, retry |
| C: Profile Monitoring | ✅ tested with mocked Graph API | |
| D: Video Editing Engine (A/B/C) | ✅ tested with real FFmpeg | 1080×1920 H.264/AAC +faststart |
| E: Claude content generation | ✅ tested with a fake client | **live call not yet made** |
| F: Publishing (approval-gated) | ✅ tested with mocked Graph API | **live publish not yet made** |
| G: Analytics (variant comparison, benchmark) | ✅ tested | |
| H: Account intelligence + experimental bot-traffic research | ✅ tested | experimental module isolated, read-only |
| Orchestrator + scheduler | ✅ tested (worker, E2E pipeline) | APScheduler cron, off by default |

Tests: `python -m pytest` → **53 passed** (2026-12-19, Linux, Python 3.13, FFmpeg present).

## API requirements (to unlock live features)
* `APIFY_TOKEN`: discovery and competitor refresh (≈ $0.87/day at default settings).
* `META_ACCESS_TOKEN` + `INSTAGRAM_BUSINESS_ACCOUNT_ID`: permissions `instagram_basic`,
  `instagram_manage_insights`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`.
* `PUBLIC_MEDIA_BASE_URL`: public HTTPS host for approved videos (the Graph API fetches videos by URL).
* `ANTHROPIC_API_KEY`: Claude captions (template fallback otherwise).

## Known issues / risks
* **@pb.status18 bio claims "こちらはディズニー公式" ("this is Disney's official account").** This is
  impersonation and must be removed before connecting the account or publishing.
* The input field names for the competitor collector (`apify~instagram-scraper`) come from that actor's
  public schema and have not been checked against a live run. Adjust them in `config/competitor_collector.json` if needed.
* The trend finder's `hookPattern`/`format` are the actor's own labels. Our classifier fills them in when they are missing.
* Insight metric names change between Graph versions. Unsupported metrics are dropped and listed in `_unavailable`.
* The beat detector is a lightweight spectral-flux onset detector. It is good for cut points, but it is not a full tempo tracker.

## Outstanding tasks
1. Live smoke test of each integration with real credentials (one Apify run, one profile sync, one Claude draft).
2. First real publish to @pb.status18 after the bio fix, with manual approval.
3. Store `media_files` / renders in object storage for cloud deployment (Phase 7).
4. Auth for the dashboard before exposing it beyond localhost (currently no login; bind to 127.0.0.1).
5. Alembic migrations once the schema stabilises (currently `create_all`).
6. Optional: let Claude rewrite recommendation hooks in bulk; use comment data in the experimental module.

## Next implementation steps
1. Add keys to `.env` → `python main.py status` → `python main.py discover` → review `reports/`.
2. `python main.py competitors` (or import JSON) → check the Competitors page.
3. `python main.py sync-profile` → own Reels are downloaded to `downloads/own_profile/`.
4. Studio: render A/B/C from own footage → queue → approve → `publish.due`.
5. Phase 7: Dockerfile, Postgres, object storage, dashboard auth, `SCHEDULER_ENABLED=true`.
