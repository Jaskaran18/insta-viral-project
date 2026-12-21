# MusicIntel — Handoff (cloud → local)

_Written 2026-12-21 at the end of the cloud session. Read this together with `PROJECT_STATUS.md` and `README.md`._

## 1. Where the code is
| Branch | Contains | PR |
|---|---|---|
| `claude/elegant-hopper-hp6t8d` | Phases 1–6: discovery agent, competitor/audience intelligence, recommendations, downloader, profile monitor, Claude captions, editing engine A/B/C, approval-gated publishing, analytics, dashboard | **#1** (draft). Owner decision: **do not merge, modify or close**; monitor only |
| `claude/autonomous-mode-1797707661` | Everything in #1 **plus** AUTONOMOUS_MODE, preflight, live-Apify tuning, Instagram-login support. **This is the latest code: use it locally.** | **#2** (draft, stacked on #1) |

Tests on the latest branch: **72 passed** (`python -m pytest`, FFmpeg required for the editing tests).

## 2. Owner decisions (keep honouring these)
1. PR #1: no merge/modify/close. New work goes on its own branch/PR.
2. **@pb.status18 bio stays exactly as it is.** MusicIntel never reads or writes the bio.
3. Distribution page: **@pb.status18**. Promoted artist: **@harman.preet_k**.
4. Target: **6 Reels/day, fully autonomous**, but only after the verification gate passes (see §5).
5. Reference competitor accounts, permanent in the DB: `manlaganjot_kaurr`, `aryan.bawaaa`, `xerr.jr`. Don't assume they use bots.
6. Never fabricate metrics; never download third-party videos (store URLs + metadata only); never create fake engagement.

## 3. What is verified live vs. only offline
| Integration | Status |
|---|---|
| **Apify Reel Trend Finder** | ✅ **Verified live 2026-12-19.** Token OK, **Free plan ($5/month credits)**. One run (`punjabisongs`, `sadsongs`) returned 1 digest + 5 reel rows, all expected fields present (~$0.25). |
| Meta / Instagram Graph API | ❌ Not working yet (see §4) |
| Claude API | ❌ No key yet (template captions work as fallback) |
| FFmpeg editing A/B/C | ✅ Real renders tested (1080×1920 H.264/AAC) |

Things learned from the live Apify run (already fixed in code):
* Tiny accounts dominated (9 followers / 9k views = 1021×). Scoring now uses `max(followers, 1000)`; the true ratio is still stored.
* The actor's `hookPattern: "no caption hook"` is treated as "no hook".
* **Free plan caps:** 2 hashtags, 10 Reels/tag, 5 top Reels per run. Either upgrade, or rotate 2 of the 10 keywords per run
  (`config/discovery.json` → set `max_queries_per_run` to 2).

## 4. Meta / Instagram setup: where it stopped
History, so you don't repeat it:
1. A value starting `LLM_…` was tried. That is **not** an Instagram token (it's a Meta Llama-type key). Meta answered
   `190 Cannot parse access token`. **Revoke that key** (it was pasted in a chat).
2. A real Facebook-login token (`EAA…`) worked, but had only `pages_show_list`, `business_management`, `public_profile`.
   None of the 3 visible Facebook Pages showed a linked Instagram account.
3. The Graph API Explorer showed only 2 permissions. The cause: the app's use case doesn't include Instagram.
4. A try via instagram.com/oauth gave `Invalid platform app`. That flow was started without the Instagram-login setup.

**Decision: use "API setup with Instagram login" (simplest: no Facebook Page, no Graph API Explorer).**
The code supports it as of commit `68bfb2d`: set `META_LOGIN_TYPE=instagram`.

Step by step:
1. Instagram app (as @pb.status18): Settings → Account type → **Professional** (Creator or Business).
2. developers.facebook.com → My Apps → your app (or Create App → "Other" → **Business**).
3. **Use cases → Add use case → "Manage messaging & content on Instagram" → Customize → "API setup with Instagram login".**
4. Add permissions: `instagram_business_basic`, `instagram_business_content_publish`, `instagram_business_manage_insights`.
5. **App roles → Roles → Add people → Instagram Tester → `pb.status18`.** Accept the invite in Instagram:
   Settings → Website permissions → Apps and websites → Tester invites.
6. Back in the use case, under "Generate access tokens": **Add account → log in as @pb.status18 → Generate token**.
   Use this dashboard button, not a hand-made instagram.com/oauth link. The token starts with **`IG`** and lasts ~60 days.
7. Put it in `.env` (local only, never commit): `META_ACCESS_TOKEN=IG...` and `META_LOGIN_TYPE=instagram`.
8. Verify: `python main.py preflight`. Expect every check to pass except `media_access` (needs §6) and `test_publish`.

## 5. Going live with the autopilot (order matters)
1. `python main.py preflight`: credentials, token, scopes, account = @pb.status18, quota.
2. Set `PUBLIC_MEDIA_BASE_URL` (§6) and re-run preflight. `media_access` must pass.
3. Render one video: Studio page, or `python main.py render path/to/own_clip.mp4`.
4. **One real test post** (Instagram has no sandbox): `python main.py test-publish <edited_video_id> --confirm`.
5. `python main.py preflight` again. It must be **PASSED**.
6. Add source footage. 6 Reels/day × 3 variants with a 14-day reuse window ≈ **2 new own clips per day**.
   Use `python main.py sync-profile` (own Reels) or put clips in `downloads/own_profile/`.
7. `.env`: `AUTONOMOUS_MODE=true`, then `python main.py serve` (the scheduler and worker run the autopilot).
8. Emergency stop: dashboard button, `python main.py autopilot stop`, `AUTONOMOUS_EMERGENCY_STOP=true`, or create a
   file named `STOP_PUBLISHING` in `musicintel/`.

## 6. Public video hosting (still open)
Instagram fetches each video from a public HTTPS URL. On a home PC, the options are:
* **Cloudflare R2 / AWS S3 bucket** with public read, and sync `downloads/approved/` to it (recommended); or
* a tunnel (Cloudflare Tunnel / ngrok) to the app's `/media` route. That only works while your PC is on.

Set `PUBLIC_MEDIA_BASE_URL=https://<host>` (the URL that serves files from `downloads/approved/`).
For true 24/7 autopilot, the app itself should eventually run on a small cloud server (Phase 7).

## 7. Credentials checklist (local `.env`; values are never in git)
| Variable | Status | Where to get it |
|---|---|---|
| `APIFY_TOKEN` | have it (it was stored in the cloud session's proxy; copy it again) | console.apify.com → Settings → Integrations |
| `META_ACCESS_TOKEN` + `META_LOGIN_TYPE=instagram` | **needed** | §4 |
| `PUBLIC_MEDIA_BASE_URL` | **needed** | §6 |
| `ANTHROPIC_API_KEY` | optional | console.anthropic.com |

## 8. Open work / plan
1. Finish the Meta token (§4), then hosting (§6), then the test post and autopilot (§5).
2. Apify: choose a paid plan, or rotate 2 keywords per run.
3. Verify `config/competitor_collector.json` field names on the first paid competitor refresh.
4. Phase 7: always-on hosting (VPS/cloud), PostgreSQL, object storage, dashboard login, Alembic migrations.
5. PR #1 stays untouched; PR #2 holds the latest work. Merging is the owner's call.

## 9. Prompt for a new local Claude Code session
> Read `musicintel/HANDOFF.md`, `musicintel/PROJECT_STATUS.md` and `musicintel/README.md` first. We're continuing
> MusicIntel locally on branch `claude/autonomous-mode-1797707661`. Keep the decisions in HANDOFF §2.
> Next task: help me finish the Instagram-login token (HANDOFF §4), then run `python main.py preflight`.
