"""The noise filter: hides X posts that add no value.

The verdicts are written by Claude, by a scheduled task, into verdicts.json at the top of the
repository: {"posts": {"x:123": {"keep": false, "why": "TV show"}}}. The rules it follows are in
docs/noise-filter.md. Every update applies the file; posts without a verdict are shown.

    python3 -m morning_feed.curate pending ARCHIVE VERDICTS         # posts that need a verdict, as JSON
    python3 -m morning_feed.curate add ARCHIVE VERDICTS NEW_FILE    # add verdicts, drop ones for old posts
"""

from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path
from typing import Iterable, List


def _clip(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _host(url) -> str:
    try:
        host = urllib.parse.urlparse(str(url or "")).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _posts(archive: dict) -> List[dict]:
    items = archive.get("items") or {}
    return [item for item in items.values() if isinstance(item, dict) and item.get("kind") == "post"]


def load_verdicts(path) -> dict:
    """id -> {"keep": bool, "why": str}. A missing or broken file means no verdicts."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        posts = data.get("posts")
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(posts, dict):
        return {}
    return {
        str(key): {"keep": value["keep"], "why": _clip(value.get("why"), 80)}
        for key, value in posts.items()
        if isinstance(value, dict) and isinstance(value.get("keep"), bool)
    }


def apply(archive: dict, verdicts: dict) -> dict:
    """Marks each post with its verdict. Returns what happened, for the report."""
    judged = waiting = 0
    for item in _posts(archive):
        verdict = verdicts.get(item.get("id"))
        if verdict:
            item["curation"] = dict(verdict)
            judged += 1
        else:
            item.pop("curation", None)
            waiting += 1
    return {"ok": True, "judged": judged, "waiting": waiting, "error": None}


def describe(item: dict) -> dict:
    """What the judge needs to see of one post."""
    entry = {"id": item.get("id"), "author": "@%s (%s)" % (item.get("handle") or "", item.get("name") or ""),
             "text": _clip(item.get("text"), 1000)}
    quoted = item.get("quoted")
    if isinstance(quoted, dict) and (quoted.get("text") or quoted.get("handle")):
        entry["quoted"] = "@%s: %s" % (quoted.get("handle") or "", _clip(quoted.get("text"), 400))
    card = item.get("card")
    if isinstance(card, dict) and card.get("title"):
        host = _host(card.get("url"))
        entry["link"] = _clip(card["title"], 150) + (" (%s)" % host if host else "")
    article = item.get("article")
    if isinstance(article, dict) and article.get("title"):
        entry["article"] = _clip(article["title"] + ". " + (article.get("preview") or ""), 400)
    media = item.get("media")
    if isinstance(media, list) and media:
        entry["media"] = "%d attached" % len(media)
    return entry


def pending(archive: dict, verdicts: dict) -> List[dict]:
    posts = [item for item in _posts(archive) if item.get("id") not in verdicts]
    posts.sort(key=lambda item: str(item.get("published") or ""), reverse=True)
    return [describe(item) for item in posts]


def add(archive: dict, verdicts: dict, new: Iterable[dict]) -> dict:
    """The verdicts with the new ones added, keeping only posts still in the archive."""
    merged = dict(verdicts)
    for row in new:
        if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("keep"), bool):
            merged[row["id"]] = {"keep": row["keep"], "why": _clip(row.get("why"), 80)}
    present = {item.get("id") for item in _posts(archive)}
    return {key: merged[key] for key in sorted(merged) if key in present}


def visible(item: dict) -> bool:
    verdict = item.get("curation")
    return not (isinstance(verdict, dict) and verdict.get("keep") is False)


def shown(items: Iterable[dict]) -> List[dict]:
    return [item for item in items if visible(item)]


def hidden_summary(items: Iterable[dict]) -> List[dict]:
    """The hidden posts, newest first, so a wrong call can be spotted in Details."""
    return [
        {"handle": item.get("handle"), "text": _clip(item.get("text"), 140),
         "why": item["curation"].get("why") or "", "url": item.get("url")}
        for item in items if not visible(item)
    ]


def _main(argv: List[str]) -> int:
    if len(argv) >= 3 and argv[0] in ("pending", "add"):
        archive = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        verdicts = load_verdicts(argv[2])
        if argv[0] == "pending" and len(argv) == 3:
            print(json.dumps(pending(archive, verdicts), ensure_ascii=False, indent=1))
            return 0
        if argv[0] == "add" and len(argv) == 4:
            new = json.loads(Path(argv[3]).read_text(encoding="utf-8"))
            merged = add(archive, verdicts, new)
            hidden = sum(1 for value in merged.values() if not value["keep"])
            Path(argv[2]).write_text(json.dumps({"posts": merged}, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                                     encoding="utf-8")
            print("%d verdicts saved, %d of them hide a post; %d posts still without one"
                  % (len(merged), hidden, len(pending(archive, merged))))
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
