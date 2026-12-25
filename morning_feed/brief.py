"""brief.json: the day's stories and ideas for the New tab, written by a scheduled Claude task.

The rules for writing it are in docs/daily-brief.md. The brief may only point at items that are in
the feed: "a:…" and "x:…" ids, and "v:<YouTube id>" for videos. Entries that point at nothing are
dropped, and links are always built from the item, never from the brief. The one exception is
"finds": things the writer found by searching because no source carried them, each with its own link.

    python3 -m morning_feed.brief check ARCHIVE YOUTUBE [BRIEF]   # run before committing
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Set

from .dates import iso, parse_date

FILE = "brief.json"
LIMITS = {"stories": 25, "also": 15, "videos": 3, "writing": 3}   # stories: as many as matter, 25 is only a safety net
FINDS = 8
READ_LIMIT = 900
FORMATS = ("Post", "Newsletter", "Essay")


def load(path) -> Optional[dict]:
    """The brief, or None when it is missing or broken."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _text(entry: dict, key: str, limit: int) -> str:
    value = entry.get(key)
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1].rsplit(" ", 1)[0] + "…"


def _dates(entry: dict) -> dict:
    """When the news came out, if its sources don't show it, and when it really happened, in words."""
    out = {}
    value = parse_date(entry.get("came_out")) if isinstance(entry.get("came_out"), str) else None
    if value:
        out["came_out"] = iso(value)
    if _text(entry, "happened", 60):
        out["happened"] = _text(entry, "happened", 60)
    return out


def _entries(data: dict, key: str) -> List[dict]:
    rows = data.get(key)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _sources(entry: dict, known: Set[str]) -> List[dict]:
    """[{"id", "note"}] for the items that exist, each once."""
    out, seen = [], set()
    for row in _entries(entry, "sources"):
        ref = row.get("id")
        if isinstance(ref, str) and ref in known and ref not in seen:
            seen.add(ref)
            out.append({"id": ref, "note": _text(row, "note", 140)})
    return out[:14]


def _finds(data: dict) -> List[dict]:
    """What the sources missed: a title, an https link, where it is, who it is from and why it matters."""
    out = []
    for row in _entries(data, "finds"):
        url = row.get("url") if isinstance(row.get("url"), str) else ""
        find = {"title": _text(row, "title", 140), "url": url.strip(), "from": _text(row, "from", 60), "why": _text(row, "why", 320), **_dates(row)}
        if find["title"] and find["why"] and re.match(r"^https://[^\s/]+\.[^\s]+$", find["url"]) and find["url"] not in [o["url"] for o in out]:
            out.append(find)
    return out


def check(data: Optional[dict], item_ids: Set[str], video_ids: Set[str]) -> Optional[dict]:
    """The brief with only known fields, sensible lengths and sources that exist. None if nothing is left."""
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    if not all(isinstance(data.get(key), str) and re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", data[key])
               for key in ("written_at", "covers_until")):
        return None
    videos = {"v:" + ref for ref in video_ids}
    item_ids = set(item_ids) | videos   # a video can be the source of a story too
    out = {"written_at": data["written_at"], "covers_until": data["covers_until"],
           "stories": [], "also": [], "videos": [], "writing": [], "pattern": None, "finds": _finds(data)[:FINDS],
           "skip_talks": [ref for ref in data.get("skip_talks") or [] if ref in videos] if isinstance(data.get("skip_talks"), list) else []}

    for row in _entries(data, "stories"):
        story = {"id": _text(row, "id", 60), "headline": _text(row, "headline", 120), "what": _text(row, "what", 420),
                 "why": _text(row, "why", 260), "caveat": _text(row, "caveat", 260), "sources": _sources(row, item_ids), **_dates(row)}
        if story["headline"] and story["what"] and story["sources"]:
            out["stories"].append(story)
    for row in _entries(data, "also"):
        line = {"line": _text(row, "line", 160), "sources": _sources(row, item_ids)[:1], **_dates(row)}
        if line["line"] and line["sources"]:
            out["also"].append(line)
    for row in _entries(data, "videos"):
        words = [w.strip()[:40] for w in row.get("words") or [] if isinstance(w, str) and len(w.strip()) > 2] \
            if isinstance(row.get("words"), list) else []
        idea = {"title": _text(row, "title", 120), "angle": _text(row, "angle", 320), "why_now": _text(row, "why_now", 240),
                "risk": _text(row, "risk", 260), "story": _text(row, "story", 60), "words": words[:5],
                "like": row.get("like") if row.get("like") in videos else None, "sources": _sources(row, item_ids)}
        if idea["title"] and idea["angle"] and idea["sources"]:
            out["videos"].append(idea)
    for row in _entries(data, "writing"):
        idea = {"claim": _text(row, "claim", 160), "angle": _text(row, "angle", 320), "why_now": _text(row, "why_now", 240),
                "objection": _text(row, "objection", 260), "check": _text(row, "check", 260), "story": _text(row, "story", 60),
                "format": row.get("format") if row.get("format") in FORMATS else "Post", "sources": _sources(row, item_ids)}
        if idea["claim"] and idea["angle"] and idea["sources"]:
            out["writing"].append(idea)
    pattern = data.get("pattern")
    if isinstance(pattern, dict):
        examples = [ref for ref in pattern.get("videos") or [] if ref in videos] if isinstance(pattern.get("videos"), list) else []
        text = _text(pattern, "text", 260)
        if text and len(examples) >= 2:
            out["pattern"] = {"text": text, "videos": examples[:6]}

    for key, limit in LIMITS.items():
        out[key] = out[key][:limit]
    if not out["finds"] and not any(out[key] for key in LIMITS):
        return None
    reads = data.get("reads") if isinstance(data.get("reads"), dict) else {}
    out["reads"] = {ref: _text(reads, ref, READ_LIMIT) for ref in references(out) if _text(reads, ref, READ_LIMIT)}
    return out


def references(checked: dict) -> List[str]:
    """Every item and video id a checked brief points at, each once."""
    refs = [source["id"] for key in LIMITS for row in checked[key] for source in row["sources"]]
    refs += [row["like"] for row in checked["videos"] if row["like"]]
    refs += checked["pattern"]["videos"] if checked["pattern"] else []
    return list(dict.fromkeys(refs))


# ---------- for the writer: what the page would drop, and claims the sources don't carry ----------

def _plain(text) -> str:
    text = html.unescape(str(text or "")).translate(str.maketrans("“”’‘‑–", "\"\"''--"))
    return " ".join(text.lower().split())


def _item_text(item: dict) -> str:
    parts = [item.get("title"), item.get("views"), item.get("summary"), item.get("text"), item.get("published")]
    for key in ("quoted", "card", "article"):
        nested = item.get(key)
        if isinstance(nested, dict):
            parts += [nested.get(name) for name in ("text", "title", "description", "preview")]
    return _plain(" ".join(str(part) for part in parts if part))


def problems(data: Optional[dict], items: dict, videos: dict) -> List[str]:
    """Why this brief should not be committed yet. items and videos are keyed by id."""
    checked = check(data, set(items), set(videos))
    if checked is None:
        return ["the brief is empty, or version, written_at or covers_until is wrong"]
    found = []
    items = dict({"v:" + ref: video for ref, video in videos.items()}, **items)
    if len(data.get("finds") or []) != len(checked["finds"]):
        found.append("finds: %d written, only %d would show (limit %d; each needs a title, a why and an https url of its own)"
                     % (len(data.get("finds") or []), len(checked["finds"]), FINDS))
    known = {str(url).rstrip("/") for item in items.values() for url in (item.get("url"), item.get("original")) if url}
    for number, row in enumerate(checked["finds"], 1):
        if row["url"].rstrip("/") in known:
            found.append("finds %d: the feed already has this, so make it a source of a story instead" % number)
        if not row.get("came_out"):
            found.append("finds %d: needs came_out, the day it came out" % number)
        elif row["came_out"] > str(data.get("written_at")):
            found.append("finds %d: came_out is in the future" % number)
        if any(value.endswith("…") for value in (row["title"], row["why"], row["from"])):
            found.append("finds %d: a text is too long and would be cut" % number)
    reads = data.get("reads") if isinstance(data.get("reads"), dict) else {}   # what the articles say, so evidence too
    for key, limit in LIMITS.items():
        written = len(data.get(key) or [])
        if written != len(checked[key]):
            found.append("%s: %d written, only %d would show (limit %d; each needs its texts and a source in the feed)"
                         % (key, written, len(checked[key]), limit))
        for number, row in enumerate(_entries(data, key), 1):
            where = "%s %d" % (key, number)
            refs = [s.get("id") for s in _entries(row, "sources")]
            for ref in refs:
                if ref not in items:
                    found.append("%s: %s is not an item shown in the feed" % (where, ref))
            if row.get("came_out"):
                came_out = _dates(row).get("came_out")
                if not came_out:
                    found.append("%s: came_out must be a day (2026-12-21) or a time (2026-12-21T19:36:00Z)" % where)
                elif came_out > str(data.get("written_at")):
                    found.append("%s: came_out is in the future" % where)
            if row.get("like") and str(row["like"])[2:] not in videos:
                found.append("%s: %s is not a known video" % (where, row["like"]))
            body = " ".join(_item_text(items[ref]) + " " + _plain(str(reads.get(ref) or "")) for ref in refs if ref in items)
            fields = [("text", v) for k, v in row.items() if isinstance(v, str) and k not in ("id", "story", "like", "format", "came_out", "happened")]
            fields += [("note", s.get("note") or "") for s in _entries(row, "sources")]
            shown = checked[key][number - 1] if len(checked[key]) >= number else {}
            for name, value in shown.items():
                if isinstance(value, str) and value.endswith("…"):
                    found.append("%s: %s is too long and would be cut" % (where, name))
            for _, value in fields:
                plain = _plain(value)
                for quote in re.findall(r'"([^"]{4,})"', plain):
                    if quote.strip(" .,") not in body:
                        found.append('%s: the quotation "%s" is not in its sources' % (where, quote))
                if key == "videos" and value == row.get("title"):
                    continue  # a working title may count its own examples
                for number_text in re.findall(r"\d[\d.,]*\d|\d{2,}", plain):
                    if number_text.strip(".,") not in body:
                        found.append("%s: the number %s is not in its sources" % (where, number_text))
    for ref, text in reads.items():
        if ref not in items or not ref.startswith("a:"):
            found.append("reads: %s is not an article shown in the feed" % ref)
        elif len(" ".join(str(text).split())) > READ_LIMIT:
            found.append("reads: %s is longer than %d characters" % (ref, READ_LIMIT))
    return list(dict.fromkeys(found))


def unread(data: dict, items: dict) -> List[str]:
    """Articles in the brief without a summary of their own. Fine when the page can't be opened."""
    checked = check(data, set(items), set())
    refs = references(checked) if checked else []
    return [ref for ref in refs if ref.startswith("a:") and ref not in checked["reads"]]


def _main(argv: List[str]) -> int:
    if len(argv) not in (3, 4) or argv[0] != "check":
        print(__doc__, file=sys.stderr)
        return 2
    from .curate import visible
    archive = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    listed = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
    channels = [channel for channel in listed.get("channels") or [] if not channel.get("error")]
    items = {key: item for key, item in archive["items"].items() if visible(item)}
    videos = {video["id"]: video for channel in channels for video in channel.get("videos") or [] if video.get("id")}
    # Interviews and talks count when the page shows them, by the same rules as the page.
    from . import people, talks
    from .config import parse_channels
    root = Path(argv[3]).parent if len(argv) == 4 else Path(".")
    try:
        settings = parse_channels(json.loads((root / "talks.json").read_text(encoding="utf-8")), "talks.json")
    except (OSError, ValueError):
        settings = []
    when = parse_date(listed.get("generated_at"))
    if when:
        for video in talks.shown(listed.get("talks"), listed.get("finds"), settings, people.load(root / people.FILE), set(videos), when):
            videos[video["id"]] = video
        from .discover import popular
        for video in popular(listed.get("popular"), [], set(videos), set(), when):
            videos[video["id"]] = video
    found = problems(load(argv[3] if len(argv) == 4 else FILE), items, videos)
    for line in found:
        print("- " + line)
    print("%d things to fix" % len(found) if found else "The brief is ready.")
    if not found:
        for ref in unread(load(argv[3] if len(argv) == 4 else FILE), items):
            print("  no summary yet: %s %s" % (ref, items[ref].get("original") or items[ref].get("url")))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
