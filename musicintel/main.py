"""MusicIntel entry point.

    python main.py serve              # dashboard + API + worker (+ scheduler if enabled)
    python main.py init-db            # create tables, seed reference competitors
    python main.py discover           # run viral discovery once (needs APIFY_TOKEN)
    python main.py import-reels FILE  # import Reel JSON (list of dataset items)
    python main.py competitors        # refresh competitor profiles (needs APIFY_TOKEN)
    python main.py sync-profile       # own-account sync (needs Meta credentials)
    python main.py render VIDEO [--audio A] [--lyrics FILE] [--variants ABC]
    python main.py worker             # process queued jobs until empty
    python main.py status             # integration / config status
    python main.py preflight          # verify credentials, permissions, media access, test publish
    python main.py test-publish EDITED_VIDEO_ID --confirm   # REAL post, needed once before autopilot
    python main.py autopilot [status|tick|report|stop|resume]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="musicintel")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8000)
    sub.add_parser("init-db"); sub.add_parser("discover"); sub.add_parser("competitors")
    sub.add_parser("sync-profile"); sub.add_parser("worker"); sub.add_parser("status")
    i = sub.add_parser("import-reels"); i.add_argument("file"); i.add_argument("--category"); i.add_argument("--segment")
    r = sub.add_parser("render"); r.add_argument("video"); r.add_argument("--audio"); r.add_argument("--lyrics")
    r.add_argument("--variants", default="ABC"); r.add_argument("--max-duration", type=float, default=30.0)
    sub.add_parser("preflight")
    tp = sub.add_parser("test-publish"); tp.add_argument("edited_video_id", type=int); tp.add_argument("--confirm", action="store_true")
    tp.add_argument("--video-url")
    ap = sub.add_parser("autopilot"); ap.add_argument("action", choices=["status", "tick", "report", "stop", "resume"])
    ap.add_argument("--reason", default="CLI emergency stop")
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level, json_logs=False if args.cmd != "serve" else settings.log_json)

    if args.cmd == "serve":
        import uvicorn
        from app.api.server import create_app
        uvicorn.run(create_app(), host=args.host, port=args.port)
        return 0

    from app.database.db import init_db, session_scope
    import app.orchestrator  # noqa: F401
    init_db()
    if args.cmd == "init-db":
        print("database ready:", settings.database_url)
    elif args.cmd == "status":
        from app.orchestrator import Orchestrator
        print(json.dumps(Orchestrator().status(), indent=2))
    elif args.cmd == "discover":
        from bots.trend_bot.discovery_agent import run_discovery
        with session_scope() as sess:
            run = run_discovery(sess)
            print(f"run {run.id}: {run.status} new={run.new_reels} dup={run.duplicates} promising={run.promising}")
            print("report:", run.report_path)
    elif args.cmd == "import-reels":
        from bots.trend_bot.discovery_agent import import_items
        from bots.trend_bot.report import write_daily_report
        items = json.loads(Path(args.file).read_text(encoding="utf-8"))
        with session_scope() as sess:
            run = import_items(sess, items, category=args.category, segment=args.segment)
            print(f"imported: new={run.new_reels} dup={run.duplicates}; report:", write_daily_report(sess, run))
    elif args.cmd == "competitors":
        from app.services.apify_client import ApifyClient
        from bots.research_bot.competitors import collect_competitors
        with session_scope() as sess:
            print(collect_competitors(sess, ApifyClient()))
    elif args.cmd == "sync-profile":
        from app.services.instagram_graph import InstagramGraphClient
        from bots.profile_bot.monitor import sync_profile
        with session_scope() as sess:
            print(sync_profile(sess, InstagramGraphClient(), download_new=True))
    elif args.cmd == "render":
        from app.models.schemas import EditRequest
        from bots.editing_bot.engine import render_request
        lyrics = Path(args.lyrics).read_text(encoding="utf-8").splitlines() if args.lyrics else []
        with session_scope() as sess:
            for ev in render_request(sess, EditRequest(input_path=args.video, audio_path=args.audio, lyrics=lyrics,
                                                       variants=list(args.variants), max_duration=args.max_duration)):
                print(ev.variant, ev.status, ev.output_path or ev.error)
    elif args.cmd == "preflight":
        from bots.publishing_bot import preflight
        with session_scope() as sess:
            run = preflight.run_preflight(sess)
            for c in run.checks:
                print(("PASS " if c["ok"] else "FAIL ") + c["name"].ljust(18) + c["detail"])
            print("PREFLIGHT", "PASSED" if run.passed else "NOT PASSED")
    elif args.cmd == "test-publish":
        if not args.confirm:
            print("This publishes a REAL Reel. Re-run with --confirm.")
            return 1
        from bots.publishing_bot import preflight
        with session_scope() as sess:
            job = preflight.test_publish(sess, args.edited_video_id, video_public_url=args.video_url)
            print(f"publish job {job.id}: {job.status} media={job.ig_media_id} error={job.last_error}")
    elif args.cmd == "autopilot":
        from bots.publishing_bot import autopilot, safety
        with session_scope() as sess:
            if args.action == "status":
                print(json.dumps(autopilot.status(sess), indent=2, default=str))
            elif args.action == "tick":
                print(json.dumps(autopilot.tick(sess), indent=2, default=str))
            elif args.action == "report":
                print(autopilot.daily_report(sess))
            elif args.action == "stop":
                safety.trip(sess, args.reason)
                print(safety.emergency_status(sess))
            else:
                print(safety.resume(sess))
    elif args.cmd == "worker":
        from app.core.jobs import drain, recover_stale_jobs
        recover_stale_jobs()
        print("jobs processed:", drain(1000))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
