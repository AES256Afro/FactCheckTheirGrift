"""Command line: run the watcher and review page, or check one post."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from pathlib import Path

from .config import load_settings
from .pipeline import Pipeline
from .store import Store
from .x_client import XClient, parse_posts, post_id_from

log = logging.getLogger("factcheck")


def build(args) -> tuple:
    settings = load_settings(Path(args.env) if args.env else Path(".env"))
    store = Store(settings.db_path)
    pipeline = Pipeline(settings, store, XClient(settings))
    return settings, store, pipeline


def cmd_run(args) -> int:
    from .web import serve

    settings, store, pipeline = build(args)
    if not settings.accounts:
        log.warning("WATCH_ACCOUNTS is empty: the review page runs, nothing is followed")
    if settings.accounts and not settings.can_read_x:
        raise SystemExit("WATCH_ACCOUNTS is set but X_BEARER_TOKEN is not")
    httpd = serve(settings, store, pipeline)
    stop = False

    def on_signal(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    while not stop:
        if settings.accounts:
            try:
                pipeline.poll_once()
            except Exception:
                log.exception("poll failed")
        for _ in range(settings.poll_seconds):
            if stop:
                break
            time.sleep(1)
    httpd.shutdown()
    return 0


def cmd_serve(args) -> int:
    from .web import serve

    settings, store, pipeline = build(args)
    serve(settings, store, pipeline)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


def cmd_poll(args) -> int:
    _, _, pipeline = build(args)
    print(f"analysed {pipeline.poll_once()} posts")
    return 0


def print_analysis(store: Store, analysis_id: int) -> None:
    row = store.analysis(analysis_id)
    fc = store.factcheck(analysis_id)
    out = {"analysis_id": analysis_id, "status": row["status"], "error": row["error"]}
    if fc:
        out["factcheck"] = json.loads(fc.model_dump_json())
        out["usage"] = json.loads(row["usage_json"] or "{}")
    print(json.dumps(out, indent=2, ensure_ascii=False))


def cmd_check(args) -> int:
    settings, store, pipeline = build(args)
    if args.post_json:
        posts = parse_posts(json.loads(Path(args.post_json).read_text()))
        if not posts:
            raise SystemExit("no post in that file")
        store.save_post(posts[0])
        analysis_id = pipeline.process(posts[0])
    else:
        analysis_id = pipeline.check_post_id(post_id_from(args.post))
    print_analysis(store, analysis_id)
    row = store.analysis(analysis_id)
    return 1 if row["status"] == "failed" else 0


def cmd_publish(args) -> int:
    settings, store, pipeline = build(args)
    posted = pipeline.publish(args.analysis_id)
    print("posted:", ", ".join(posted) or "nothing")
    return 0 if posted else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factcheck", description=__doc__)
    parser.add_argument("--env", help="path to an env file (default .env if present)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="follow accounts and serve the review page").set_defaults(fn=cmd_run)
    sub.add_parser("serve", help="serve the review page only").set_defaults(fn=cmd_serve)
    sub.add_parser("poll", help="fetch and check new posts once").set_defaults(fn=cmd_poll)
    p = sub.add_parser("check", help="fact-check one post now")
    p.add_argument("post", nargs="?", default="", help="post URL or id")
    p.add_argument("--post-json", help="X API v2 response saved to a file, instead of fetching")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("publish", help="post the saved drafts of one analysis")
    p.add_argument("analysis_id", type=int)
    p.set_defaults(fn=cmd_publish)
    args = parser.parse_args(argv)
    if args.cmd == "check" and not (args.post or args.post_json):
        parser.error("check needs a post URL or --post-json")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
