"""The tabs Today and What to make: a second page, new.html, next to the original one.

The original page is built first and stays exactly as it was. This module then writes new.html and
adds the tabs "Today | What to make | Features | Posts | Videos | Repos" to the original, between <!--new-tab--> markers. Anything that
goes wrong here is logged and leaves the original page untouched. To switch it all off, set
"new_page": false in settings.json.

The words on the page come from brief.json, written by a scheduled Claude task (docs/daily-brief.md).
Everything that can be counted (links, dates, video scores, which channels mention a topic) is
worked out here from the collected data, never taken from the brief.
"""

from __future__ import annotations

import html
import json
import re
import statistics
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from . import brief as briefs
from . import people as who
from . import previews
from . import talks as talking
from .dates import parse_date, utc_now
from .site import embed_json

TEMPLATE = Path(__file__).with_name("template_new.html")
OPEN, CLOSE = "<!--new-tab-->", "<!--/new-tab-->"

# The feed page holds Posts, Videos and the full list of articles; any other address on it opens Today.
HEAD = OPEN + """<style>
.which { position: sticky; top: 0; z-index: 11; padding: 0.75rem 0.5rem 0.6rem; text-align: center; background: rgb(13 13 14 / 0.96); }
.which div { display: inline-flex; gap: 0.15rem; padding: 0.25rem; border-radius: 999px; background: #19191B; box-shadow: 0 0 0 1px #29292C; }
.which a { display: inline-flex; align-items: center; min-height: 2.75rem; padding: 0 min(1.25rem, 1.4vw); border-radius: 999px; color: #FFFFFF; font: 600 min(1.1rem, 3.15vw) ui-rounded, "SF Pro Rounded", system-ui, sans-serif; text-decoration: none; white-space: nowrap; }
.which a[aria-current] { background: #FFFFFF; color: #0D0D0E; }
.views, .views.stuck { position: static; background: none; box-shadow: none; -webkit-backdrop-filter: none; backdrop-filter: none; }
.hello { padding-top: 2.25rem; }
</style><script>(function () {
  if (!/^#(posts|videos|talks|topics|articles)$/.test(location.hash)) { location.replace("new.html" + location.hash); }
})();</script>""" + CLOSE
SWITCH = OPEN + """<nav class="which" aria-label="Pages"><div><a href="new.html#today">Today</a><a href="new.html#make">What to make</a><a href="new.html#features">Features</a><a href="index.html#posts">Posts</a><a href="index.html#videos">Videos</a><a href="new.html#repos">Repos</a></div></nav>""" + CLOSE

YOUNG_DAYS = 7        # a younger video is still collecting views, so a low score says nothing yet
USUAL_DAYS = 60       # older videos no longer say what is usual for the channel
MIN_FOR_USUAL = 5
POPULAR_VIDEOS = 9
FRESH_VIDEO_DAYS = 2  # how long a followed channel's new video shows on Today


def _clip(text, limit: int) -> str:
    text = " ".join(html.unescape(str(text or "")).split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def _media(rows) -> List[dict]:
    keep = ("type", "url", "video", "w", "h")
    return [{key: row.get(key) for key in keep if row.get(key)} for row in rows or []
            if isinstance(row, dict) and row.get("url")][:4]


# Hacker News puts only addresses and counts in its summaries.
_HN_LINES = re.compile(r"(?:Article URL|Comments URL): \S+|Points: \d+|# Comments: \d+")


def slim(item: dict, read: str = "", preview: Optional[dict] = None, labels: Optional[dict] = None) -> dict:
    """What the New page shows of one collected item, enough to read it without leaving."""
    labels = labels or {}
    if item.get("kind") == "post":
        out = {"id": item.get("id"), "kind": "post", "from": item.get("name") or item.get("handle"), "handle": item.get("handle"),
               "who": labels.get(str(item.get("handle")).lower()), "avatar": item.get("avatar"), "text": str(item.get("text") or "")[:6000], "url": item.get("url"),
               "date": item.get("published"), "media": _media(item.get("media")),
               "links": [{key: link.get(key) for key in ("short", "url", "display")} for link in item.get("links") or [] if isinstance(link, dict)]}
        quoted, card = item.get("quoted"), item.get("card")
        if isinstance(quoted, dict) and quoted.get("text"):
            out["quoted"] = {"from": quoted.get("name") or quoted.get("handle"), "handle": quoted.get("handle"),
                             "who": labels.get(str(quoted.get("handle")).lower()),
                             "text": str(quoted["text"])[:4000], "media": _media(quoted.get("media"))}
        if isinstance(card, dict) and card.get("title"):
            out["card"] = {key: card.get(key) for key in ("title", "description", "url", "image")}
        return out
    preview = preview or {}
    summary = " ".join(_HN_LINES.sub(" ", str(item.get("summary") or "")).split())
    return {"id": item.get("id"), "kind": "article", "from": item.get("source"), "title": _clip(item.get("title"), 300),
            "text": read or _clip(summary or preview.get("description"), 500), "read": bool(read),
            "url": item.get("original") or item.get("url"), "date": item.get("published"),
            "image": preview.get("image") or item.get("image")}   # a page's own picture is larger than a feed's


def channel_videos(channels) -> List[dict]:
    """Every video of the channels that loaded, with its channel."""
    rows = []
    for channel in channels or []:
        if not isinstance(channel, dict) or channel.get("error"):
            continue
        for video in channel.get("videos") or []:
            if isinstance(video, dict) and video.get("id") and video.get("title"):
                rows.append(dict(video, channel=channel.get("name") or channel.get("handle"), handle=channel.get("handle")))
    return rows


def score_videos(rows: List[dict], now: datetime) -> List[dict]:
    """Adds "age" in days and "score": views against what is usual for that channel.

    Usual is the median of the channel's other videos that are 7 to 60 days old. The score on the
    original page also counts videos posted hours ago, which makes new videos look like failures
    and flatters channels that post every day.
    """
    scored = []
    for row in rows:
        when = parse_date(row.get("published"))
        scored.append(dict(row, age=max(0.0, (now - when) / timedelta(days=1)) if when else None))
    for row in scored:
        others = [o["views"] for o in scored
                  if o["handle"] == row["handle"] and o["id"] != row["id"] and o["age"] is not None
                  and YOUNG_DAYS <= o["age"] <= USUAL_DAYS and isinstance(o.get("views"), int)]
        usual = statistics.median(others) if len(others) >= MIN_FOR_USUAL else 0
        row["score"] = round(row["views"] / usual, 2) if usual and isinstance(row.get("views"), int) else None
    return scored


def tile(row: dict) -> dict:
    return {
        "kind": "video", "from": row["channel"], "date": row.get("published"), "people": row.get("people") or [], "length": row.get("length"),
        "id": row["id"], "title": row["title"], "url": row.get("url"), "thumb": row.get("thumb"),
        "channel": row["channel"], "views": row.get("views"), "score": row.get("score"),
        "days": None if row.get("age") is None else int(row["age"]),
        "young": row.get("age") is not None and row["age"] < YOUNG_DAYS,
    }


def best_videos(scored: List[dict]) -> dict:
    ranked = sorted((r for r in scored if r["score"] is not None and r["age"] is not None),
                    key=lambda r: r["score"], reverse=True)
    rising = [r for r in ranked if r["age"] < YOUNG_DAYS and r["score"] >= 1.5][:3]
    proven, per_channel = [], {}
    for row in ranked:
        if not YOUNG_DAYS <= row["age"] <= USUAL_DAYS or row["score"] < 2 or per_channel.get(row["handle"], 0) >= 2:
            continue
        per_channel[row["handle"]] = per_channel.get(row["handle"], 0) + 1
        proven.append(row)
    return {"rising": [tile(r) for r in rising], "proven": [tile(r) for r in proven[:6]]}


def coverage(words: List[str], rows: List[dict]) -> Optional[dict]:
    """How many of the followed channels have one of these words in a recent title."""
    channels = {row["handle"] for row in rows}
    if not words or not channels:
        return None
    lowered = [word.lower() for word in words]
    found = {row["handle"] for row in rows if any(word in row["title"].lower() for word in lowered)}
    return {"channels": len(found), "of": len(channels), "words": words}


def devlog_sources(root: Path) -> set:
    """Names of the sources marked "devlog": true in feeds.json (Claude's changelog, the claude.dev blog)."""
    try:
        feeds = json.loads((Path(root) / "feeds.json").read_text(encoding="utf-8"))
        return {feed["name"] for feed in feeds if isinstance(feed, dict) and feed.get("devlog") is True and feed.get("name")}
    except (OSError, ValueError, TypeError, KeyError):
        return set()


def build_data(page_data: dict, brief: Optional[dict], preview: Callable[[List[dict]], dict] = lambda items: {},
               devlog: Optional[set] = None) -> dict:
    """preview takes the articles to be shown and returns {item id: {"image", "description"}}."""
    items = {item.get("id"): item for item in page_data.get("items") or [] if isinstance(item, dict)}
    now = parse_date(page_data.get("generated_at"))
    if now is None:
        raise ValueError("the update has no date")
    scored = score_videos(channel_videos(page_data.get("videos")), now)
    known = page_data.get("known_people") or []
    labels = (page_data.get("people") or {}).get("x") or {}
    for row in scored:
        row["people"] = who.mentioned(row["title"], known, video=row["id"], channel=str(row["handle"] or ""))
    talks = [dict(row, age=max(0.0, (now - parse_date(row["published"])) / timedelta(days=1))) for row in page_data.get("talks") or []]
    popular = [dict(row, age=max(0.0, (now - parse_date(row["published"])) / timedelta(days=1))) for row in page_data.get("popular") or []]
    videos = {row["id"]: row for row in popular + talks + scored}
    checked = briefs.check(brief, set(items), set(videos)) if brief else None

    cited = {}
    if checked:
        for story in checked["stories"]:
            story["people"] = who.mentioned(" ".join((story["headline"], story["what"], story["why"])), known)
        for find in checked["finds"]:
            find["people"] = who.mentioned(" ".join((find["title"], find["from"], find["why"])), known)
        for video in checked["videos"]:
            video["coverage"] = coverage(video.pop("words"), scored)
        refs = briefs.references(checked)
        found = preview([items[ref] for ref in refs if ref.startswith("a:")])
        reads = checked.pop("reads")
        for ref in refs:
            cited[ref] = tile(videos[ref[2:]]) if ref.startswith("v:") else slim(items[ref], reads.get(ref, ""), found.get(ref), labels)

    covers = parse_date(checked["covers_until"]) if checked else None
    dated = [item for item in items.values() if item.get("published")]
    newer = sum(1 for item in dated if covers and (parse_date(item.get("first_seen")) or covers) > covers)
    x = (page_data.get("report") or {}).get("x") or {}
    return {
        "title": page_data.get("title"),
        "generated_at": page_data.get("generated_at"),
        "published_at": page_data.get("published_at"),
        "brief": checked,
        "cited": cited,
        "newer": newer,
        "latest": [slim(item) for item in sorted(dated, key=lambda i: str(i["published"]), reverse=True)
                   if item.get("kind") == "article"][:8],
        # The newest dev log entries show on Today whatever the brief says, so small releases are never missed.
        "devlog": [slim(item) for item in sorted(dated, key=lambda i: str(i["published"]), reverse=True)
                   if item.get("kind") == "article" and item.get("source") in (devlog or set())][:6],
        "talks": [tile(row) for row in talking.best([row for row in talks if "v:" + row["id"] not in ((checked or {}).get("skip_talks") or [])], now)],
        "popular": [tile(row) for row in popular if "v:" + row["id"] not in ((checked or {}).get("skip_talks") or [])][:POPULAR_VIDEOS],
        "new_people": who.newest(known, now),
        "fresh": [tile(row) for row in sorted((row for row in scored if row["age"] is not None and row["age"] <= FRESH_VIDEO_DAYS),
                                              key=lambda row: row["age"])][:9],
        "youtube": best_videos(scored),
        "missing_accounts": len(x.get("not_checked") or []),
        "posts_failed": bool(x.get("configured") and not x.get("ok")),
    }


def render_new_page(data: dict) -> str:
    title = html.escape(str(data.get("title") or "Morning feed"), quote=True)
    return TEMPLATE.read_text(encoding="utf-8").replace("__PAGE_TITLE__", title).replace("__FEED_DATA__", embed_json(data))


def add_switch(page: str) -> str:
    for anchor in ("</head>", "<body>"):
        if page.count(anchor) != 1:
            raise ValueError("the original page has no single %s" % anchor)
    return page.replace("</head>", HEAD + "</head>").replace("<body>", "<body>" + SWITCH)


def add_new_page(page: str, page_data: dict, settings: dict, root: Path, data_dir: Path, out_dir: Path,
                 fetch: Optional[Callable] = None, log: Callable = print) -> str:
    """Writes new.html and returns the original page with the switch, or untouched if anything fails.

    fetch reads article pages for their preview pictures; without it only pictures already known are used.
    """
    target = Path(out_dir) / "new.html"
    if not settings.get("new_page"):
        target.unlink(missing_ok=True)
        return page
    try:
        def preview(articles: List[dict]) -> dict:
            address = {item["id"]: item.get("original") or item.get("url") for item in articles}
            cache = previews.refresh(previews.load(Path(data_dir) / previews.FILE), address.values(), fetch, utc_now(), log)
            for folder in (Path(data_dir), Path(out_dir)):
                (folder / previews.FILE).write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            images = previews.pictures(cache)
            return {ref: {"image": images.get(url), "description": (cache.get(url) or {}).get("description")}
                    for ref, url in address.items()}

        data = build_data(page_data, briefs.load(Path(root) / briefs.FILE), preview, devlog_sources(root))
        switched = add_switch(page)
        target.write_text(render_new_page(data), encoding="utf-8")
        return switched
    except Exception as error:  # the original page must come out whatever happens here
        log("warning: the New page was not built: %s: %s" % (type(error).__name__, error))
        target.unlink(missing_ok=True)
        return page
