# PROJECT_STATUS — MusicIntel

_Last updated: 2026-12-19 (autonomous mode added)_

## Current milestone
**Phases 1–6 + AUTONOMOUS_MODE (6 Reels/day) are implemented and tested offline (mocked APIs, real FFmpeg).**
Next milestone: **live credential verification → real test publish → enable autopilot**, then Phase 7 (cloud).

## Owner decisions (2026-12-19)
* PR #1: no merge/modify/close — monitored only. Autonomous-mode work is committed locally on the
  PR branch and **not pushed**, because pushing would change PR #1. It is waiting for the owner's choice of branch.
* @pb.status18 bio: keep as is. MusicIntel never reads or writes the bio.
* Publishing target: six Reels/day, fully autonomous after the verification gate passes.

## Completed modules
| Module | Status | Notes |
|---|---|---|
| Phase 1: foundation (config, JSON logs, DB, job queue, dashboard) | ✅ tested | SQLite/WAL; PostgreSQL via `DATABASE_URL` |
| A: Trend Discovery Bot / Viral Reel Discovery Agent (Apify) | ✅ **verified LIVE 2026-12-19** | batching ≤5, dedupe, snapshots, growth, outperformance, trends, daily report, top-50 dashboard |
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
| **AUTONOMOUS_MODE autopilot** | ✅ tested with mocked Meta API + real renders | 6 slots/day, auto selection, captions, render, scheduled publish |
| ├ Duplicate prevention | ✅ tested | file hash, footage+variant reuse window, caption reuse window, one rec per slot, daily cap |
| ├ Quota checks | ✅ tested | `content_publishing_limit` before every publish and in preflight |
| ├ Retry / error handling | ✅ tested | transient retry (5), per-slot isolation, missed-slot detection |
| ├ Authentication monitoring | ✅ tested | hourly token/permission/account check closes the gate on failure |
| ├ Emergency shutdown | ✅ tested | env var, kill file, dashboard/API/CLI, auto-trip after 3 failures; halts all publishing |
| ├ Pre-live verification gate | ✅ tested | credentials, token expiry, permissions, account, quota, media access, real test publish |
| └ Daily publishing + analytics report | ✅ tested | `reports/autopilot_report_DATE.md/.json` |

**Live Apify verification (2026-12-19):** token OK (Free plan, $5/month credits). One live Reel Trend Finder run
(`punjabisongs`, `sadsongs`, 10 Reels/tag, 5 top) succeeded: 1 digest + 5 reel rows, and every expected field was present.
It ran through the real code path into the DB and report (≈ $0.25). The live data led to two fixes:
- tiny accounts dominated the ranking (9 followers / 9k views = 1021×): the score now uses `max(followers, 1000)`,
  while the true ratio is still stored and shown;
- the actor's `"no caption hook"` label is no longer treated as a hook.
The Free plan caps runs at 2 hashtags / 10 Reels per tag / 5 top Reels, so all 10 keywords and 6 posts/day of research
need a paid plan or a rotation of 2 keywords per run.

Meta Graph client now sends the token in the `Authorization` header (never in URLs), so it can be held by the
session's secrets proxy (`META_ACCESS_TOKEN=proxy-injected`). Token expiry cannot be read in that mode.

Tests: `python -m pytest` → **71 passed** (2026-12-19, Linux, Python 3.13, FFmpeg present):
the original 53 are unchanged and still pass, plus 15 new autopilot tests.

## API requirements (to unlock live features)
* `APIFY_TOKEN`: discovery and competitor refresh (≈ $0.87/day at default settings).
* `META_ACCESS_TOKEN` + `INSTAGRAM_BUSINESS_ACCOUNT_ID`: permissions `instagram_basic`,
  `instagram_manage_insights`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`.
* `PUBLIC_MEDIA_BASE_URL`: public HTTPS host for approved videos (the Graph API fetches videos by URL).
* `ANTHROPIC_API_KEY`: Claude captions (template fallback otherwise).
* Autopilot additionally needs: `AUTONOMOUS_MODE=true`, a passing `python main.py preflight`, and one
  real test publish. Meta permissions: `instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`,
  `pages_show_list`, `pages_read_engagement`. Use a **long-lived** token; the monitor flags it 3 days before expiry.
* **Source footage**: 6 Reels/day × 3 variants with a 14-day reuse window needs about 28 distinct own/authorised clips
  per 14 days (≈ 2 new clips a day). With less footage, slots are skipped rather than reposting duplicates.

## Known issues / risks
* @pb.status18 bio: left unchanged per the owner's decision. Earlier note kept for the record: the line
  「こちらはディズニー公式」 claims to be Disney's official account. Any Instagram enforcement on the account
  would stop publishing, and the auth monitor would close the autopilot gate.
* The input field names for the competitor collector (`apify~instagram-scraper`) come from that actor's
  public schema and have not been checked against a live run. Adjust them in `config/competitor_collector.json` if needed.
* The trend finder's `hookPattern`/`format` are the actor's own labels. Our classifier fills them in when they are missing.
* Insight metric names change between Graph versions. Unsupported metrics are dropped and listed in `_unavailable`.
* The beat detector is a lightweight spectral-flux onset detector. It is good for cut points, but it is not a full tempo tracker.

## Blockers (autopilot cannot go live yet)
1. Meta user access token not yet saved (the secure-form request was interrupted), and `INSTAGRAM_BUSINESS_ACCOUNT_ID`
   is unknown. Once the token is saved, `/me/accounts` discovery finds the ID automatically.
2. No public HTTPS media host (`PUBLIC_MEDIA_BASE_URL`): Instagram cannot fetch videos.
3. No real test publish yet (needs 1 + 2).
4. No own/authorised source footage in `downloads/own_profile` yet (run `sync-profile` or import clips).

## Outstanding tasks
1. Live smoke test of each integration with real credentials (one Apify run, one profile sync, one Claude draft).
2. Run `python main.py preflight` → `test-publish --confirm` → re-run preflight → `AUTONOMOUS_MODE=true`.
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
