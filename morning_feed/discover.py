"""Finds what nobody told the feed about: videos, channels, people and pages.

- discover.json lists YouTube searches by topic. Each update runs them for this week's videos and keeps what many
  people watch, from any channel, so a creator nobody has listed still turns up.
- `python3 -m morning_feed.discover archive.json youtube.json` lists the names, sites and channels that keep coming up
  in the feed but are in none of its files. The daily Claude task judges them (docs/daily-brief.md, "Discovery").
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote_plus, urlsplit

from . import people as who
from . import talks, youtube
from .dates import iso, parse_date

FILE = "discover.json"
KEEP_DAYS = 8
MIN_VIEWS = 40000
MIN_SECONDS = 4 * 60
PER_SEARCH = 8


def load(path) -> List[str]:
    """The searches. A missing or broken file means none, never a failed update."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("youtube") if isinstance(data, dict) else None
    return [" ".join(row.split()) for row in rows if isinstance(row, str) and row.strip()] if isinstance(rows, list) else []


def _english(title: str) -> bool:
    letters = [char for char in title if char.isalpha()]
    return bool(letters) and sum(char.isascii() for char in letters) / len(letters) > 0.9


def _worth_it(video: dict) -> bool:
    return bool(video["published"] and video["handle"] and video["views"] >= MIN_VIEWS and video["length"] >= MIN_SECONDS and _english(video["title"])
                and not re.search(r"clips\b", video["channel"], re.IGNORECASE) and not talks.GOSSIP.search(video["title"]))


def search_topics(searches: List[str], fetch: Callable, now: datetime, previous: Optional[List[dict]] = None,
                  timeout: float = 20.0, pause: float = 0.0) -> Tuple[List[dict], dict]:
    """This week's most watched videos on each topic, plus those found before that are still recent."""
    found, errors, cutoff = {}, [], now - timedelta(days=KEEP_DAYS)
    for video in previous or []:
        published = parse_date(video.get("published")) if isinstance(video, dict) else None
        if published and published >= cutoff and video.get("id") and video.get("title") and video.get("search", "") in ["", *searches]:
            found[video["id"]] = video
    for search in searches:
        if pause:
            time.sleep(pause)
        try:
            rows = talks.parse_search(fetch("https://www.youtube.com/results?search_query=%s&sp=%s"
                                            % (quote_plus(search), talks.THIS_WEEK), timeout=timeout), now)
        except youtube.YouTubeError as problem:
            errors.append("%s: %s" % (search, problem))
            if len(errors) >= 3:
                break   # YouTube is refusing: asking on would only make it worse
            continue
        for video in sorted((video for video in rows if _worth_it(video)), key=lambda video: -video["views"])[:PER_SEARCH]:
            found[video["id"]] = talks.found_row(video, found.get(video["id"]))
            found[video["id"]]["search"] = search
    return list(found.values()), {"searched": len(searches), "found": len(found), "errors": errors}


def popular(rows, people: List[dict], known: set, handles: set, now: datetime) -> List[dict]:
    """The videos from channels he doesn't have yet, one per channel: first the most watched one of every search, then the
    second of every search and so on, so one loud topic can't fill the list."""
    out, seen = [], set()
    for row in sorted(rows or [], key=lambda row: -(row.get("views") or 0)):
        published, handle = parse_date(row.get("published")), str(row.get("handle") or "").lower()
        if row["id"] in known or handle in handles or handle in seen or not published or published < now - timedelta(days=KEEP_DAYS):
            continue
        seen.add(handle)
        out.append(dict(row, people=who.mentioned(row["title"], people, video=row["id"], channel=handle)))
    turn = {}
    for row in out:
        row["turn"] = turn[row.get("search")] = turn.get(row.get("search"), 0) + 1
    return [{key: value for key, value in row.items() if key != "turn"} for row in sorted(out, key=lambda row: row["turn"])]


def candidates(archive: dict, videos: dict, people: List[dict], accounts: List[str], sites: set, handles: set) -> Dict[str, List[str]]:
    """What keeps coming up without being in any file: X names, sites and YouTube channels, most frequent first."""
    known = {handle.lower() for handle in accounts} | {handle.lower() for row in people for handle in row["x"]}
    items = archive.get("items") or []
    items = list(items.values()) if isinstance(items, dict) else items
    names, places, channels = {}, {}, {}
    for item in items:
        if item.get("kind") == "article":
            site = (urlsplit(str(item.get("original") or item.get("url") or "")).hostname or "").replace("www.", "")
            if site and site not in sites:
                places.setdefault(site, set()).add(str(item.get("title"))[:80])
            continue
        quoted = item.get("quoted") or {}
        texts = "%s %s" % (item.get("text") or "", quoted.get("text") or "")
        for name in set(re.findall(r"(?<!\w)@(\w{2,15})", texts)) | ({quoted["handle"]} if quoted.get("handle") else set()):
            if name.lower() not in known:
                names.setdefault(name.lower(), set()).add(str(item.get("handle")))
    for video in videos.get("popular") or []:
        if str(video.get("handle") or "").lower() not in handles:
            channels.setdefault(str(video.get("handle")), []).append("%s views: %s" % (format(video.get("views") or 0, ","), video.get("title")))
    return {
        "x": ["@%s, named by %s" % (name, ", ".join(sorted(by))) for name, by in sorted(names.items(), key=lambda pair: (-len(pair[1]), pair[0])) if len(by) > 1],
        "sites": ["%s: %d articles, such as \"%s\"" % (site, len(titles), sorted(titles)[0])
                  for site, titles in sorted(places.items(), key=lambda pair: (-len(pair[1]), pair[0])) if len(titles) > 1],
        "youtube": ["@%s, %d videos, %s" % (handle, len(rows), rows[0]) for handle, rows in sorted(channels.items(), key=lambda pair: -len(pair[1]))],
    }


def main(argv: List[str]) -> int:
    if len(argv) != 2:
        print("usage: python3 -m morning_feed.discover archive.json youtube.json")
        return 2
    from .config import load_config
    root = Path(__file__).resolve().parent.parent
    config = load_config(root)
    archive, videos = (json.loads(Path(name).read_text(encoding="utf-8")) for name in argv)
    sites = {(urlsplit(str(feed.get("url") or "")).hostname or "").replace("www.", "") for feed in config.feeds}
    handles = {channel["handle"].lower() for channel in config.channels + config.talks}
    found = candidates(archive, videos, who.load(root / who.FILE), config.accounts, sites, handles)
    for title, key in (("X names more than one followed account mentions", "x"), ("Sites that aggregators linked more than once", "sites"),
                       ("Channels with popular videos this week", "youtube")):
        print("%s:\n%s\n" % (title, "\n".join("- " + line for line in found[key][:40]) or "- none"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
