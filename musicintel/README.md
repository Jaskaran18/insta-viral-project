# MusicIntel — Music Discovery & Instagram Distribution System

Modular Python platform that discovers trending Hindi / Punjabi / Haryanvi music Reels, researches
reference accounts, recommends original content for the artist **@harman.preet_k**, edits videos into
three Reel styles, writes captions with Claude, and publishes approved Reels through the official
Instagram API to the distribution page (**@pb.status18** by default).

> **Ground rules built into the code**
> * Metrics that aren't publicly available are stored as `NULL` and shown as `n/a`. They are never invented or set to 0.
> * Raw views never count as virality on their own. Scores use views relative to followers, the creator's own baseline, engagement relative to views, and growth between snapshots.
> * Third-party videos are **never downloaded or scraped**. Only their URLs and research metadata are stored.
> * Downloads come only from our own account (Graph API) or from authorised sources with a stored authorization note.
> * Nothing is published without manual approval (`REQUIRE_MANUAL_APPROVAL=true`), unless
>   `AUTONOMOUS_MODE` is on **and** the pre-live verification has passed (see Autonomous publishing).
> * Audience segments are content-interest clusters. The system makes no claims about who follows any account.
> * The bot-traffic research module is experimental, read-only and isolated from production.

## Quick start

```bash
cd musicintel
# Windows:  powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
# macOS/Linux:
./scripts/setup.sh                 # venv, deps, .env, DB, tests
python main.py serve               # http://127.0.0.1:8000
```

Requirements: **Python 3.12+** and **FFmpeg** (`winget install Gyan.FFmpeg`, `brew install ffmpeg`,
`apt install ffmpeg`). Everything runs without any API keys: each integration lights up when its
credentials are added to `.env`.

### CLI

| Command | What it does |
|---|---|
| `python main.py serve` | Dashboard + REST API + background worker (+ scheduler if `SCHEDULER_ENABLED=true`) |
| `python main.py discover` | One viral-discovery run (Apify) → DB + daily report in `reports/` |
| `python main.py import-reels file.json` | Import Reel items (any Apify Instagram dataset or manual JSON) |
| `python main.py competitors` | Refresh the competitor profiles and posts |
| `python main.py sync-profile` | Sync own account media, insights and follower snapshots |
| `python main.py render video.mp4 --lyrics lyrics.txt --audio song.mp3` | Render variants A/B/C |
| `python main.py worker` | Process queued jobs until the queue is empty |
| `python scripts/run_daily.py` | Daily cycle for an OS scheduler (Windows Task Scheduler/cron) |

## Architecture

```
musicintel/
  app/
    core/        config (env + config/*.json), JSON logging, rate limiter, DB job queue
    database/    SQLAlchemy engine/session (SQLite default, PostgreSQL-compatible)
    models/      ORM entities + Pydantic schemas
    services/    apify_client, instagram_graph, claude_client, text_utils
    api/         REST routes, dashboard pages, app factory
    orchestrator.py   job handlers wiring + scheduler
  bots/
    trend_bot/       Viral Reel Discovery Agent: store, scoring, trends, report
    research_bot/    competitors, audience intelligence, recommendations, experimental/bot_traffic
    download_bot/    authorised downloader (hash, dedupe, progress, retry)
    profile_bot/     own-account monitor
    content_bot/     Claude caption bot + Hindi/Punjabi/Haryanvi strategies
    editing_bot/     FFmpeg + OpenCV engine (variants A/B/C)
    publishing_bot/  approval-gated Instagram publishing
    analytics_bot/   variant comparison, account summary, competitor benchmark
  dashboard/  templates + static          config/   segments, discovery, competitors, scoring
  downloads/  hindi punjabi romantic viral own_profile processed approved metadata
  reports/    daily trend reports (.md + .json)       tests/   pytest suite
```

**Pipeline** (each step is a separate, restartable job in the DB queue):
`discovery.run` → trends + recommendations → `pipeline.after_discovery` (Claude drafts, and if
our own footage exists, `edit.render`) → `pipeline.queue_for_approval` (publish jobs in
`pending_approval`) → you approve → `publish.due` → `profile.sync` → analytics.

How the modules are connected:
* **Competitor intelligence → Trend Discovery.** Reference-account similarity is a Viral Potential Score component.
* **Recommendations → Caption Bot.** `recommendation_id` feeds context into Claude.
* **Recommendations → Editing Engine.** Each recommendation carries a suggested variant (A/B/C).
* **Editing → Publishing.** Finished renders are queued for approval automatically.
* **Analytics.** Compares variants A/B/C and benchmarks our Reels against the reference accounts.

## Autonomous publishing (AUTONOMOUS_MODE)

Six Reels a day (`AUTONOMOUS_DAILY_REELS`) at `AUTONOMOUS_SLOTS` in `AUTONOMOUS_TIMEZONE`, with no
per-Reel approval. Every 5 minutes the autopilot:
1. **Monitors authentication**: hourly token, permissions and account check, plus a daily full preflight refresh.
2. **Plans** today's slots.
3. **Prepares** each slot `AUTONOMOUS_PREPARE_LEAD_MINUTES` before its time:
   * selects content (best unused recommendation, rotating segments; otherwise the segment rotation);
   * generates the caption and hashtags (Claude or templates);
   * picks own or authorised source footage, and the editing variant from analytics (about 20% exploration);
   * renders the video and creates a publish job scheduled for the slot time, auto-approved by `autopilot`.
4. **Publishes** the slot's job when it is due, after checking the quota (`content_publishing_limit`).
   Transient errors are retried, up to 5 attempts.
5. Writes `reports/autopilot_report_YYYY-MM-DD.md/.json` at `AUTONOMOUS_REPORT_TIME`. The report covers
   slots, publish results, quota, auth status, token expiry and variant analytics.

**Duplicate prevention**
* One publish job per rendered video.
* The same video file is never published twice (content hash).
* The same source footage and variant aren't reused within `AUTONOMOUS_SOURCE_REUSE_DAYS`.
* An identical caption isn't reused within `AUTONOMOUS_CAPTION_REUSE_DAYS`.
* Each recommendation is used once.
* A daily cap applies.

If there isn't enough source footage, the slot is skipped with a clear reason; it is never filled with a repeat.

**Emergency shutdown** halts *all* publishing. Any one of these triggers it:
* `AUTONOMOUS_EMERGENCY_STOP=true`;
* a file named `STOP_PUBLISHING` in `musicintel/`;
* the dashboard **EMERGENCY STOP** button;
* `python main.py autopilot stop`;
* `AUTONOMOUS_MAX_CONSECUTIVE_FAILURES` (default 3) failed slots in a row, which trips it automatically.

**Pre-live verification**: the gate stays closed until `python main.py preflight` passes all of:
* credentials;
* token valid with more than 3 days left;
* permissions granted;
* the account is `PAGE_USERNAME`;
* quota left;
* the probe video is reachable at `PUBLIC_MEDIA_BASE_URL`;
* **one successful real test publish** (`python main.py test-publish <edited_video_id> --confirm`, or the
  Autopilot page). Instagram has no sandbox, so the test publish is a real post.

The preflight has to pass again every `PREFLIGHT_MAX_AGE_HOURS`; the autopilot re-runs it automatically.

```bash
python main.py preflight                       # verify
python main.py test-publish 12 --confirm       # one real post
AUTONOMOUS_MODE=true python main.py serve      # scheduler + worker run the autopilot
python main.py autopilot status|tick|report|stop|resume
```

## Viral Potential Score

`config/scoring.json` sets the weights: views/followers 0.35 (log-scaled, blended with
outperformance against the creator's own median when that history exists), growth between
snapshots 0.15, engagement/views 0.20, target-category relevance 0.20, and similarity to the
reference accounts 0.10. Components without data are dropped and the remaining weights are
re-normalised. `confidence` shows the share of the total weight that had data. A Reel with no
performance signal gets no score at all. A Reel is "promising" at score ≥ 55
(`config/discovery.json`) with confidence ≥ 0.5.

**Audience opportunity score**: genre relevance, content similarity, engagement, view performance,
regional relevance, artist-promotion opportunity.

## External setup

### 1. Apify: Instagram Reel Trend Finder (`samsocial/instagram-reel-trend-finder`)
* Create an Apify account and copy the API token (Console → Settings → Integrations) into `APIFY_TOKEN`.
* **Inputs used:** `hashtags` (1–5 per run, so the 10 target keywords run as 2 batches), `niche`,
  `daysBack`, `maxReelsPerTag`, `topReels`, `source`, `lookupFollowers`, `maxSubActorSpendUsd`,
  `watchlistName`. We do **not** send our Anthropic key to the third-party actor.
* **Outputs used:** `reel` rows (url, creator, plays, followers, viewsToFollowers, likes, comments,
  caption, track, artist, audioId, isOriginalAudio, format, hook, hookPattern, postedAt, durationSec, tag)
  and `digest` rows (shown in the report as a hint).
* **Pricing** (pay-per-event, from the Actor page on 2026-12-19): $0.01 per delivered row, $0.10 per
  AI digest, plus Apify's Instagram scrapers billed separately (~$0.0019–0.0026 per post and per
  profile lookup). The default config comes to about **$0.87/day** (two batches). See
  `GET /api/discovery/cost-estimate`. The free plan runs a limited preview (2 hashtags, 10 Reels/tag).
* The REST flow is `POST /v2/acts/{id}/runs` → poll `/v2/actor-runs/{id}` → `GET /v2/datasets/{id}/items`.
  The token is sent in the `Authorization` header.
* MCP endpoint for interactive use from an AI client: `https://mcp.apify.com/?tools=samsocial/instagram-reel-trend-finder`
  (the app itself calls the REST API).
* The competitor refresh uses `apify~instagram-scraper` with the input template in
  `config/competitor_collector.json`. **Check those field names in the Apify console before the first
  paid run.** Manual JSON import works without Apify (Competitors page or `POST /api/competitors/import`).

### 2. Meta Instagram Graph API (own account)
1. Make the Instagram account a **Professional** account (Creator or Business) and link it to a Facebook Page.
2. Create a Meta developer app (type Business) and add the **Instagram Graph API** product.
3. Request these permissions: `instagram_basic`, `instagram_manage_insights`, `instagram_content_publish`,
   `pages_show_list`, `pages_read_engagement` (and `business_management` if the Page is in Business Manager).
   Publishing to accounts outside your app's roles requires App Review.
4. Generate a **long-lived** user token in Graph API Explorer and put it in `META_ACCESS_TOKEN`.
5. Get the IG user id with `GET /me/accounts` → `GET /{page-id}?fields=instagram_business_account`
   and put it in `INSTAGRAM_BUSINESS_ACCOUNT_ID`.
6. Publishing needs a **public HTTPS URL** for each video. Set `PUBLIC_MEDIA_BASE_URL` to a host that serves
   `downloads/approved/` (object storage/CDN, or a tunnel to this app's `/media` route).
* Limits: the app throttles itself to 180 calls/hour (`GRAPH_RATE_LIMIT_PER_HOUR`) and checks
  `content_publishing_limit` before publishing (Instagram allows 100 API posts per 24 h).
  Insight metrics that a Graph version or account doesn't support are recorded as unavailable instead of failing.

### 3. Claude
* Set `ANTHROPIC_API_KEY` (from console.anthropic.com). Model: `claude-opus-5-5` (override with `CLAUDE_MODEL`).
* Captions use structured JSON output, so the response always matches the schema. Server-side refusal
  fallback is enabled (`fallbacks="default"`). If Claude is unavailable, the bot falls back to the
  deterministic language templates and records `source=template` on the draft.

## Testing

```bash
python -m pytest            # 68 tests; the editing tests need ffmpeg (skipped if missing)
```
All external APIs are tested with mocked transports. **No live Apify, Meta or Anthropic call has been
made yet.** Live verification is the first step once credentials exist (see PROJECT_STATUS.md).

## Windows notes
* Paths in FFmpeg filters are escaped for drive letters (`C\:/...`).
* Fonts: libass falls back to an installed sans font (Arial) when DejaVu Sans is missing.
* SQLite runs in WAL mode with a busy timeout, so the worker and the web app can share the DB.
