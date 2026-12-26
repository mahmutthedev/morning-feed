"""What viewers ask for: well-liked comments under outliers that ask for something the video didn't cover.

radar.py reads the most popular comments of the outliers and of the followed channels' new videos, straight from YouTube's
own page data. Only comments that ask for something and that others liked are kept, without the name of the writer.
Claude sorts them into demand.json, in its own words (docs/video-topics.md). The page shows those, never the comments themselves.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set

from . import youtube
from .dates import iso, parse_date

FILE = "demand.json"
URL = "https://www.youtube.com/youtubei/v1/next?prettyPrint=false"
PAGES = 4                  # of 20 comments, the most popular first
MIN_LIKES = 5
KEEP_DAYS = 60
AGAIN_DAYS = 6             # the likes on a video's comments are looked at again after this long
MAX_AGE_DAYS = 45
MAX_AGE_DAYS_LISTED = 180 # the followed YouTubers' outliers
MAX_SECONDS = 10 * 60

# Asking for something: whether it works elsewhere, how to do a part of it, or for another video.
_ASK = re.compile(r"\b(?:do(?:es)?|will|would|can|could) (?:this|it|these|that) (?:also )?(?:work|run|support|do|be (?:used|done))|\b(?:can|could|would|will) (?:you|u) (?:please |pls |also |maybe )?(?:make|do|show|explain|create|cover|teach|try|test|share|add|compare|upload)|"
                  r"\b(?:please|pls|plz) (?:make|do|show|explain|create|cover|teach|try|test|share|add|compare|upload)|\bi wish (?:there|you|this|it|someone)|\bwould love (?:to see|a|an|if)|\b(?:need|want) (?:a |an )?(?:tutorial|video|version|course|guide|part)|"
                  r"\b(?:tutorial|video|version|guide) (?:on|for|about|with) .+\?|\bwhat about\b.*\?|\bhow (?:do|can|could|would|did|to|much|long|about)\b.*\?|\bis (?:there|it possible|this possible)\b.*\?|\b(?:which|what) .*\b(?:use|need|software|app|tool|model|plan|cost)\b.*\?|"
                  r"\b(?:on|in|with|for|without) (?:a |an |my |the )?[\w .+-]{2,30}\?", re.IGNORECASE)
_NOT = re.compile(r"https?://|www\.|\bmy channel\b|\bwho(?:'s| is| else)?\b.*\b(?:watching|here)\b|\b(?:telegram|whatsapp)\b|\bfirst\?|, right\?|\bsub(?:scribe)? (?:to|back)\b", re.IGNORECASE)


def asks(text: str) -> bool:
    return bool(4 <= len(text.split()) <= 90 and not _NOT.search(text) and _ASK.search(text)) or bool(re.fullmatch(r"\s*what about [\w .+-]{2,40}\?\s*", text, re.IGNORECASE))


def _tokens(node) -> List[str]:
    if isinstance(node, dict):
        own = [node["continuationCommand"]["token"]] if isinstance(node.get("continuationCommand"), dict) and node["continuationCommand"].get("token") else []
        return own + [token for value in node.values() for token in _tokens(value)]
    return [token for value in node for token in _tokens(value)] if isinstance(node, list) else []


def _sections(node) -> List[dict]:
    if isinstance(node, dict):
        if node.get("sectionIdentifier") == "comment-item-section":
            return [node]
        return [found for value in node.values() for found in _sections(value)]
    return [found for value in node for found in _sections(value)] if isinstance(node, list) else []


def _payloads(node) -> List[dict]:
    if isinstance(node, dict):
        own = [node["commentEntityPayload"]] if isinstance(node.get("commentEntityPayload"), dict) else []
        return own + [found for value in node.values() for found in _payloads(value)]
    return [found for value in node for found in _payloads(value)] if isinstance(node, list) else []


def _more(node) -> Optional[str]:
    """The next page of comments. The replies of each comment carry tokens too, inside its own thread."""
    if isinstance(node, dict):
        if isinstance(node.get("continuationItemRenderer"), dict):
            return next(iter(_tokens(node["continuationItemRenderer"])), None)
        found = (_more(value) for key, value in node.items() if key not in ("commentThreadRenderer", "commentRepliesRenderer"))
    elif isinstance(node, list):
        found = (_more(value) for value in node)
    else:
        return None
    return next((token for token in found if token), None)


def read(ref: str, post: Callable, client: dict, pages: int = PAGES, pause: float = 0.0) -> List[dict]:
    """The most popular comments of a video: id, likes and text."""
    context = {"context": {"client": client}}
    token = next(iter(_tokens(_sections(post(URL, dict(context, videoId=ref))))), None)
    rows, seen = [], set()
    for _ in range(pages):
        if not token:
            break
        if pause:
            time.sleep(pause)
        page = post(URL, dict(context, continuation=token))
        for payload in _payloads(page):
            info, bar = payload.get("properties") or {}, payload.get("toolbar") or {}
            name, text = info.get("commentId"), str((info.get("content") or {}).get("content") or "")
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name) and text and name not in seen:
                seen.add(name)
                rows.append({"id": name, "likes": youtube.parse_count(str(bar.get("likeCountNotliked") or "")) or 0, "text": " ".join(re.sub(r"@[\w.-]+", "", text).split())})
        token = _more(page)
    return rows


def client_of(page: bytes) -> dict:
    """What YouTube's own page says it is, from any channel page."""
    text = page.decode("utf-8", errors="replace")
    version, visitor = re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"', text), re.search(r'"visitorData":"([^"]+)"', text)
    client = {"clientName": "WEB", "clientVersion": version.group(1) if version else "2.20261201.00.00", "hl": "en", "gl": "US"}
    return dict(client, visitorData=visitor.group(1)) if visitor else client


def collect(state: dict, videos: List[dict], post: Callable, client: dict, now: datetime, pause: float = 0.0,
            log: Callable = print, clock: Callable = time.monotonic) -> dict:
    """Reads the comments of videos (the most important first) and keeps the asks in state["asked"]."""
    start, refused, done = clock(), 0, 0
    last, kept = state.setdefault("comments", {}), {row["id"]: row for row in state.get("asked") or []}

    def age(when):
        date = parse_date(when)
        return (now - date) / timedelta(days=1) if date else 999
    for video in sorted((video for video in videos if age(last.get(video["id"])) >= AGAIN_DAYS), key=lambda video: video["id"] in last):   # never read before anything read again
        if refused >= 5 or clock() - start > MAX_SECONDS:
            break
        try:
            rows = read(video["id"], post, client, PAGES, pause)
            refused = 0
        except youtube.YouTubeError as error:
            refused += 1
            log("warning: comments of %s: %s" % (video["id"], error))
            continue
        done += 1
        last[video["id"]] = iso(now)
        for row in rows:
            if row["likes"] >= MIN_LIKES and asks(row["text"]):
                kept[row["id"]] = {"id": row["id"], "video": video["id"], "title": video["title"], "likes": row["likes"], "text": row["text"][:300], "at": iso(now)}
    state["asked"] = sorted((row for row in kept.values() if age(row["at"]) <= KEEP_DAYS), key=lambda row: -row["likes"])
    state["comments"] = {ref: when for ref, when in last.items() if age(when) <= KEEP_DAYS}
    log("comments of %d videos read, %d asks kept, %d s" % (done, len(state["asked"]), clock() - start))
    return {"videos": done, "asks": len(state["asked"]), "complete": refused < 5}


# ---------- demand.json ----------

def demand(data: dict, asked: List[dict], videos: List[dict]) -> List[dict]:
    """What the page shows: each ask with its likes under all videos, and the videos that already answer it."""
    known = {row["id"]: row for row in asked}
    out = []
    for ask in data.get("asks") or []:
        rows = sorted((known[ref] for ref in ask.get("comments") or [] if ref in known), key=lambda row: -row["likes"])
        if not rows:
            continue
        match = re.compile(ask["match"], re.IGNORECASE) if ask.get("match") else None
        made = sorted((video for video in videos if match and match.search(video["title"])), key=lambda video: -(video.get("times") or 0))
        out.append({"id": ask["id"], "ask": ask["ask"], "topic": ask["topic"], "make": ask["make"], "likes": sum(row["likes"] for row in rows),
                    "videos": list(dict.fromkeys(row["video"] for row in rows)), "comment": [rows[0]["video"], rows[0]["id"]], "made": [video["id"] for video in made[:3]]})
    return sorted(out, key=lambda row: -row["likes"])


def waiting(data: dict, asked: List[dict]) -> List[dict]:
    done = set(data.get("skip") or []) | {ref for ask in data.get("asks") or [] for ref in ask.get("comments") or []}
    return [row for row in asked if row["id"] not in done]


def problems(data: dict, topics: Set[str]) -> List[str]:
    if data.get("version") != 1 or not isinstance(data.get("asks"), list) or not isinstance(data.get("skip"), list):
        return ["demand.json is missing or broken"]
    found, seen = [], set()
    for ask in data["asks"]:
        name = ask.get("id")
        if not name or name in seen or not ask.get("ask") or not ask.get("make") or not ask.get("comments"):
            found.append("ask %s: needs its own id, ask, make and comments" % name)
        if ask.get("topic") not in topics:
            found.append("ask %s: unknown topic %s" % (name, ask.get("topic")))
        if len(str(ask.get("ask"))) > 90 or len(str(ask.get("make"))) > 200:
            found.append("ask %s: ask is over 90 or make is over 200 characters" % name)
        if re.search("[\u2013\u2014]", "%s %s" % (ask.get("ask"), ask.get("make"))):
            found.append("ask %s: has a dash as punctuation" % name)
        try:
            re.compile(ask.get("match") or "")
        except re.error as error:
            found.append("ask %s: match is not a valid expression (%s)" % (name, error))
        seen.add(name)
    return found
