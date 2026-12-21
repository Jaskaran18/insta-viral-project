import itertools
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.ratelimit import RateLimiter
from app.models.entities import AutopilotSlot, ContentDraft, EditedVideo, PublishJob, utcnow
from app.services.instagram_graph import InstagramGraphClient
from bots.publishing_bot import autopilot, preflight, publisher, safety

HAS_FFMPEG = shutil.which("ffmpeg") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
ALL_PERMS = ["instagram_basic", "instagram_content_publish", "instagram_manage_insights", "pages_show_list",
             "pages_read_engagement"]


def fake_meta(state):
    ids = itertools.count(1000)

    def handler(req: httpx.Request):
        path = req.url.path.split("/v21.0")[-1]
        state.setdefault("calls", []).append((req.method, path))
        if req.method == "POST":
            if path == "/1784/media":
                return httpx.Response(200, json={"id": f"cont{next(ids)}"})
            if path == "/1784/media_publish":
                mid = f"ig{next(ids)}"
                state.setdefault("published", []).append(mid)
                return httpx.Response(200, json={"id": mid})
        if path == "/debug_token":
            if state.get("token_invalid"):
                return httpx.Response(200, json={"data": {"is_valid": False}})
            exp = int((datetime.now(timezone.utc) + timedelta(days=50)).timestamp())
            return httpx.Response(200, json={"data": {"is_valid": True, "expires_at": exp}})
        if path == "/me/permissions":
            perms = state.get("perms", ALL_PERMS)
            return httpx.Response(200, json={"data": [{"permission": p, "status": "granted"} for p in perms]})
        if path == "/1784":
            return httpx.Response(200, json={"id": "1784", "username": state.get("username", "pb.status18"),
                                             "followers_count": 10})
        if path == "/1784/content_publishing_limit":
            return httpx.Response(200, json={"data": [{"quota_usage": state.get("quota_usage", 0),
                                                       "config": {"quota_total": 100}}]})
        if re.fullmatch(r"/cont\d+", path):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if re.fullmatch(r"/ig\d+", path):
            return httpx.Response(200, json={"id": path[1:], "permalink": f"https://www.instagram.com/reel/{path[1:]}/"})
        if path == "/1784/insights" or path.endswith("/insights"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404, json={"error": {"message": "unknown", "code": 803}})
    return httpx.MockTransport(handler)


def graph(state):
    return InstagramGraphClient(transport=fake_meta(state), limiter=RateLimiter(10_000, 1), sleep=0)


media_ok = httpx.MockTransport(lambda r: httpx.Response(200, headers={"content-type": "video/mp4"}))
media_404 = httpx.MockTransport(lambda r: httpx.Response(404, headers={"content-type": "text/html"}))


@pytest.fixture
def live_env(settings_override):
    return settings_override(META_ACCESS_TOKEN="tok", INSTAGRAM_BUSINESS_ACCOUNT_ID="1784",
                             PUBLIC_MEDIA_BASE_URL="https://media.example.com", PAGE_USERNAME="pb.status18")


def _dummy_edit(session, tmp_path, name="t"):
    out = tmp_path / f"{name}.mp4"
    out.write_bytes(name.encode() * 50)
    draft = ContentDraft(language="punjabi", caption=f"caption {name}", hashtags=["#punjabisongs"], hooks=["h"])
    session.add(draft)
    session.flush()
    ev = EditedVideo(input_path="x", variant="A", status="completed", output_path=str(out), output_sha256=name * 8,
                     draft_id=draft.id)
    session.add(ev)
    session.flush()
    return ev


# ------------------------------------------------------------------ gate & stop
def test_gate_closed_by_default(session):
    g = safety.autopilot_gate(session)
    assert not g["ready"]
    assert any("AUTONOMOUS_MODE" in b for b in g["blockers"])
    assert any("preflight never run" in b for b in g["blockers"])
    assert autopilot.tick(session)["active"] is False


def test_emergency_stop_three_ways(session, settings_override, monkeypatch, tmp_path):
    assert not safety.is_stopped(session)
    safety.trip(session, "test")
    assert safety.is_stopped(session)
    assert not safety.resume(session)["stopped"]
    kill = tmp_path / "STOP_PUBLISHING"
    monkeypatch.setattr(safety, "kill_file", lambda: kill)
    kill.write_text("stop")
    assert safety.is_stopped(session)
    kill.unlink()
    settings_override(AUTONOMOUS_EMERGENCY_STOP="true")
    assert safety.is_stopped(session) and "AUTONOMOUS_EMERGENCY_STOP" in safety.emergency_status(session)["reasons"][0]


def test_emergency_stop_halts_publish_due_job(session, live_env, tmp_path):
    from app.core import jobs
    ev = _dummy_edit(session, tmp_path)
    job = publisher.create_job(session, ev.id, video_public_url="https://media.example.com/t.mp4")
    publisher.approve(session, job)
    safety.trip(session, "halt")
    res = jobs.handlers()["publish.due"](session, {})
    assert res["published"] == 0 and res["stopped"]
    assert job.status == "approved"


# ------------------------------------------------------------------ preflight
@needs_ffmpeg
def test_preflight_requires_test_publish_then_passes(session, live_env, tmp_path):
    state = {}
    run = preflight.run_preflight(session, graph(state), media_transport=media_ok)
    failed = [c["name"] for c in run.checks if not c["ok"]]
    assert failed == ["test_publish"] and not run.passed
    assert (live_env.downloads_dir / "approved" / preflight.PROBE_NAME).exists()
    ev = _dummy_edit(session, tmp_path)
    job = preflight.test_publish(session, ev.id, graph(state))
    assert job.status == "published" and job.approved_by == "test-publish"
    run2 = preflight.run_preflight(session, graph(state), media_transport=media_ok)
    assert run2.passed and run2.token_expires_at is not None


@needs_ffmpeg
@pytest.mark.parametrize("state, transport, failing", [
    ({"perms": ALL_PERMS[:2]}, media_ok, "permissions"),
    ({"token_invalid": True}, media_ok, "token_valid"),
    ({"username": "someone.else"}, media_ok, "account"),
    ({"quota_usage": 100}, media_ok, "publishing_quota"),
    ({}, media_404, "media_access"),
])
def test_preflight_detects_problems(session, live_env, state, transport, failing):
    run = preflight.run_preflight(session, graph(state), media_transport=transport)
    assert failing in [c["name"] for c in run.checks if not c["ok"]]


def test_preflight_without_credentials(session):
    run = preflight.run_preflight(session)
    assert not run.passed and run.checks[0]["name"] == "credentials"


# ------------------------------------------------------------------ planning
def test_plan_day_timezone_and_idempotent(session, settings_override):
    settings_override(AUTONOMOUS_MODE="true", AUTONOMOUS_TIMEZONE="Asia/Kolkata")
    # 2026-12-20 02:00 UTC == 07:30 IST, before the first 09:30 slot
    now = datetime(2026, 12, 20, 2, 0)
    slots = autopilot.plan_day(session, now)
    assert len(slots) == 6 and all(s.status == "planned" for s in slots)
    assert slots[0].scheduled_at == datetime(2026, 12, 20, 4, 0)  # 09:30 IST
    assert len(autopilot.plan_day(session, now)) == 6
    assert session.query(AutopilotSlot).count() == 6
    # planning late in the day skips slots already passed
    late = autopilot.plan_day(session, datetime(2026, 12, 21, 12, 0))  # 17:30 IST
    assert [s.status for s in late][:3] == ["skipped"] * 3 and late[-1].status == "planned"


# ------------------------------------------------------------------ full autopilot run
def _morning_tz():
    """A fixed-offset zone where it is currently ~08:00, so all slots fall later today."""
    h = datetime.now(timezone.utc).hour
    for off in range(-12, 15):
        if (h + off) % 24 == 8:
            return f"Etc/GMT{'-' if off > 0 else '+'}{abs(off)}" if off else "UTC", off
    raise AssertionError


@needs_ffmpeg
def test_autopilot_end_to_end(session, live_env, settings_override, tmp_path):
    from bots.download_bot.downloader import import_local_file
    tzname, off = _morning_tz()
    local_now = datetime.now(timezone.utc) + timedelta(hours=off)
    slots = [(local_now + timedelta(minutes=20 * (i + 1))).strftime("%H:%M") for i in range(4)]
    settings_override(AUTONOMOUS_MODE="true", AUTONOMOUS_TIMEZONE=tzname, AUTONOMOUS_SLOTS=",".join(slots),
                      AUTONOMOUS_DAILY_REELS="4", AUTONOMOUS_MAX_DURATION="3", AUTONOMOUS_REPORT_TIME="23:59")
    src = tmp_path / "own.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=480x270:rate=30:duration=3", "-f", "lavfi", "-i", "sine=frequency=330:duration=3",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", str(src)], check=True)
    import_local_file(session, src, category="own_profile")
    state = {}
    # gate closed until preflight incl. a real test publish has passed
    blocked = autopilot.tick(session, graph(state))
    assert blocked["ready"] is False and blocked["prepared"] == []
    preflight.test_publish(session, _dummy_edit(session, tmp_path).id, graph(state))
    assert preflight.run_preflight(session, graph(state), media_transport=media_ok).passed

    res = autopilot.tick(session, graph(state))
    assert res["ready"], res["blockers"]
    statuses = [p["status"] for p in res["prepared"]]
    # one source clip x 3 variants -> 3 Reels; the 4th would repeat footage+variant -> skipped
    assert statuses.count("scheduled") == 3 and statuses.count("skipped") == 1
    skipped = session.scalar(select(AutopilotSlot).where(AutopilotSlot.status == "skipped"))
    assert "no eligible source footage" in skipped.error
    jobs = list(session.scalars(select(PublishJob).where(PublishJob.approved_by == "autopilot")))
    assert len(jobs) == 3 and {j.variant for j in jobs} == {"A", "B", "C"}
    assert len({j.caption for j in jobs}) == 3  # no duplicate captions
    assert all(j.status == "approved" and j.scheduled_at > utcnow() for j in jobs)  # waiting for slot time
    assert all(j.video_public_url.startswith("https://media.example.com/") for j in jobs)

    for j in jobs:  # slot times arrive
        j.scheduled_at = utcnow() - timedelta(minutes=1)
    session.flush()
    res2 = autopilot.tick(session, graph(state))
    assert res2["published"] == 3
    assert session.query(AutopilotSlot).filter_by(status="published").count() == 3
    assert len(state["published"]) == 4  # 1 test publish + 3 autopilot

    path = autopilot.daily_report(session)
    text = path.read_text(encoding="utf-8")
    assert "published 3" in text and "skipped 1" in text and path.with_suffix(".json").exists()


def test_consecutive_failures_trip_emergency_stop(session, settings_override):
    settings_override(AUTONOMOUS_MAX_CONSECUTIVE_FAILURES="3")
    for i in range(3):
        session.add(AutopilotSlot(local_date="2026-12-01", slot_index=i, status="failed", error="container ERROR",
                                  scheduled_at=datetime(2026, 12, 1, 4 + i)))
    session.flush()
    assert autopilot.check_consecutive_failures(session)
    assert safety.is_stopped(session) and "consecutive" in safety.emergency_status(session)["reasons"][0]


def test_auth_failure_closes_gate(session, live_env, settings_override):
    from app.models.entities import PreflightRun
    settings_override(AUTONOMOUS_MODE="true")
    session.add(PreflightRun(kind="full", passed=True, checks=[{"name": "test_publish", "ok": True, "detail": ""}]))
    session.flush()
    assert safety.autopilot_gate(session)["ready"]
    preflight.run_auth_check(session, graph({"token_invalid": True}))
    gate = safety.autopilot_gate(session)
    assert not gate["ready"] and any("authentication" in b for b in gate["blockers"])


def test_autopilot_api_and_page(settings_override):
    from app.api.server import create_app
    with TestClient(create_app(start_background=False)) as c:
        st = c.get("/api/autopilot").json()
        assert st["daily_reels"] == 6 and len(st["slot_times"]) == 6 and not st["gate"]["ready"]
        assert c.post("/api/autopilot/emergency-stop", json={"reason": "api test"}).json()["stopped"]
        assert "ACTIVE" in c.get("/autopilot").text
        assert not c.post("/api/autopilot/resume").json()["stopped"]
        assert c.post("/api/autopilot/test-publish", json={"edited_video_id": 1}).status_code == 400
        assert c.get("/autopilot").status_code == 200


def fake_ig_login(state):
    def handler(req: httpx.Request):
        assert req.url.host == "graph.instagram.com"
        path = req.url.path.split("/v21.0")[-1]
        if path == "/me" and "user_id" in req.url.params.get("fields", ""):
            if "account_type" in req.url.params.get("fields", ""):
                return httpx.Response(200, json={"user_id": "1789", "username": "pb.status18", "followers_count": 5})
            return httpx.Response(200, json={"user_id": "1789", "username": "pb.status18"})
        if path == "/me/content_publishing_limit":
            return httpx.Response(200, json={"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]})
        if path == "/me/insights":
            if state.get("no_insights"):
                return httpx.Response(403, json={"error": {"message": "missing permission", "code": 10}})
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404, json={"error": {"message": "unknown", "code": 803}})
    return httpx.MockTransport(handler)


def test_instagram_login_mode(session, settings_override):
    s = settings_override(META_LOGIN_TYPE="instagram", META_ACCESS_TOKEN="proxy-injected",
                          INSTAGRAM_BUSINESS_ACCOUNT_ID="", PAGE_USERNAME="pb.status18")
    assert s.graph_enabled and s.graph_host == "graph.instagram.com"
    c = InstagramGraphClient(transport=fake_ig_login({}), limiter=RateLimiter(1000, 1), sleep=0)
    assert c.ig_user_id == "me"
    assert c.discover_instagram_accounts() == [{"page": None, "ig_user_id": "1789", "username": "pb.status18"}]
    checks, _ = preflight._auth_checks(c)
    assert all(ch["ok"] for ch in checks), checks
    c2 = InstagramGraphClient(transport=fake_ig_login({"no_insights": True}), limiter=RateLimiter(1000, 1), sleep=0)
    perm = next(ch for ch in preflight._auth_checks(c2)[0] if ch["name"] == "permissions")
    assert not perm["ok"] and "instagram_business_manage_insights" in perm["detail"]
