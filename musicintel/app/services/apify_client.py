"""Apify REST client + result normaliser.

Integration #1: ``samsocial/instagram-reel-trend-finder`` (pay-per-event).
Documented input fields (from the Actor page, researched 2026-12-19):
  hashtags (required, 1-5), niche, daysBack, maxReelsPerTag, topReels,
  maxIdeas, watchlistName, onlyNew, source ("recent"|"top"),
  lookupFollowers, anthropicApiKey, maxModelSpendUsd, maxSubActorSpendUsd,
  fastModel.
Output rows have ``type`` in {digest, audio, reel, status}. Reel rows carry
url, creator, plays, followers, viewsToFollowers, likes, comments, caption,
track, artist, audioId, isOriginalAudio, format, hook, hookPattern,
postedAt, ageDays, durationSec, tag, feed, isNew.

The normaliser also accepts the field names of Apify's general Instagram
scrapers (``ownerUsername``, ``videoPlayCount``, ``likesCount``...) so the
competitor collector and manual JSON imports share one code path.

REST endpoints used (Apify API v2):
  POST /v2/acts/{actorId}/runs              start run (input = JSON body)
  GET  /v2/actor-runs/{runId}?waitForFinish=60   poll
  GET  /v2/datasets/{datasetId}/items?clean=true read results
The token is sent as ``Authorization: Bearer``; never in URLs/logs.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Iterable

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.ratelimit import RateLimiter
from app.models.schemas import NormalizedReel
from app.services import text_utils as tu

log = get_logger("apify")
API_BASE = "https://api.apify.com/v2"
TERMINAL = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT", "TIMED_OUT"}


class ApifyError(RuntimeError):
    pass


class ApifyNotConfigured(ApifyError):
    pass


class ApifyClient:
    def __init__(self, token: str | None = None, *, settings: Settings | None = None,
                 transport: httpx.BaseTransport | None = None,
                 limiter: RateLimiter | None = None, poll_sleep: float = 5.0) -> None:
        self.settings = settings or get_settings()
        self.token = token if token is not None else self.settings.apify_token
        if not self.token:
            raise ApifyNotConfigured("APIFY_TOKEN is not set")
        self._client = httpx.Client(base_url=API_BASE, timeout=90.0, transport=transport,
                                    headers={"Authorization": f"Bearer {self.token}"})
        # Apify allows far more, but we stay polite.
        self.limiter = limiter or RateLimiter(calls=30, period_seconds=60)
        self.poll_sleep = poll_sleep

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        for attempt in range(4):
            self.limiter.acquire()
            try:
                resp = self._client.request(method, url, **kw)
            except httpx.TransportError as exc:
                if attempt == 3:
                    raise ApifyError(f"network error: {exc}") from exc
                time.sleep(2 ** attempt)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == 3:
                    break
                time.sleep(float(resp.headers.get("retry-after", 2 ** attempt)))
                continue
            if resp.status_code >= 400:
                raise ApifyError(f"Apify {method} {url} -> {resp.status_code}: {resp.text[:300]}")
            return resp
        raise ApifyError(f"Apify {method} {url} failed after retries ({resp.status_code})")

    def run_actor(self, actor_id: str, run_input: dict[str, Any], *, timeout_secs: int | None = None) -> list[dict[str, Any]]:
        """Start an actor run, wait for it, return dataset items."""
        timeout_secs = timeout_secs or self.settings.apify_run_timeout_secs
        resp = self._request("POST", f"/acts/{actor_id}/runs", json=run_input,
                             params={"timeout": timeout_secs})
        run = resp.json().get("data", {})
        run_id = run.get("id")
        if not run_id:
            raise ApifyError(f"unexpected run response: {resp.text[:200]}")
        log.info("apify run started", extra={"actor": actor_id, "run_id": run_id})
        deadline = time.monotonic() + timeout_secs + 120
        status = run.get("status")
        while status not in TERMINAL:
            if time.monotonic() > deadline:
                raise ApifyError(f"run {run_id} did not finish in time")
            run = self._request("GET", f"/actor-runs/{run_id}", params={"waitForFinish": 60}).json().get("data", {})
            status = run.get("status")
            if status not in TERMINAL and self.poll_sleep:
                time.sleep(self.poll_sleep)
        if status != "SUCCEEDED":
            raise ApifyError(f"run {run_id} ended with status {status}")
        dataset_id = run.get("defaultDatasetId")
        items = self._request("GET", f"/datasets/{dataset_id}/items",
                              params={"clean": "true", "format": "json"}).json()
        log.info("apify run finished", extra={"run_id": run_id, "items": len(items)})
        return items if isinstance(items, list) else []


# ---------------------------------------------------------------------------
# Input builder for the Reel Trend Finder
# ---------------------------------------------------------------------------
def build_trend_finder_input(queries: list[str], *, niche: str, settings: Settings | None = None) -> dict[str, Any]:
    s = settings or get_settings()
    if not 1 <= len(queries) <= 5:
        raise ValueError("Reel Trend Finder accepts 1-5 hashtags/keywords per run")
    return {
        "hashtags": queries,
        "niche": niche,
        "daysBack": s.apify_days_back,
        "maxReelsPerTag": s.apify_max_reels_per_tag,
        "topReels": s.apify_top_reels,
        "source": s.apify_source,
        "lookupFollowers": s.apify_lookup_followers,
        "maxSubActorSpendUsd": max(0.5, s.apify_max_subactor_spend_usd),
        "watchlistName": s.apify_watchlist_name,
        # We deliberately do NOT forward our Anthropic key to a third-party actor.
    }


def estimate_trend_finder_cost(n_queries: int, *, reels_per_tag: int, top_reels: int,
                               lookup_followers: bool) -> dict[str, float]:
    """Rough upper estimate using the Actor page's published prices."""
    scrape = n_queries * reels_per_tag * 0.0026
    rows = (top_reels + 1) * 0.01  # reels + digest/audio rows (approx)
    profiles = (top_reels + 2) * 0.0026 if lookup_followers else 0.0
    digest = 0.10
    return {"scraping": round(scrape, 3), "rows": round(rows, 3), "profiles": round(profiles, 3),
            "digest": digest, "total_estimate_usd": round(scrape + rows + profiles + digest, 3)}


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
def _first(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        cur: Any = d
        for part in k.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        if cur not in (None, ""):
            return cur
    return None


def _to_int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        iv = int(float(v))
    except (TypeError, ValueError):
        return None
    return iv if iv >= 0 else None  # Instagram uses -1 for hidden like counts


def _to_float(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _to_dt(v: Any) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).replace(tzinfo=None)
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
    except ValueError:
        return None


def _username(v: Any) -> str | None:
    if isinstance(v, dict):
        v = v.get("username")
    if not v:
        return None
    return str(v).lstrip("@").strip().lower() or None


NO_HOOK_LABELS = {"no caption hook", "none", "unknown", ""}


def _actor_hook_pattern(item: dict[str, Any]) -> str | None:
    val = _first(item, "hookPattern")
    return None if val is None or str(val).strip().lower() in NO_HOOK_LABELS else str(val)


def normalize_reel(item: dict[str, Any], *, source_query: str | None = None) -> NormalizedReel | None:
    """Map one dataset item (any supported actor) to ``NormalizedReel``.
    Returns None for non-Reel rows (digest/audio/status)."""
    row_type = item.get("type")
    if row_type in {"digest", "audio", "status"}:
        return None
    url = _first(item, "url", "postUrl", "permalink", "inputUrl")
    shortcode = _first(item, "shortCode", "shortcode", "code") or (tu.shortcode_from_url(url) if url else None)
    if not shortcode:
        return None
    url = tu.normalize_instagram_url(url) if url else f"https://www.instagram.com/reel/{shortcode}/"
    caption = _first(item, "caption", "text", "description")
    hashtags = item.get("hashtags") if isinstance(item.get("hashtags"), list) else None
    hashtags = [tu.normalize_tag(h) for h in hashtags] if hashtags else tu.extract_hashtags(caption)
    mentions = item.get("mentions") if isinstance(item.get("mentions"), list) else None
    mentions = [m.lstrip("@").lower() for m in mentions] if mentions else tu.extract_mentions(caption)
    collaborators: list[str] = []
    for key in ("coauthorProducers", "coauthors", "taggedUsers"):
        for c in item.get(key) or []:
            u = _username(c)
            if u and u not in collaborators:
                collaborators.append(u)
    music = item.get("musicInfo") or {}
    hook = _first(item, "hook") or tu.first_line(caption)
    return NormalizedReel(
        shortcode=str(shortcode),
        url=url,
        creator_username=_username(_first(item, "creator", "ownerUsername", "owner.username", "username")),
        caption=caption,
        hashtags=hashtags,
        mentions=mentions,
        collaborators=collaborators,
        audio_track=_first(item, "track", "musicInfo.song_name") or (music.get("song_name") if isinstance(music, dict) else None),
        audio_artist=_first(item, "artist", "musicInfo.artist_name"),
        audio_id=str(a) if (a := _first(item, "audioId", "musicInfo.audio_id")) is not None else None,
        is_original_audio=_first(item, "isOriginalAudio", "musicInfo.uses_original_audio"),
        video_format=_first(item, "format") if _first(item, "format") not in ("unknown",) else None,
        hook=hook,
        hook_pattern=_actor_hook_pattern(item) or tu.classify_hook(hook),
        posted_at=_to_dt(_first(item, "postedAt", "timestamp", "takenAt")),
        duration_sec=_to_float(_first(item, "durationSec", "videoDuration")),
        views=_to_int(_first(item, "plays", "videoPlayCount", "videoViewCount", "playCount", "views")),
        likes=_to_int(_first(item, "likes", "likesCount")),
        comments=_to_int(_first(item, "comments", "commentsCount")),
        followers=_to_int(_first(item, "followers", "ownerFollowersCount", "followersCount")),
        source_query=source_query or _first(item, "tag", "query"),
        raw=item,
    )


def split_rows(items: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {"digest": [], "audio": [], "reel": [], "status": [], "other": []}
    for it in items:
        out.get(it.get("type") or "reel", out["other"]).append(it)
    return out
