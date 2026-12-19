import hashlib
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.core import jobs
from app.database.db import session_scope
from app.models.entities import Job, MediaFile, OwnMedia, utcnow
from bots.download_bot import downloader as dl

PAYLOAD = b"\x00\x00\x00\x18ftypmp42" + b"x" * 5000


def transport(payload=PAYLOAD, status=200):
    return httpx.MockTransport(lambda req: httpx.Response(status, content=payload,
                                                          headers={"content-length": str(len(payload))}))


def test_third_party_instagram_url_is_research_only(session):
    mf = dl.register_request(session, "https://www.instagram.com/reel/THIRD1/")
    assert mf.status == "research_only" and mf.source_type == "research_only"
    with pytest.raises(dl.NotAuthorizedError):
        dl.process_download(session, mf, transport=transport())


def test_authorized_direct_requires_flag_and_note(session, settings_override):
    mf = dl.register_request(session, "https://cdn.example.com/a.mp4", authorization_note="mine")
    assert mf.status == "blocked"
    settings_override(ALLOW_THIRD_PARTY_DOWNLOADS="true")
    mf2 = dl.register_request(session, "https://cdn.example.com/b.mp4")
    assert mf2.status == "blocked" and "authorization_note" in mf2.error


def test_authorized_download_hash_folder_and_duplicate(session, settings_override):
    settings = settings_override(ALLOW_THIRD_PARTY_DOWNLOADS="true")
    mf = dl.register_request(session, "https://cdn.example.com/song.mp4", category="punjabi",
                             authorization_note="Collab agreement with @friend, 2026-12-01")
    seen = []
    dl.process_download(session, mf, transport=transport(), progress_cb=lambda m: seen.append(m.progress))
    assert mf.status == "completed" and mf.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert Path(mf.path).exists() and Path(mf.path).parent.parent == settings.downloads_dir / "punjabi"
    assert seen[-1] == 1.0
    # same URL again -> existing record returned (no new download)
    assert dl.register_request(session, "https://cdn.example.com/song.mp4", authorization_note="x").id == mf.id
    # different URL, same bytes -> duplicate by hash, file not stored twice
    mf2 = dl.register_request(session, "https://cdn.example.com/copy.mp4", authorization_note="same file")
    dl.process_download(session, mf2, transport=transport())
    assert mf2.status == "duplicate" and mf2.duplicate_of_id == mf.id
    assert len(list(Path(mf.path).parent.glob("*.mp4"))) == 1


def test_own_media_uses_graph_source(session):
    session.add(OwnMedia(ig_media_id="1789", permalink="https://www.instagram.com/reel/OWN1/",
                         media_url="https://scontent.example/own.mp4", media_product_type="REELS"))
    session.flush()
    mf = dl.register_request(session, "https://www.instagram.com/reel/OWN1/?igsh=abc")
    assert mf.source_type == "own_graph" and mf.category == "own_profile" and mf.status == "pending"
    dl.process_download(session, mf, transport=transport())
    assert mf.status == "completed" and "1789" in Path(mf.path).name


def test_expired_url_is_permanent_failure(session):
    session.add(OwnMedia(ig_media_id="2", permalink="https://www.instagram.com/reel/OWN2/", media_url="https://x/y.mp4"))
    session.flush()
    mf = dl.register_request(session, "https://www.instagram.com/reel/OWN2/")
    with pytest.raises(jobs.PermanentJobError):
        dl.process_download(session, mf, transport=transport(status=403))


def test_local_import_dedupes(session, tmp_path):
    f = tmp_path / "clip.mp4"
    f.write_bytes(PAYLOAD)
    a = dl.import_local_file(session, f)
    b = dl.import_local_file(session, f)
    assert a.id == b.id and a.status == "completed"


# ------------------------------------------------------------------- jobs
def test_job_queue_success_retry_and_failure():
    calls = {"ok": 0, "flaky": 0}

    @jobs.register("test.ok")
    def ok(session, payload):
        calls["ok"] += 1
        return {"echo": payload["v"]}

    @jobs.register("test.flaky")
    def flaky(session, payload):
        calls["flaky"] += 1
        raise RuntimeError("temporary")

    @jobs.register("test.permanent")
    def perm(session, payload):
        raise jobs.PermanentJobError("nope")

    with session_scope() as s:
        a = jobs.enqueue(s, "test.ok", {"v": 1}, dedupe_key="k1")
        assert jobs.enqueue(s, "test.ok", {"v": 1}, dedupe_key="k1").id == a.id  # deduped
        jobs.enqueue(s, "test.flaky", {}, max_attempts=2)
        jobs.enqueue(s, "test.permanent", {})
    jobs.drain()
    with session_scope() as s:
        by_type = {j.type: j for j in s.scalars(select(Job))}
        assert by_type["test.ok"].status == "done" and by_type["test.ok"].result == {"echo": 1}
        assert by_type["test.permanent"].status == "failed" and by_type["test.permanent"].attempts == 1
        flaky_job = by_type["test.flaky"]
        assert flaky_job.status == "pending" and flaky_job.attempts == 1  # backoff scheduled
        flaky_job.run_after = utcnow() - timedelta(seconds=1)
    jobs.drain()
    with session_scope() as s:
        assert s.scalar(select(Job).where(Job.type == "test.flaky")).status == "failed"
    assert calls["flaky"] == 2


def test_stale_running_jobs_recovered():
    with session_scope() as s:
        j = jobs.enqueue(s, "test.ok", {"v": 2})
        j.status = "running"
    assert jobs.recover_stale_jobs() == 1


def test_download_job_records_failure(settings_override, monkeypatch):
    settings_override(ALLOW_THIRD_PARTY_DOWNLOADS="true")
    with session_scope() as s:
        mf = dl.register_request(s, "https://cdn.invalid/x.mp4", authorization_note="ok")
        dl.enqueue_download(s, mf)
        mf_id = mf.id

    def boom(*a, **k):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(httpx.Client, "stream", boom)
    jobs.drain(1)
    with session_scope() as s:
        rec = s.get(MediaFile, mf_id)
        assert rec.status == "failed" and "offline" in rec.error
        assert dl.retry_failed(s) == 1
