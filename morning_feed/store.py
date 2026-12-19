"""The archive: every item from the last few days, kept between runs as one JSON file."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import List

from .dates import iso, parse_date

SEEN_DAYS = 400  # how long an id is remembered after its item has aged out


def _empty() -> dict:
    return {"version": 1, "items": {}, "seen": {}}


def load_archive(path: Path) -> dict:
    """Read the archive. A missing or unreadable file means starting from empty."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return _empty()
    seen = data.get("seen")
    return {"version": 1, "items": data["items"], "seen": seen if isinstance(seen, dict) else {}}


def save_archive(path: Path, archive: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(archive, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")


def _when(item: dict):
    return parse_date(item.get("published")) or parse_date(item.get("first_seen"))


def merge(archive: dict, items: List[dict], now: datetime, keep_days: int = 14) -> dict:
    """Add new items, refresh known ones, drop what is older than keep_days."""
    cutoff = now - timedelta(days=keep_days)
    stored = archive["items"]
    seen = archive["seen"]
    stats = {"added": 0, "updated": 0, "pruned": 0}

    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        item_id = item["id"]
        if item_id in stored:
            old = stored[item_id]
            first_seen = old.get("first_seen") or iso(now)
            stored[item_id] = dict(item, first_seen=first_seen)
            # The noise filter's verdict stays with the post while its text is unchanged.
            if "curation" in old and "curation" not in item and old.get("text") == item.get("text"):
                stored[item_id]["curation"] = old["curation"]
            stats["updated"] += 1
            continue
        published = parse_date(item.get("published"))
        if published is None and item_id in seen:
            continue  # an undated entry that already had its turn
        if published is not None and published < cutoff:
            continue
        stored[item_id] = dict(item, first_seen=iso(now))
        seen[item_id] = iso(now)
        stats["added"] += 1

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
