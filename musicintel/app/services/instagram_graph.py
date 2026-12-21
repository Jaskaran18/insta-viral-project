"""Official Meta Instagram Graph API client — OUR OWN Professional account only.

Uses the documented Graph endpoints (Instagram API with Facebook Login):
  GET  /{ig-user-id}?fields=...                  profile counters
  GET  /{ig-user-id}/media?fields=...            published media (paginated)
  GET  /{ig-media-id}/insights?metric=...        per-media insights
  GET  /{ig-user-id}/insights?metric=...         account insights
  POST /{ig-user-id}/media (media_type=REELS)    create Reel container
  GET  /{container-id}?fields=status_code        container processing status
  POST /{ig-user-id}/media_publish               publish container
  GET  /{ig-user-id}/content_publishing_limit    publishing quota

No scraping, no private endpoints, no authentication bypass.
Insight metric names change between Graph versions, so unavailable metrics
are dropped one by one and recorded as missing rather than failing the sync.
"""
from __future__ import annotations

import time
from typing import Any, Iterator

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.ratelimit import RateLimiter

log = get_logger("graph")

MEDIA_FIELDS = ("id,caption,media_type,media_product_type,media_url,permalink,"
                "thumbnail_url,timestamp,like_count,comments_count")
PROFILE_FIELDS = "id,username,name,biography,followers_count,follows_count,media_count"
IG_LOGIN_PROFILE_FIELDS = "user_id,username,name,account_type,followers_count,follows_count,media_count"
REEL_INSIGHT_METRICS = ["views", "reach", "saved", "shares", "likes", "comments", "total_interactions",
                        "ig_reels_avg_watch_time", "ig_reels_video_view_total_time"]
ACCOUNT_INSIGHT_METRICS = ["reach", "profile_views", "accounts_engaged", "total_interactions", "follows_and_unfollows"]


class GraphError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, code: int | None = None,
                 transient: bool = False) -> None:
        super().__init__(message)
        self.status, self.code, self.transient = status, code, transient


class GraphNotConfigured(GraphError):
    pass


class InstagramGraphClient:
    def __init__(self, *, settings: Settings | None = None, transport: httpx.BaseTransport | None = None,
                 limiter: RateLimiter | None = None, sleep: float = 1.0) -> None:
        self.settings = settings or get_settings()
        if not self.settings.graph_enabled:
            raise GraphNotConfigured("META_ACCESS_TOKEN (and INSTAGRAM_BUSINESS_ACCOUNT_ID for Facebook login) must be set")
        self.instagram_login = self.settings.meta_login_type == "instagram"
        self.ig_user_id = self.settings.instagram_business_account_id or ("me" if self.instagram_login else None)
        self._token = self.settings.meta_access_token
        # Token goes in the Authorization header (supported by the Graph API): it never appears in
        # URLs/logs, and a secrets proxy can inject it (META_ACCESS_TOKEN=proxy-injected).
        self._client = httpx.Client(base_url=f"https://{self.settings.graph_host}/{self.settings.graph_api_version}",
                                    timeout=60.0, transport=transport,
                                    headers={"Authorization": f"Bearer {self._token}"})
        self.limiter = limiter or RateLimiter(self.settings.graph_rate_limit_per_hour, 3600)
        self._sleep = sleep

    def close(self) -> None:
        self._client.close()

    # -- low level -------------------------------------------------------
    def _call(self, method: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(params or {})
        last: GraphError | None = None
        for attempt in range(4):
            self.limiter.acquire()
            try:
                resp = self._client.request(method, path, params=params if method == "GET" else None,
                                            data=params if method != "GET" else None)
            except httpx.TransportError as exc:
                last = GraphError(f"network error: {exc}", transient=True)
            else:
                if resp.status_code < 400:
                    return resp.json()
                err = (resp.json().get("error", {}) if resp.headers.get("content-type", "").startswith("application/json") else {})
                code = err.get("code")
                transient = resp.status_code >= 500 or code in (1, 2, 4, 17, 32, 613) or err.get("is_transient", False)
                last = GraphError(err.get("message", resp.text[:200]), status=resp.status_code, code=code, transient=transient)
                if not transient:
                    raise last
            if attempt < 3:
                time.sleep(self._sleep * 2 ** attempt)
        assert last is not None
        raise last

    def _paginate(self, path: str, params: dict[str, Any], max_pages: int = 20) -> Iterator[dict[str, Any]]:
        data = self._call("GET", path, params)
        for _ in range(max_pages):
            yield from data.get("data", [])
            after = data.get("paging", {}).get("cursors", {}).get("after")
            if not data.get("paging", {}).get("next") or not after:
                return
            data = self._call("GET", path, {**params, "after": after})

    # -- profile / media -------------------------------------------------
    def get_profile(self) -> dict[str, Any]:
        fields = IG_LOGIN_PROFILE_FIELDS if self.instagram_login else PROFILE_FIELDS
        return self._call("GET", f"/{self.ig_user_id}", {"fields": fields})

    def list_media(self, limit: int = 50, max_pages: int = 20) -> list[dict[str, Any]]:
        return list(self._paginate(f"/{self.ig_user_id}/media", {"fields": MEDIA_FIELDS, "limit": limit}, max_pages))

    def get_media(self, media_id: str) -> dict[str, Any]:
        return self._call("GET", f"/{media_id}", {"fields": MEDIA_FIELDS})

    def _insights(self, path: str, metrics: list[str], extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Fetch insights; drop metrics the API rejects instead of failing."""
        remaining = list(metrics)
        out: dict[str, Any] = {}
        missing: list[str] = []
        while remaining:
            try:
                data = self._call("GET", path, {"metric": ",".join(remaining), **(extra or {})})
            except GraphError as exc:
                if exc.status == 400 and len(remaining) > 1:
                    bad = next((m for m in remaining if m in str(exc)), remaining[-1])
                    remaining.remove(bad)
                    missing.append(bad)
                    continue
                missing.extend(remaining)
                log.warning("insights unavailable", extra={"path": path, "error": str(exc)})
                break
            for row in data.get("data", []):
                name = row.get("name")
                if "total_value" in row:
                    out[name] = row["total_value"].get("value")
                elif row.get("values"):
                    out[name] = row["values"][-1].get("value")
            break
        if missing:
            out["_unavailable"] = missing
        return out

    def get_media_insights(self, media_id: str, metrics: list[str] | None = None) -> dict[str, Any]:
        return self._insights(f"/{media_id}/insights", metrics or REEL_INSIGHT_METRICS)

    def get_account_insights(self, metrics: list[str] | None = None) -> dict[str, Any]:
        return self._insights(f"/{self.ig_user_id}/insights", metrics or ACCOUNT_INSIGHT_METRICS,
                              {"period": "day", "metric_type": "total_value"})

    # -- auth / permissions (preflight & monitoring) -----------------------
    def get_me(self) -> dict[str, Any]:
        return self._call("GET", "/me", {"fields": "user_id,username" if self.instagram_login else "id,name"})

    def get_permissions(self) -> dict[str, str]:
        data = self._call("GET", "/me/permissions")
        return {row.get("permission"): row.get("status") for row in data.get("data", [])}

    @property
    def token_is_injected(self) -> bool:
        return self._token in {"proxy-injected", "injected"}

    def debug_token(self) -> dict[str, Any]:
        if self.token_is_injected or self.instagram_login:  # no debug_token here; validity checked via /me
            self.get_me()
            return {"is_valid": True, "expires_at": None, "_injected": True}
        return self._call("GET", "/debug_token", {"input_token": self._token}).get("data", {})

    def discover_instagram_accounts(self) -> list[dict[str, Any]]:
        """Pages the token can see and their linked Instagram Professional accounts."""
        if self.instagram_login:
            me = self.get_me()
            return [{"page": None, "ig_user_id": me.get("user_id") or me.get("id"), "username": me.get("username")}]
        data = self._call("GET", "/me/accounts", {"fields": "name,instagram_business_account{id,username}"})
        return [{"page": p.get("name"), "ig_user_id": (p.get("instagram_business_account") or {}).get("id"),
                 "username": (p.get("instagram_business_account") or {}).get("username")} for p in data.get("data", [])]

    # -- publishing ------------------------------------------------------
    def publishing_limit(self) -> dict[str, Any]:
        return self._call("GET", f"/{self.ig_user_id}/content_publishing_limit", {"fields": "config,quota_usage"})

    def create_reel_container(self, video_url: str, caption: str, *, share_to_feed: bool = True) -> str:
        data = self._call("POST", f"/{self.ig_user_id}/media", {
            "media_type": "REELS", "video_url": video_url, "caption": caption,
            "share_to_feed": "true" if share_to_feed else "false"})
        return data["id"]

    def container_status(self, container_id: str) -> str:
        return self._call("GET", f"/{container_id}", {"fields": "status_code"}).get("status_code", "UNKNOWN")

    def wait_for_container(self, container_id: str, *, timeout: float = 600, interval: float = 10) -> str:
        deadline = time.monotonic() + timeout
        while True:
            status = self.container_status(container_id)
            if status in {"FINISHED", "ERROR", "EXPIRED", "PUBLISHED"}:
                return status
            if time.monotonic() > deadline:
                return "TIMEOUT"
            time.sleep(interval)

    def publish_container(self, container_id: str) -> str:
        return self._call("POST", f"/{self.ig_user_id}/media_publish", {"creation_id": container_id})["id"]
