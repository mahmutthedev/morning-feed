"""The archive: every item from the last few days, kept between runs as one JSON file."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import List

from .dates import iso, parse_date

SEEN_DAYS = 400  # how long an id is remembered after its item has aged out
LATE_AFTER = timedelta(hours=48)  # an article that turns up this long after its date counts as late


def _empty() -> dict:
    return {"version": 1, "items": {}, "seen": {}, "sources": {}}


def load_archive(path: Path) -> dict:
    """Read the archive. A missing or unreadable file means starting from empty."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return _empty()
    seen = data.get("seen")
    sources = data.get("sources")
    return {"version": 1, "items": data["items"], "seen": seen if isinstance(seen, dict) else {},
            "sources": sources if isinstance(sources, dict) else {}}


def save_archive(path: Path, archive: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(archive, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")


def _when(item: dict):
    """Where the item belongs in the feed: when it surfaced if it turned up late, else its date."""
    return (parse_date(item.get("surfaced")) or parse_date(item.get("published"))
            or parse_date(item.get("first_seen")))


def merge(archive: dict, items: List[dict], now: datetime, keep_days: int = 14) -> dict:
    """Add new items, refresh known ones, drop what is older than keep_days."""
    cutoff = now - timedelta(days=keep_days)
    stored = archive["items"]
    seen = archive["seen"]
    stats = {"added": 0, "updated": 0, "pruned": 0}
    # Sources that were already being read before this update. A new article from one of them
    # dated days ago was back-dated by its feed (Google DeepMind does this), so it is placed at
    # the moment it appeared instead of sinking below everything already read.
    sources = archive.setdefault("sources", {})
    known_sources = set(sources) | {entry.get("source") for entry in stored.values() if entry.get("kind") == "article"}

    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        item_id = item["id"]
        if item_id in stored:
            first_seen = stored[item_id].get("first_seen") or iso(now)
            refreshed = dict(item, first_seen=first_seen)
            refreshed.pop("from_page", None)
            if stored[item_id].get("surfaced"):
                refreshed["surfaced"] = stored[item_id]["surfaced"]
            stored[item_id] = refreshed
            stats["updated"] += 1
            continue
        published = parse_date(item.get("published"))
        if published is None and item_id in seen:
            continue  # an undated entry that already had its turn
        if published is None and item.get("from_page") and item.get("source") not in known_sources:
            # A source read for the first time, with no dates (a page without a feed): what is on it
            # now is its back catalogue. Remember it, and show only links that appear from now on.
            seen[item_id] = iso(now)
            continue
        if published is not None and published < cutoff:
            continue
        entry = dict(item, first_seen=iso(now))
        entry.pop("from_page", None)
        if (item.get("kind") == "article" and item.get("source") in known_sources and item_id not in seen
                and published is not None and published < now - LATE_AFTER):
            entry["surfaced"] = iso(now)
        stored[item_id] = entry
        seen[item_id] = iso(now)
        stats["added"] += 1

    for item in items:
        if isinstance(item, dict) and item.get("kind") == "article" and item.get("source"):
            sources.setdefault(item["source"], iso(now))

    for item_id in list(stored):
        moment = _when(stored[item_id])
        if moment is None or moment < cutoff:
            del stored[item_id]
            stats["pruned"] += 1

    forget_before = now - timedelta(days=SEEN_DAYS)
    for item_id in list(seen):
        if item_id in stored:
            continue
        moment = parse_date(seen[item_id])
        if moment is None or moment < forget_before:
            del seen[item_id]

    return stats


def items_newest_first(archive: dict) -> List[dict]:
    def key(item):
        moment = _when(item)
        return (iso(moment) if moment else "", item.get("id", ""))

    return sorted(archive["items"].values(), key=key, reverse=True)
