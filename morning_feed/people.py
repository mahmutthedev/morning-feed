"""people.json: who the people, companies and channels in the feed are, in a few words.

    {"name": "Boris Cherny", "who": "Created Claude Code and leads it at Anthropic", "x": ["bcherny"],
     "youtube": [], "also": ["Claude Code's creator"], "watch": true,
     "source": "https://…", "checked": "2026-12-25"}

"who" is shown under the name everywhere. "also" are other words that mean this person in a title.
"watch": true searches YouTube for them in every update (talks.py). "org": true
marks a company or its account, which gets a label by its handle but is not explained in texts that name it.
"videos" are the YouTube ids of interviews they are in when the title doesn't say so. "source" is where the role was
read and "checked" the day it was: people change jobs, so a label without a source is not used.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import List

from .dates import parse_date

FILE = "people.json"
WHO_LIMIT = 90
WHY_LIMIT = 200


def _words(value) -> List[str]:
    return [" ".join(word.split()) for word in value if isinstance(word, str) and word.strip()] if isinstance(value, list) else []


def problems(data) -> List[str]:
    """Why this file should not be committed yet."""
    if not isinstance(data, list):
        return ["people.json must be a list"]
    found, names, handles = [], set(), set()
    for number, row in enumerate(data, 1):
        if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip():
            found.append("entry %d needs a name" % number)
            continue
        name = row["name"]
        if name.lower() in names:
            found.append("%s is listed twice" % name)
        names.add(name.lower())
        if not isinstance(row.get("who"), str) or not row["who"].strip() or len(row["who"]) > WHO_LIMIT:
            found.append("%s needs a who of at most %d characters" % (name, WHO_LIMIT))
        if not str(row.get("source") or "").startswith("https://"):
            found.append("%s needs a source, the https page the role was read on" % name)
        if not isinstance(row.get("checked"), str) or not parse_date(row["checked"]):
            found.append("%s needs the day it was checked" % name)
        if row.get("why") is not None and (not isinstance(row["why"], str) or len(row["why"]) > WHY_LIMIT):
            found.append("%s needs a why of at most %d characters" % (name, WHY_LIMIT))
        if row.get("link") is not None and not str(row["link"]).startswith("https://"):
            found.append("%s needs an https link" % name)
        for handle in _words(row.get("x")):
            if handle.lower() in handles:
                found.append("@%s is listed twice" % handle)
            handles.add(handle.lower())
    return found


def load(path) -> List[dict]:
    """The usable entries. A missing or broken file means no labels, never a failed update."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for row in data if isinstance(data, list) else []:
        if isinstance(row, dict) and not problems([row]):
            out.append({"name": " ".join(row["name"].split()), "who": " ".join(row["who"].split()), "x": _words(row.get("x")),
                        "youtube": _words(row.get("youtube")), "also": _words(row.get("also")), "watch": row.get("watch") is True,
                        "org": row.get("org") is True, "videos": _words(row.get("videos")),
                        "why": " ".join(str(row.get("why") or "").split()), "link": str(row.get("link") or row["source"]),
                        "added": row.get("added") if parse_date(row.get("added")) else None})
    return out


def labels(people: List[dict]) -> dict:
    """{"x": {handle: who}, "youtube": {handle: who}}, handles in lower case."""
    return {kind: {handle.lower(): row["who"] for row in people for handle in row[kind]} for kind in ("x", "youtube")}


def newest(people: List[dict], now, days: int = 3) -> List[dict]:
    """Who was found lately and why they matter, for Today: the latest day first, each day in the file's order."""
    rows = [row for row in people if row.get("why") and row.get("added") and timedelta(0) <= now - parse_date(row["added"]) <= timedelta(days=days)]
    return [{key: row[key] for key in ("name", "who", "why", "link")} for row in sorted(rows, key=lambda row: row["added"], reverse=True)]


def _plain(text) -> str:
    return " ".join(str(text or "").replace("\u2019", "'").split())


def mentioned(text, people: List[dict], limit: int = 4, video: str = "", channel: str = "") -> List[dict]:
    """[{"name", "who"}] for everyone this text names, in the order they appear. For a video, also its known
    guests, without the person whose channel it is."""
    text, found = _plain(text), []
    for row in people:
        if row.get("org") or (channel and channel.lower() in [handle.lower() for handle in row["youtube"]]):
            continue
        if video and video in row.get("videos", []):
            found.append((-1, {"name": row["name"], "who": row["who"]}))
            continue
        spots = [match.start() for word in [row["name"]] + row["also"]
                 for match in [re.search(r"(?<!\w)" + re.escape(_plain(word)) + r"(?!\w)", text, re.IGNORECASE)] if match]
        if spots:
            found.append((min(spots), {"name": row["name"], "who": row["who"]}))
    return [entry for _, entry in sorted(found, key=lambda pair: pair[0])][:limit]
