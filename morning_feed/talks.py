"""Interviews and talks: what the people behind AI say on video, wherever they say it.

Two ways in, both in youtube.json's "talks" part and people.json:
- channels that interview AI people or belong to a lab, read like the followed channels;
- a YouTube search for each person marked "watch" in people.json, this week's videos only, so a
  guest appearance on any channel turns up. Copies and clips are left out: the uploader must be a
  verified channel, and the video long enough and watched enough.

These never mix with the followed channels: their scores, topics and ideas stay about those.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta
from typing import Callable, List, Optional, Tuple
from urllib.parse import quote_plus

from . import people as who
from . import youtube
from .dates import iso, parse_date

KEEP_DAYS = 14
MIN_VIEWS = 20000
MIN_SECONDS = 5 * 60
PER_PERSON = 3
THIS_WEEK = "EgIIAw%3D%3D"   # YouTube's own "Upload date: This week" filter
_AGO = re.compile(r"(\d+)\s*(second|sec|s|minute|min|m|hour|hr|h|day|d|week|wk|w)s?\.?\s+ago", re.IGNORECASE)
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}


def _length(text: str) -> int:
    parts = text.split(":")
    if not all(part.isdigit() for part in parts) or not 2 <= len(parts) <= 3:
        return 0
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def _renderers(node, found: list) -> None:
    if isinstance(node, dict):
        if isinstance(node.get("videoRenderer"), dict):
            found.append(node["videoRenderer"])
            return
        for value in node.values():
            _renderers(value, found)
    elif isinstance(node, list):
        for value in node:
            _renderers(value, found)


def parse_search(data: bytes, now: datetime) -> List[dict]:
    """The videos on a YouTube search page, each with its channel."""
    text = data.decode("utf-8", errors="replace")
    match = youtube._DATA_START.search(text)
    if not match:
        raise youtube.YouTubeError("the search page carried no results")
    try:
        initial, _ = json.JSONDecoder().raw_decode(text, match.end())
    except ValueError:
        raise youtube.YouTubeError("the search results could not be read")
    rows, videos = [], []
    _renderers(initial, rows)
    for row in rows:
        video_id, title = row.get("videoId"), youtube._text(row.get("title"))
        if not isinstance(video_id, str) or not youtube._VIDEO_ID.match(video_id) or not title:
            continue
        ago = _AGO.search(youtube._text(row.get("publishedTimeText")).replace("\xa0", " "))
        handle = next((text[2:] for text in youtube._strings(row.get("ownerText")) if text.startswith("/@")), None)
        badges = [(badge.get("metadataBadgeRenderer") or {}).get("style") for badge in row.get("ownerBadges") or [] if isinstance(badge, dict)]
        videos.append({
            "id": video_id, "title": title, "channel": youtube._text(row.get("ownerText")), "handle": handle,
            "views": youtube.parse_count(youtube._text(row.get("viewCountText"))) or 0,
            "length": _length(youtube._text(row.get("lengthText"))),
            "published": iso(now - timedelta(seconds=int(ago.group(1)) * _SECONDS[ago.group(2)[0].lower()])) if ago else None,
            "approx": True, "verified": "BADGE_STYLE_TYPE_VERIFIED" in badges,
        })
    return videos


# A name in the title often means gossip about the person instead of an interview with them.
GOSSIP = re.compile(r"\b(bunker|doomsday|mansion|compound|net worth|wife|husband|ripped apart|destroy(s|ed)|exposed|humiliated)\b", re.IGNORECASE)


def _worth_it(video: dict, person: dict) -> bool:
    return bool(video["verified"] and video["published"] and video["views"] >= MIN_VIEWS and video["length"] >= MIN_SECONDS
                and not re.search(r"\bclips\b", video["channel"], re.IGNORECASE)
                and not GOSSIP.search(video["title"]) and who.mentioned(video["title"], [person]))


def found_row(video: dict, old: Optional[dict] = None) -> dict:
    """A search result as youtube.json keeps it."""
    row = {key: video[key] for key in ("id", "title", "channel", "handle", "views", "length", "published", "approx")}
    if old and old.get("published"):
        row["published"] = old["published"]   # the first rough date is the closest one
    row.update(url="https://www.youtube.com/watch?v=" + video["id"], thumb="https://i.ytimg.com/vi/%s/hqdefault.jpg" % video["id"])
    return row


def search_people(people: List[dict], fetch: Callable, now: datetime, previous: Optional[List[dict]] = None,
                  timeout: float = 20.0, pause: float = 0.0) -> Tuple[List[dict], dict]:
    """This week's videos that name a watched person, plus those found before that are still recent."""
    found, errors = {}, []
    cutoff = now - timedelta(days=KEEP_DAYS)
    for video in previous or []:
        published = parse_date(video.get("published")) if isinstance(video, dict) else None
        if published and published >= cutoff and video.get("id") and video.get("title"):
            found[video["id"]] = video
    watched = [person for person in people if person["watch"]]
    for person in watched:
        if pause:
            time.sleep(pause)
        try:
            rows = parse_search(fetch("https://www.youtube.com/results?search_query=%s&sp=%s"
                                      % (quote_plus(person["name"]), THIS_WEEK), timeout=timeout), now)
        except youtube.YouTubeError as problem:
            errors.append("%s: %s" % (person["name"], problem))
            if len(errors) >= 3:
                break   # YouTube is refusing: asking on would only make it worse
            continue
        good = sorted((video for video in rows if _worth_it(video, person)), key=lambda video: -video["views"])[:PER_PERSON]
        for video in good:
            found[video["id"]] = found_row(video, found.get(video["id"]))
    return list(found.values()), {"searched": len(watched), "found": len(found), "errors": errors}


def shown(channels, finds, settings: List[dict], people: List[dict], followed: set, now: datetime) -> List[dict]:
    """One list for the page, newest first: recent videos from the talk channels and from the searches,
    without what the followed channels already list. Each says who is in it."""
    rules = {entry["handle"].lower(): entry.get("match") for entry in settings}
    cutoff, rows = now - timedelta(days=KEEP_DAYS), {}
    for channel in channels or []:
        handle = str(channel.get("handle") or "")
        if handle.lower() not in rules:
            continue
        rule = rules[handle.lower()]
        for video in channel.get("videos") or []:
            if rule and not re.search(rule, video.get("title") or "", re.IGNORECASE) and not who.mentioned(video.get("title"), people, video=video["id"], channel=handle):
                continue
            rows[video["id"]] = dict(video, channel=channel.get("name") or handle, handle=handle, avatar=channel.get("avatar"))
    for video in finds or []:
        if GOSSIP.search(video.get("title") or ""):
            continue
        rows.setdefault(video["id"], dict(video))
    out = []
    for ref, row in rows.items():
        published = parse_date(row.get("published"))
        if ref in followed or not published or published < cutoff:
            continue
        row["people"] = who.mentioned(row["title"], people, video=ref, channel=str(row.get("handle") or ""))
        row.pop("outlier", None)
        out.append(row)
    return sorted(out, key=lambda row: row["published"], reverse=True)


def best(rows: List[dict], now: datetime, days: int = 7, limit: int = 6) -> List[dict]:
    """The few for Today: this week's, those with a known person first, then the most watched. One channel fills at most two places."""
    recent = [row for row in rows if parse_date(row["published"]) >= now - timedelta(days=days)]
    out, per_channel = [], {}
    for row in sorted(recent, key=lambda row: (not row["people"], -(row.get("views") or 0))):
        if per_channel.get(row["channel"], 0) < 2 and len(out) < limit:
            per_channel[row["channel"]] = per_channel.get(row["channel"], 0) + 1
            out.append(row)
    return out
