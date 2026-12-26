"""Latest videos from the YouTube channels in youtube.json, with views and upload times.

No API key. Each channel's Videos tab is read the way a browser gets it, and the
list is taken from the data the page carries (ytInitialData): the newest 30
uploads, Shorts not included, each with a rounded view count ("5 thousand views")
and a rough age ("2 weeks ago"). The tab also gives the channel's subscriber
count and profile photo.

Exact numbers come from two other places:
- the channel's public feed: exact upload time and view count for its newest 15
  entries (Shorts included, so often fewer of the 20);
- the video's own page, read only for videos that still lack an exact upload
  time. An exact time, once known, is kept in youtube.json and never fetched again.

When the Videos tab can't be read, the feed's list is used instead. When both
fail, the list from the last update stays on the page.
"""

from __future__ import annotations

import json
import re
import statistics
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

from .dates import iso, parse_date, utc_now

MAX_BYTES = 8 * 1024 * 1024
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DATA_START = re.compile(r"""(?:var\s+ytInitialData|window\[["']ytInitialData["']\])\s*=\s*""")
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_ATOM = "{http://www.w3.org/2005/Atom}"
_MEDIA = "{http://search.yahoo.com/mrss/}"

_COUNT = re.compile(r"^\s*([\d.,]+)\s*(k|m|b|thousand|million|billion)?\b", re.IGNORECASE)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
_AGO = re.compile(r"(\d+)\s*(second|sec|minute|min|hour|hr|day|week|wk|month|mo|year|yr)s?\.?\s+ago", re.IGNORECASE)
_UNIT = {
    "second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400,
    "week": 7 * 86400, "wk": 7 * 86400, "month": 30 * 86400, "mo": 30 * 86400, "year": 365 * 86400, "yr": 365 * 86400,
}
_UPLOAD = re.compile(r'"(?:uploadDate|publishDate)"\s*:\s*"([^"]+)"')
_VIEWS = re.compile(r'"viewCount"\s*:\s*"(\d+)"')
_JS_ESCAPE = re.compile(r"\\(x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|.)", re.DOTALL)
_AVATAR_SIZE = re.compile(r"=s\d+")


class YouTubeError(Exception):
    """A channel's videos could not be fetched or read."""


def fetch_page(url: str, timeout: float = 20.0) -> bytes:
    request = urllib.request.Request(url, headers={
        "User-Agent": BROWSER,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",
        # Skips the cookie-consent page YouTube shows to some regions.
        "Cookie": "CONSENT=YES+1; SOCS=CAI",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(MAX_BYTES + 1)
            encoding = (response.headers.get("Content-Encoding") or "").lower()
    except urllib.error.HTTPError as error:
        raise YouTubeError("HTTP %d" % error.code)
    except urllib.error.URLError as error:
        raise YouTubeError("could not connect (%s)" % error.reason)
    except OSError as error:
        raise YouTubeError("could not connect (%s)" % (error or type(error).__name__))
    if len(data) > MAX_BYTES:
        raise YouTubeError("the page is larger than 8 MB")
    if encoding == "gzip" or data[:2] == b"\x1f\x8b":
        try:
            data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data, MAX_BYTES * 4)
        except zlib.error as error:
            raise YouTubeError("could not unpack the page (%s)" % error)
    return data


def parse_count(text) -> Optional[int]:
    """'12,345 views', '5 thousand views', '1.18M subscribers', 'No views' -> a whole number."""
    if not isinstance(text, str):
        return None
    if re.match(r"^\s*no\s+(views|subscribers)", text, re.IGNORECASE):
        return 0
    match = _COUNT.match(text)
    if not match:
        return None
    digits, scale = match.groups()
    try:
        if scale:
            return int(round(float(digits.replace(",", "")) * _SCALE[scale.lower()]))
        return int(digits.replace(",", "").replace(".", ""))
    except ValueError:
        return None


def _ago(text, now: datetime) -> Optional[str]:
    match = _AGO.search(text or "")
    if not match:
        return None
    return iso(now - timedelta(seconds=int(match.group(1)) * _UNIT[match.group(2).lower()]))


def _text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        if isinstance(value.get("simpleText"), str):
            return value["simpleText"].strip()
        if isinstance(value.get("content"), str):
            return value["content"].strip()
        runs = value.get("runs")
        if isinstance(runs, list):
            return "".join(run.get("text", "") for run in runs if isinstance(run, dict)).strip()
    return ""


def _parts(lockup_meta: dict) -> List[str]:
    """The small grey lines under a lockup's title, as their spoken labels where given."""
    rows = (((lockup_meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get("metadataRows") or [])
    found = []
    for row in rows:
        for part in (row or {}).get("metadataParts") or []:
            if isinstance(part, dict):
                found.append(part.get("accessibilityLabel") or _text(part.get("text")))
    return [text for text in found if isinstance(text, str) and text]


def _walk(node, found: List[dict], now: datetime) -> None:
    """Collect videos in page order, from either shape YouTube uses for a grid."""
    if isinstance(node, dict):
        renderer = node.get("videoRenderer")
        if isinstance(renderer, dict):
            found.append({
                "id": renderer.get("videoId"),
                "title": _text(renderer.get("title")),
                "views": parse_count(_text(renderer.get("viewCountText"))),
                "published": _ago(_text(renderer.get("publishedTimeText")), now),
            })
            return
        lockup = node.get("lockupViewModel")
        if isinstance(lockup, dict):
            if lockup.get("contentType", "LOCKUP_CONTENT_TYPE_VIDEO") == "LOCKUP_CONTENT_TYPE_VIDEO":
                meta = ((lockup.get("metadata") or {}).get("lockupMetadataViewModel") or {})
                parts = _parts(meta)
                views = next((parse_count(text) for text in parts if re.search(r"\bviews?\b", text, re.I)), None)
                published = next((_ago(text, now) for text in parts if _AGO.search(text)), None)
                found.append({"id": lockup.get("contentId"), "title": _text(meta.get("title")), "views": views, "published": published})
            return
        for value in node.values():
            _walk(value, found, now)
    elif isinstance(node, list):
        for value in node:
            _walk(value, found, now)


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _subscribers(header) -> Optional[int]:
    for text in _strings(header):
        if re.search(r"\bsubscribers?\b", text, re.IGNORECASE):
            count = parse_count(text)
            if count is not None:
                return count
    return None


def _clean(videos: List[dict]) -> List[dict]:
    kept, seen = [], set()
    for video in videos:
        video_id = video.get("id")
        if not isinstance(video_id, str) or not _VIDEO_ID.match(video_id) or video_id in seen or not video.get("title"):
            continue
        seen.add(video_id)
        kept.append({key: value for key, value in video.items() if value is not None and value != ""})
    return kept


def _unescape_js(body: str) -> str:
    simple = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "0": "\0"}

    def one(match):
        code = match.group(1)
        if code[0] in "xu" and len(code) > 1:
            return chr(int(code[1:], 16))
        return simple.get(code, code)

    return _JS_ESCAPE.sub(one, body)


def initial_data(data: bytes, what: str) -> dict:
    """The data a YouTube page carries for its first screen."""
    text = data.decode("utf-8", errors="replace")
    match = _DATA_START.search(text)
    if not match:
        raise YouTubeError(what + " carried no video list")
    start = match.end()
    try:
        if text[start:start + 1] in ("'", '"'):
            # Some responses carry the data as an escaped JavaScript string.
            quote = text[start]
            end = start + 1
            while end < len(text) and text[end] != quote:
                end += 2 if text[end] == "\\" else 1
            initial = json.loads(_unescape_js(text[start + 1:end]))
        else:
            initial, _ = json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        raise YouTubeError("%s's video list could not be read (it starts %r)" % (what, text[start:start + 40]))
    if not isinstance(initial, dict):
        raise YouTubeError("%s's video list could not be read" % what)
    return initial


def parse_channel_page(data: bytes, now: Optional[datetime] = None) -> dict:
    now = now or utc_now()
    initial = initial_data(data, "the channel page")
    found: List[dict] = []
    _walk(initial.get("contents"), found, now)
    videos = _clean(found)
    for video in videos:
        if video.get("published"):
            video["approx"] = True
    meta = ((initial.get("metadata") or {}).get("channelMetadataRenderer") or {})
    avatar = None
    thumbnails = ((meta.get("avatar") or {}).get("thumbnails") or [])
    if thumbnails and isinstance(thumbnails[0], dict) and str(thumbnails[0].get("url", "")).startswith("https://"):
        avatar = _AVATAR_SIZE.sub("=s176", thumbnails[0]["url"], count=1)
    return {
        "name": _text(meta.get("title")),
        "channel_id": meta.get("externalId"),
        "avatar": avatar,
        "subscribers": _subscribers(initial.get("header")),
        "videos": videos,
    }


def parse_channel_rss(data: bytes) -> dict:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise YouTubeError("the channel feed could not be read (%s)" % error)
    videos = []
    for entry in root.findall(_ATOM + "entry"):
        published = parse_date(entry.findtext(_ATOM + "published") or "")
        stats = entry.find("%sgroup/%scommunity/%sstatistics" % (_MEDIA, _MEDIA, _MEDIA))
        views = stats.get("views") if stats is not None else None
        videos.append({
            "id": (entry.findtext(_YT + "videoId") or "").strip(),
            "title": (entry.findtext(_ATOM + "title") or "").strip(),
            "published": iso(published) if published else None,
            "views": int(views) if views and views.isdigit() else None,
        })
    return {
        "name": (root.findtext(_ATOM + "title") or "").strip(),
        "channel_id": (root.findtext(_YT + "channelId") or "").strip() or None,
        "videos": _clean(videos),
    }


def _why_empty(text: str) -> str:
    """A short public-safe reason a video page carried no upload time."""
    lowered = text.lower()
    if "confirm you" in lowered and "not a bot" in lowered:
        return "bot check"
    if "consent.youtube.com" in lowered or "before you continue" in lowered:
        return "consent page"
    if '"playabilitystatus"' in lowered and '"login_required"' in lowered:
        return "sign-in required"
    title = re.search(r"<title>([^<]{0,60})", text)
    return "no upload time on the page (%s, %d bytes)" % (title.group(1).strip() if title else "no title", len(text))


def parse_watch_page(data: bytes) -> dict:
    """A video's own page: its exact upload time and view count."""
    text = data.decode("utf-8", errors="replace")
    found = {}
    match = _UPLOAD.search(text)
    published = parse_date(match.group(1)) if match else None
    if published:
        found["published"] = iso(published)
    details = text.find('"videoDetails"')
    views = _VIEWS.search(text, details) if details >= 0 else None
    if views:
        found["views"] = int(views.group(1))
    if "published" not in found:
        found["why"] = _why_empty(text)
    return found


def _finish(video: dict) -> dict:
    video_id = video["id"]
    done = {
        "id": video_id,
        "title": video["title"],
        "url": "https://www.youtube.com/watch?v=" + video_id,
        "thumb": "https://i.ytimg.com/vi/%s/hqdefault.jpg" % video_id,
    }
    for key in ("published", "approx", "views"):
        if video.get(key) is not None:
            done[key] = video[key]
    return done


def _score(videos: List[dict]) -> None:
    """Outlier score: a video's views over the median views of the channel's listed videos."""
    counts = [video["views"] for video in videos if isinstance(video.get("views"), int)]
    if len(counts) < 3:
        return
    middle = statistics.median(counts)
    if middle <= 0:
        return
    for video in videos:
        if isinstance(video.get("views"), int):
            video["outlier"] = round(video["views"] / middle, 2)


def collect_videos(
    channels: List[dict],
    fetch: Callable = fetch_page,
    previous: Optional[List[dict]] = None,
    limit: int = 20,
    timeout: float = 20.0,
    pause: float = 0.0,
    now: Optional[datetime] = None,
    max_watch_pages: int = 60,
) -> Tuple[List[dict], dict]:
    """Returns (one entry per channel, in the order given; a status for the report)."""
    now = now or utc_now()
    before = {str(entry.get("handle", "")).lower(): entry for entry in (previous or []) if isinstance(entry, dict)}
    results, per_channel, failed, errors = [], {}, [], []
    watch_budget = max_watch_pages
    watch = {"tried": 0, "dated": 0, "why": {}}
    feed_errors: List[str] = []

    for number, channel in enumerate(channels):
        if pause and number:
            time.sleep(pause)
        handle = channel["handle"]
        old = before.get(handle.lower()) or {}
        known = {video["id"]: video for video in old.get("videos", []) if isinstance(video, dict) and video.get("id")}
        page, source, error, feed = None, None, None, None
        try:
            page = parse_channel_page(fetch("https://www.youtube.com/@%s/videos" % handle, timeout=timeout), now)
            source = "page"
            if not page["videos"]:
                raise YouTubeError("the channel page listed no videos")
        except YouTubeError as problem:
            error, page = str(problem), None
        channel_id = (page or {}).get("channel_id") or channel.get("channel_id")
        if channel_id:
            for attempt in range(2):
                try:
                    feed = parse_channel_rss(fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + channel_id, timeout=timeout))
                    break
                except YouTubeError as problem:
                    if attempt == 0 and str(problem).startswith(("HTTP 5", "HTTP 429", "could not connect")):
                        if pause:
                            time.sleep(pause * 2)
                        continue
                    feed_errors.append("@%s: %s" % (handle, problem))
                    if page is None:
                        error = "%s; feed: %s" % (error, problem)
                    break
        if page is None and feed and feed["videos"]:
            # The feed only has the newest 15: make up the rest from the last update.
            listed = {video["id"] for video in feed["videos"]}
            older = [dict(video) for video in old.get("videos", [])
                     if isinstance(video, dict) and video.get("id") and video.get("title") and video["id"] not in listed]
            older.sort(key=lambda video: video.get("published") or "", reverse=True)
            page = dict(feed, avatar=None, subscribers=None, videos=feed["videos"] + older)
            source, error = "feed", None

        entry = {"handle": handle, "url": "https://www.youtube.com/@" + handle, "channel_id": channel_id}
        if page is None:
            entry.update(name=old.get("name") or handle, avatar=old.get("avatar"), subscribers=old.get("subscribers"),
                         source="last update", error=error,
                         videos=[video for video in old.get("videos", []) if isinstance(video, dict)][:limit])
            failed.append(handle)
            errors.append("@%s: %s" % (handle, error))
            results.append(entry)
            continue

        exact = {video["id"]: video for video in (feed or {}).get("videos", [])}
        videos = []
        for video in page["videos"][:limit]:
            video = dict(video)
            better = exact.get(video["id"])
            if better:
                video.pop("approx", None)
                video["published"] = better.get("published") or video.get("published")
                if better.get("views") is not None:
                    video["views"] = better["views"]
            elif known.get(video["id"], {}).get("published") and not known[video["id"]].get("approx"):
                video.pop("approx", None)
                video["published"] = known[video["id"]]["published"]
            if (video.get("approx") or not video.get("published")) and watch_budget > 0:
                watch_budget -= 1
                watch["tried"] += 1
                if pause:
                    time.sleep(pause / 2)
                try:
                    details = parse_watch_page(fetch("https://www.youtube.com/watch?v=" + video["id"], timeout=timeout))
                except YouTubeError as problem:
                    details = {"why": str(problem)}
                if details.get("why"):
                    watch["why"][details["why"]] = watch["why"].get(details["why"], 0) + 1
                    # A bot check or a rate limit answers every page the same way for a while:
                    # stop instead of piling on requests that also slow the channel pages.
                    watch_budget = 0
                if details.get("published"):
                    watch["dated"] += 1
                    video.pop("approx", None)
                    video["published"] = details["published"]
                if details.get("views") is not None:
                    video["views"] = details["views"]
            videos.append(_finish(video))
        _score(videos)
        entry.update(
            name=page["name"] or (feed or {}).get("name") or old.get("name") or handle,
            avatar=page.get("avatar") or old.get("avatar"),
            subscribers=page.get("subscribers") if page.get("subscribers") is not None else old.get("subscribers"),
            source=source,
            videos=videos,
        )
        per_channel[handle] = len(videos)
        results.append(entry)

    status = {
        "configured": bool(channels),
        "ok": bool(channels) and len(failed) < len(channels),
        "per_channel": per_channel,
        "failed": failed,
        "rough_dates": sum(1 for entry in results for video in entry["videos"] if video.get("approx")),
        "video_pages": watch,
    }
    if feed_errors:
        status["feed_errors"] = feed_errors
    if errors:
        status["error"] = "; ".join(errors)
    return results, status
