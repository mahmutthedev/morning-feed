"""One run: collect, merge into the archive, build the page.

    python3 -m morning_feed            # reads ./accounts.txt, ./feeds.json, ./settings.json
    python3 -m morning_feed --out site --data data

The Apify token is read from the APIFY_TOKEN environment variable only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Optional

from . import xposts
from .config import ConfigError, load_config
from .dates import iso, utc_now
from .feeds import collect_feeds, fetch_url
from .site import render_page
from .store import items_newest_first, load_archive, merge, save_archive


def run(
    root: Path,
    data_dir: Path,
    out_dir: Path,
    now: Optional[datetime] = None,
    env: Optional[Mapping[str, str]] = None,
    fetch: Optional[Callable] = None,
    run_actor: Optional[Callable] = None,
    log: Callable = print,
) -> int:
    """Returns 0 when at least one source could be collected, 1 when none could."""
    env = os.environ if env is None else env
    now = now or utc_now()
    root, data_dir, out_dir = Path(root), Path(data_dir), Path(out_dir)

    config = load_config(root)
    settings = config.settings
    archive_path = data_dir / "archive.json"
    archive = load_archive(archive_path)

    articles, feed_statuses = collect_feeds(
        config.feeds, now,
        max_items=settings["feeds"]["max_items_per_feed"],
        timeout=settings["feeds"]["timeout_seconds"],
        fetch=fetch or fetch_url,
        retry_wait=0.0 if fetch else 3.0,
    )
    token = (env.get("APIFY_TOKEN") or "").strip() or None
    dump_rows = env.get("MF_DUMP_RAW") == "1"
    posts, x_status = collect_posts_safely(config.accounts, settings, now, token, run_actor, dump_rows)
    raw_rows = x_status.pop("raw_rows", None)
    if token is None and config.accounts and env.get("TOKEN_SAVED_AS_VARIABLE") == "true":
        x_status["error"] = (
            "The Apify token was saved as a repository variable. Delete the variable and save it "
            "as a repository secret named APIFY_TOKEN instead."
        )

    stats = merge(archive, articles + posts, now, keep_days=settings["keep_days"])
    save_archive(archive_path, archive)
    items = [
        dict(item, format=xposts.post_format(item)) if item.get("kind") == "post" else item
        for item in items_newest_first(archive)
    ]

    report = {
        "generated_at": iso(now),
        "keep_days": settings["keep_days"],
        "accounts": config.accounts,
        "rejected_accounts": config.rejected_accounts,
        "feeds": feed_statuses,
        "x": x_status,
        "archive": dict(stats, total=len(items)),
    }
    page = render_page({
        "title": settings["title"],
        "generated_at": iso(now),
        "accounts": config.accounts,
        "items": items,
        "report": report,
    })

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(page, encoding="utf-8")
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    shutil.copyfile(str(archive_path), str(out_dir / "archive.json"))
    if dump_rows and raw_rows is not None:
        # Troubleshooting only: what the scraper sent, exactly as it came.
        (out_dir / "raw_sample.json").write_text(json.dumps(raw_rows, ensure_ascii=False, indent=1), encoding="utf-8")

    in_actions = env.get("GITHUB_ACTIONS") == "true"

    def warn(message: str) -> None:
        log(("::warning::" if in_actions else "warning: ") + message)

    for status in feed_statuses:
        if status["ok"]:
            log("feed  %-24s %d items" % (status["name"], status["items"]))
        else:
            warn("%s did not load: %s" % (status["name"], status["error"]))
    if x_status["ok"]:
        counts = ", ".join("@%s %d" % pair for pair in x_status["per_account"].items())
        log("posts %d kept of %d returned (%s)" % (x_status["kept"], x_status["fetched"], counts))
    else:
        warn("X posts: %s" % x_status["error"])
    for line in config.rejected_accounts:
        warn('accounts.txt: "%s" is not a valid X handle and was skipped' % line)
    log("archive: %(added)d added, %(updated)d updated, %(pruned)d aged out" % stats + ", %d kept" % len(items))

    collected_something = x_status["ok"] or any(status["ok"] for status in feed_statuses)
    if not collected_something:
        log(("::error::" if in_actions else "error: ") + "No source could be collected.")
    return 0 if collected_something else 1


def collect_posts_safely(accounts, settings, now, token, run_actor, keep_rows=False):
    if run_actor is None:
        return xposts.collect_posts(accounts, settings, now, token, keep_rows=keep_rows)
    return xposts.collect_posts(accounts, settings, now, token, run=run_actor, keep_rows=keep_rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="morning_feed", description="Collect the morning feed and build the page.")
    parser.add_argument("--root", default=".", help="folder holding accounts.txt, feeds.json and settings.json")
    parser.add_argument("--data", default=None, help="folder for archive.json (default: <root>/data)")
    parser.add_argument("--out", default=None, help="folder for the built page (default: <root>/site)")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        return run(root, Path(args.data) if args.data else root / "data", Path(args.out) if args.out else root / "site")
    except ConfigError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
