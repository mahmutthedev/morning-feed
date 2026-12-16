"""Latest videos from the YouTube channels in youtube.json.

No API key: each channel's Videos tab is read the way a browser gets it, and the
list is taken from the data the page carries (ytInitialData). That tab lists the
newest 30 uploads, Shorts not included. When it cannot be read, the channel's
public feed is used instead, which has the newest 15. When both fail, the list
from the last update stays on the page.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from typing import Callable, Dict, List, Optional, Tuple

from .dates import iso, parse_date

MAX_BYTES = 8 * 1024 * 1024
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DATA_START = re.compile(r"""(?:var\s+ytInitialData|window\[["']ytInitialData["']\])\s*=\s*""")
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_ATOM = "{http://www.w3.org/2005/Atom}"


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


def _walk(node, found: List[dict]) -> None:
    """Collect videos in page order, from either shape YouTube uses for a grid."""
    if isinstance(node, dict):
        renderer = node.get("videoRenderer")
        if isinstance(renderer, dict):
            found.append({
                "id": renderer.get("videoId"),
                "title": _text(renderer.get("title")),
                "ago": _text(renderer.get("publishedTimeText")),
            })
            return
        lockup = node.get("lockupViewModel")
        if isinstance(lockup, dict):
            if lockup.get("contentType", "LOCKUP_CONTENT_TYPE_VIDEO") == "LOCKUP_CONTENT_TYPE_VIDEO":
                meta = ((lockup.get("metadata") or {}).get("lockupMetadataViewModel") or {})
                found.append({"id": lockup.get("contentId"), "title": _text(meta.get("title")), "ago": ""})
            return
        for value in node.values():
            _walk(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk(value, found)


def _clean(videos: List[dict]) -> List[dict]:
    kept, seen = [], set()
    for video in videos:
        video_id = video.get("id")
        if not isinstance(video_id, str) or not _VIDEO_ID.match(video_id) or video_id in seen or not video.get("title"):
            continue
        seen.add(video_id)
        kept.append({key: value for key, value in video.items() if value})
    return kept


def parse_channel_page(data: bytes) -> dict:
    text = data.decode("utf-8", errors="replace")
    match = _DATA_START.search(text)
    if not match:
        raise YouTubeError("the channel page carried no video list")
    try:
        initial, _ = json.JSONDecoder().raw_decode(text, match.end())
    except ValueError:
        raise YouTubeError("the channel page's video list could not be read")
    found: List[dict] = []
    _walk(initial.get("contents"), found)
    meta = ((initial.get("metadata") or {}).get("channelMetadataRenderer") or {})
    return {"name": _text(meta.get("title")), "channel_id": meta.get("externalId"), "videos": _clean(found)}


def parse_channel_rss(data: bytes) -> dict:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise YouTubeError("the channel feed could not be read (%s)" % error)
    videos = []
    for entry in root.findall(_ATOM + "entry"):
        published = parse_date(entry.findtext(_ATOM + "published") or "")
        videos.append({
            "id": (entry.findtext(_YT + "videoId") or "").strip(),
            "title": (entry.findtext(_ATOM + "title") or "").strip(),
            "published": iso(published) if published else None,
        })
    return {
        "name": (root.findtext(_ATOM + "title") or "").strip(),
        "channel_id": (root.findtext(_YT + "channelId") or "").strip() or None,
        "videos": _clean(videos),
    }


def _finish(video: dict, published: Dict[str, str]) -> dict:
    video_id = video["id"]
    done = {
        "id": video_id,
        "title": video["title"],
        "url": "https://www.youtube.com/watch?v=" + video_id,
        "thumb": "https://i.ytimg.com/vi/%s/hqdefault.jpg" % video_id,
    }
    when = video.get("published") or published.get(video_id)
    if when:
        done["published"] = when
    elif video.get("ago"):
        done["ago"] = video["ago"]
    return done


def collect_videos(
    channels: List[dict],
    fetch: Callable = fetch_page,
    previous: Optional[List[dict]] = None,
    limit: int = 20,
    timeout: float = 20.0,
    pause: float = 0.0,
) -> Tuple[List[dict], dict]:
    """Returns (one entry per channel, in the order given; a status for the report)."""
    before = {str(entry.get("handle", "")).lower(): entry for entry in (previous or []) if isinstance(entry, dict)}
    results, per_channel, failed, errors = [], {}, [], []
    for number, channel in enumerate(channels):
        if pause and number:
            time.sleep(pause)
        handle = channel["handle"]
        key = handle.lower()
        page, source, error, feed = None, None, None, None
        try:
            page = parse_channel_page(fetch("https://www.youtube.com/@%s/videos" % handle, timeout=timeout))
            source = "page"
            if not page["videos"]:
                raise YouTubeError("the channel page listed no videos")
        except YouTubeError as problem:
            error, page = str(problem), None
        channel_id = (page or {}).get("channel_id") or channel.get("channel_id")
        if channel_id:
            try:
                feed = parse_channel_rss(fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + channel_id, timeout=timeout))
            except YouTubeError as problem:
                if page is None:
                    error = "%s; feed: %s" % (error, problem)
        if page is None and feed and feed["videos"]:
            page, source, error = feed, "feed", None
        published = {video["id"]: video["published"] for video in (feed or {}).get("videos", []) if video.get("published")}

        entry = {"handle": handle, "url": "https://www.youtube.com/@" + handle, "channel_id": channel_id}
        if page is not None:
            entry.update(name=page["name"] or (feed or {}).get("name") or handle, source=source,
                         videos=[_finish(video, published) for video in page["videos"][:limit]])
            per_channel[handle] = len(entry["videos"])
        else:
            old = before.get(key) or {}
            entry.update(name=old.get("name") or handle, source="last update", error=error,
                         videos=[video for video in old.get("videos", []) if isinstance(video, dict)][:limit])
            failed.append(handle)
            errors.append("@%s: %s" % (handle, error))
        results.append(entry)

    status = {
        "configured": bool(channels),
        "ok": bool(channels) and len(failed) < len(channels),
        "per_channel": per_channel,
        "failed": failed,
    }
    if errors:
        status["error"] = "; ".join(errors)
    return results, status
