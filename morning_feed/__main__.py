"""One run: collect, merge into the archive, build the page.

    python3 -m morning_feed            # reads ./accounts.txt, ./feeds.json, ./settings.json
    python3 -m morning_feed --out site --data data

The Apify token is read from the APIFY_TOKEN environment variable only.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Optional

from . import curate, discover, people, talks, topics, xapi, xposts, youtube
from .config import ConfigError, load_config
from .dates import iso, parse_date, utc_now
from .feeds import collect_feeds, fetch_url
from .newpage import add_new_page
from .site import render_page
from .store import items_newest_first, load_archive, merge, save_archive


WORKFLOW_FILE = "morning.yml"
TALKS_PER_CHANNEL = 10
VERDICTS_FILE = "verdicts.json"   # the noise filter's verdicts, written by Claude (see docs/noise-filter.md)


def update_url(env: Mapping[str, str]) -> Optional[str]:
    """Where the page's Update button goes: the workflow's "Run workflow" page on GitHub."""
    repo = env.get("GITHUB_REPOSITORY") or ""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo):
        return None
    return "https://github.com/" + repo + "/actions/workflows/" + WORKFLOW_FILE


def noise_url(env: Mapping[str, str]) -> Optional[str]:
    """Where the page sends posts marked as noise: a new GitHub issue that the noise filter task reads."""
    repo = env.get("GITHUB_REPOSITORY") or ""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo):
        return None
    return "https://github.com/" + repo + "/issues/new"


def missed_first(accounts, last_report: Path):
    """The accounts, with those Apify held back in the last update moved to the front.

    When Apify's free queue is busy it stops a run partway, so the accounts at the end of the
    list are the ones that miss out. Starting with them means no account misses twice in a row.
    """
    try:
        missed = json.loads(last_report.read_text(encoding="utf-8"))["x"]["not_checked"] or []
        missed = {str(name).lower() for name in missed}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return list(accounts)
    return [a for a in accounts if a.lower() in missed] + [a for a in accounts if a.lower() not in missed]


def run(
    root: Path,
    data_dir: Path,
    out_dir: Path,
    now: Optional[datetime] = None,
    env: Optional[Mapping[str, str]] = None,
    fetch: Optional[Callable] = None,
    run_actor: Optional[Callable] = None,
    fetch_youtube: Optional[Callable] = None,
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
    videos_path = data_dir / "youtube.json"
    previous_videos = _load_videos(videos_path)
    channels, video_status = youtube.collect_videos(
        config.channels,
        fetch=fetch_youtube or youtube.fetch_page,
        previous=previous_videos,
        limit=settings["youtube"]["videos_per_channel"],
        timeout=settings["feeds"]["timeout_seconds"],
        pause=0.0 if fetch_youtube else 1.0,
        now=now,
    )
    known_people = people.load(root / people.FILE)
    talk_channels, finds, talk_status = _collect_talks(config, known_people, videos_path, fetch_youtube, settings, now, log)
    video_status["talks"] = talk_status
    found, video_status["discover"] = _discover(root, videos_path, fetch_youtube, settings, now, log)
    videos = {"generated_at": iso(now), "channels": channels, "talks": talk_channels, "finds": finds, "popular": found}
    data_dir.mkdir(parents=True, exist_ok=True)
    videos_path.write_text(json.dumps(videos, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    verdicts = curate.load_verdicts(root / VERDICTS_FILE)
    # Article pages are only read for their pictures on GitHub, never in tests or on someone's computer.
    page_fetch = (fetch or fetch_url) if env.get("GITHUB_ACTIONS") == "true" else None

    def write_site(posts, x_status, final):
        """Writes the page. A page written before the end (final=False) leaves data/ untouched."""
        x_status["per_account"] = {handle: x_status["per_account"].get(handle, 0) for handle in config.accounts}
        target = archive if final else copy.deepcopy(archive)
        stats = merge(target, articles + posts, now, keep_days=settings["keep_days"])
        filter_status = curate.apply(target, verdicts)
        if final:
            save_archive(archive_path, target)
        all_items = items_newest_first(target)
        filter_status["hidden"] = curate.hidden_summary(all_items)
        items = curate.shown(all_items)
        report = {
            "generated_at": iso(now),
            "published_at": iso(utc_now()),
            "keep_days": settings["keep_days"],
            "accounts": config.accounts,
            "rejected_accounts": config.rejected_accounts,
            "feeds": feed_statuses,
            "x": x_status,
            "youtube": video_status,
            "filter": filter_status,
            "archive": dict(stats, total=len(all_items)),
        }
        page_data = {
            "title": settings["title"],
            "generated_at": iso(now),
            "published_at": report["published_at"],
            "accounts": config.accounts,
            "items": items,
            "videos": channels,
            "topics": topics.check(topics.load(root / topics.FILE), channels, now),
            **_people_and_talks(config, known_people, videos, now),
            "report": report,
            "update_url": update_url(env),
            "noise_url": noise_url(env),
        }
        out_dir.mkdir(parents=True, exist_ok=True)
        page = add_new_page(render_page(page_data), page_data, settings, root, data_dir, out_dir, page_fetch, log)
        (out_dir / "index.html").write_text(page, encoding="utf-8")
        (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        (out_dir / ".nojekyll").write_text("", encoding="utf-8")
        save_archive(out_dir / "archive.json", target)
        shutil.copyfile(str(videos_path), str(out_dir / "youtube.json"))
        return stats, items, filter_status

    published_early = []

    def publish_early(posts, x_status):
        """While Apify holds runs back: publish what is in so far, so the page shows progress.

        Only when more accounts are in than last time, since GitHub Pages allows about 10 builds an hour.
        """
        waiting = len(x_status.get("not_checked") or [])
        if published_early and published_early[-1] == waiting:
            return
        published_early.append(waiting)
        write_site(posts, x_status, final=False)
        command = env.get("MF_PUBLISH_SCRIPT")
        if command:
            try:
                subprocess.run(["bash", command, str(out_dir)], check=False, timeout=180)
            except (OSError, subprocess.SubprocessError) as error:
                log("could not publish the page early: %s" % error)

    token = (env.get("APIFY_TOKEN") or "").strip() or None
    dump_rows = env.get("MF_DUMP_RAW") == "1"
    order = missed_first(config.accounts, data_dir / "last_report.json")
    # X's own API is the last fill-in, only when its key was saved as the X_BEARER_TOKEN secret.
    x_token = (env.get("X_BEARER_TOKEN") or "").strip() or None
    try:
        last_x = json.loads((data_dir / "last_report.json").read_text(encoding="utf-8")).get("x") or {}
    except (OSError, ValueError, AttributeError):
        last_x = {}
    extra_sources = []
    if x_token:
        extra_sources.append(("X API", lambda wanted: xapi.collect_posts(wanted, settings, now, x_token, last_x=last_x, log=log)))
    posts, x_status = collect_posts_safely(order, settings, now, token, run_actor, dump_rows, progress=publish_early,
                                           log=log, extra_sources=extra_sources)
    for key in ("user_ids", "newest_ids"):
        # Kept for X's API next time, also for accounts it was not asked about this time.
        merged = dict(last_x.get(key) or {}) if isinstance(last_x.get(key), dict) else {}
        merged.update(x_status.get(key) or {})
        if merged:
            x_status[key] = merged
    raw_rows = x_status.pop("raw_rows", None)
    if token is None and config.accounts and env.get("TOKEN_SAVED_AS_VARIABLE") == "true":
        x_status["error"] = (
            "The Apify token was saved as a repository variable. Delete the variable and save it "
            "as a repository secret named APIFY_TOKEN instead."
        )

    if x_status.get("not_checked"):
        # The workflow starts a follow-up update for the missing accounts, up to 4 updates in a row.
        attempt = int(env.get("MF_ATTEMPT") or "1") if str(env.get("MF_ATTEMPT") or "1").isdigit() else 1
        x_status["follow_up"] = env.get("GITHUB_ACTIONS") == "true" and attempt < 4
    stats, items, filter_status = write_site(posts, x_status, final=True)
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
    if video_status["configured"]:
        if video_status["per_channel"]:
            log("videos " + ", ".join("@%s %d" % pair for pair in video_status["per_channel"].items()))
        if video_status.get("error"):
            warn("YouTube: %s" % video_status["error"])
    for line in config.rejected_accounts:
        warn('accounts.txt: "%s" is not a valid X handle and was skipped' % line)
    log("noise filter: %d posts hidden, %d still without a verdict" % (len(filter_status["hidden"]), filter_status["waiting"]))
    log("archive: %(added)d added, %(updated)d updated, %(pruned)d aged out" % stats + ", %d kept" % len(items))

    collected_something = x_status["ok"] or video_status["ok"] or any(status["ok"] for status in feed_statuses)
    if not collected_something:
        log(("::error::" if in_actions else "error: ") + "No source could be collected.")
    return 0 if collected_something else 1


def refilter(root: Path, data_dir: Path, out_dir: Path, env: Optional[Mapping[str, str]] = None, log: Callable = print) -> int:
    """Rebuilds the page from the last update with the current verdicts.json, collecting nothing.

    data_dir holds the last update's archive.json, youtube.json and last_report.json (from gh-pages).
    """
    env = os.environ if env is None else env
    root, data_dir, out_dir = Path(root), Path(data_dir), Path(out_dir)
    config = load_config(root)
    archive = load_archive(data_dir / "archive.json")
    if not archive["items"]:
        log("refilter: no archive from the last update, nothing to rebuild")
        return 1
    try:
        report = json.loads((data_dir / "last_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    if not isinstance(report, dict):
        report = {}
    filter_status = curate.apply(archive, curate.load_verdicts(root / VERDICTS_FILE))
    all_items = items_newest_first(archive)
    filter_status["hidden"] = curate.hidden_summary(all_items)
    report["filter"] = filter_status
    report["published_at"] = iso(utc_now())
    generated = report.get("generated_at") or report["published_at"]
    channels = _load_videos(data_dir / "youtube.json")
    videos = {key: _load_videos(data_dir / "youtube.json", key) for key in ("channels", "talks", "finds", "popular")}
    page_data = {
        "title": config.settings["title"],
        "generated_at": generated,
        "published_at": report["published_at"],
        "accounts": config.accounts,
        "items": curate.shown(all_items),
        "videos": channels,
        "topics": topics.check(topics.load(root / topics.FILE), channels, utc_now()),
        **_people_and_talks(config, people.load(root / people.FILE), videos, parse_date(generated) or utc_now()),
        "report": report,
        "update_url": update_url(env),
        "noise_url": noise_url(env),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    page = add_new_page(render_page(page_data), page_data, config.settings, root, data_dir, out_dir,
                        fetch_url if env.get("GITHUB_ACTIONS") == "true" else None, log)
    (out_dir / "index.html").write_text(page, encoding="utf-8")
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    save_archive(out_dir / "archive.json", archive)
    if (data_dir / "youtube.json").exists():
        shutil.copyfile(str(data_dir / "youtube.json"), str(out_dir / "youtube.json"))
    log("noise filter: %d posts hidden, %d still without a verdict" % (len(filter_status["hidden"]), filter_status["waiting"]))
    return 0


def _collect_talks(config, known_people, videos_path: Path, fetch_youtube, settings, now, log):
    """Interviews and talks (talks.py). Whatever goes wrong here must not cost the update anything else."""
    before = {key: _load_videos(videos_path, key) for key in ("talks", "finds")}
    if not config.talks:
        return [], [], {"configured": False}
    pause = 0.0 if fetch_youtube else 1.0
    fetch, timeout = fetch_youtube or youtube.fetch_page, settings["feeds"]["timeout_seconds"]
    try:
        channels, status = youtube.collect_videos(config.talks, fetch=fetch, previous=before["talks"], limit=TALKS_PER_CHANNEL,
                                                  timeout=timeout, pause=pause, now=now, max_watch_pages=0)
        finds, search = talks.search_people(known_people, fetch, now, before["finds"], timeout, pause)
    except Exception as error:
        log("warning: interviews and talks were not refreshed: %s: %s" % (type(error).__name__, error))
        return before["talks"], before["finds"], {"configured": True, "error": type(error).__name__}
    return channels, finds, {"configured": True, "ok": status["ok"], "failed": status["failed"], "search": search}


def _discover(root: Path, videos_path: Path, fetch_youtube, settings, now, log):
    """Popular videos from channels nobody has listed (discover.py). A failure keeps the last ones."""
    before, searches = _load_videos(videos_path, "popular"), discover.load(root / discover.FILE)
    try:
        return discover.search_topics(searches, fetch_youtube or youtube.fetch_page, now, before,
                                      settings["feeds"]["timeout_seconds"], 0.0 if fetch_youtube else 1.0)
    except Exception as error:
        log("warning: the topic searches failed: %s: %s" % (type(error).__name__, error))
        return before, {"error": type(error).__name__}


def _people_and_talks(config, known_people, videos: dict, now) -> dict:
    """What both pages need to say who somebody is and to list interviews and talks."""
    followed = {video.get("id") for channel in videos["channels"] for video in channel.get("videos") or []}
    shown = talks.shown(videos["talks"], videos["finds"], config.talks, known_people, followed, now)
    handles = {channel["handle"].lower() for channel in config.channels + config.talks}
    return {"people": people.labels(known_people), "known_people": known_people, "talks": shown,
            "popular": discover.popular(videos.get("popular"), known_people, followed | {row["id"] for row in shown}, handles, now)}


def _load_videos(path: Path, key: str = "channels"):
    """The channel lists from the last update, kept when YouTube can't be reached."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    channels = saved.get(key) if isinstance(saved, dict) else None
    return channels if isinstance(channels, list) else []


def collect_posts_safely(accounts, settings, now, token, run_actor, keep_rows=False, progress=None, log=print,
                         extra_sources=None):
    extra = {"progress": progress, "log": log, "extra_sources": extra_sources}
    if run_actor is not None:
        # Tests stand in for the scraper; they also must not wait for real.
        extra.update(run=run_actor, sleep=lambda seconds: None)
    return xposts.collect_from_sources(accounts, settings, now, token, keep_rows=keep_rows, **extra)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="morning_feed", description="Collect the morning feed and build the page.")
    parser.add_argument("--root", default=".", help="folder holding accounts.txt, feeds.json and settings.json")
    parser.add_argument("--data", default=None, help="folder for archive.json (default: <root>/data)")
    parser.add_argument("--out", default=None, help="folder for the built page (default: <root>/site)")
    parser.add_argument("--refilter", action="store_true", help="only rebuild the page from the last update with verdicts.json")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        if args.refilter:
            return refilter(root, Path(args.data) if args.data else root / "data", Path(args.out) if args.out else root / "site")
        return run(root, Path(args.data) if args.data else root / "data", Path(args.out) if args.out else root / "site")
    except ConfigError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
