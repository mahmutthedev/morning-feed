"""Reads the files a person edits: accounts.txt, feeds.json, youtube.json, talks.json and settings.json."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple
from urllib.parse import urlparse

SECTIONS = ("briefing", "articles")

DEFAULT_SETTINGS = {
    "title": "Morning feed",
    "keep_days": 14,
    "new_page": True,  # the New tab (newpage.py); false publishes only the original page
    "feeds": {
        "max_items_per_feed": 30,
        "timeout_seconds": 20,
    },
    "youtube": {
        "videos_per_channel": 20,
    },
    "x": {
        "actor": "clearcaption/x-tweet-scraper-complete",  # the kaitoeasyapi scraper was discontinued on 19 Dec 2026
        "lookback_hours": 36,
        "max_posts_per_run": 900,
        "handles_per_query": 2,
        "parallel_runs": 1,
        "queries_per_run": 1,  # searches handed to one scraper run (xquik/x-tweet-scraper takes many)
        "include_replies": False,
        "include_reposts": False,
        "extra_input": {},
    },
}

_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_YT_HANDLE = re.compile(r"^[A-Za-z0-9._-]{3,30}$")
_YT_URL = re.compile(r"^(?:https?://)?(?:www\.|m\.)?youtube\.com/@([^/?#\s]+)", re.IGNORECASE)
_YT_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_PROFILE_URL = re.compile(r"^(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([^/?#\s]+)", re.IGNORECASE)


class ConfigError(Exception):
    """A config file is missing or cannot be used as written."""


@dataclass
class Config:
    root: Path
    accounts: List[str] = field(default_factory=list)
    rejected_accounts: List[str] = field(default_factory=list)
    feeds: List[dict] = field(default_factory=list)
    channels: List[dict] = field(default_factory=list)
    talks: List[dict] = field(default_factory=list)
    settings: dict = field(default_factory=dict)


def parse_accounts(text: str) -> Tuple[List[str], List[str]]:
    """Return (handles, rejected lines). One handle per line; '#' starts a comment.

    A line that is not a valid X handle is reported, not fatal, so one typo
    cannot stop the morning's feed.
    """
    handles: List[str] = []
    rejected: List[str] = []
    seen = set()
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        url_match = _PROFILE_URL.match(line)
        candidate = url_match.group(1) if url_match else line.lstrip("@")
        if not _HANDLE.match(candidate):
            rejected.append(line)
            continue
        if candidate.lower() in seen:
            continue
        seen.add(candidate.lower())
        handles.append(candidate)
    return handles, rejected


def parse_channels(entries, name: str = "youtube.json") -> List[dict]:
    """youtube.json and talks.json: a list of YouTube handles, each a string or {"handle", "channel_id"}.

    The channel ID is optional. It lets the update fall back to the channel's
    public feed when the channel page cannot be read. "match" keeps only videos whose title
    fits it (talks.py uses it for channels that are not only about AI).
    """
    if not isinstance(entries, list):
        raise ConfigError("%s must be a list of channels." % name)
    channels: List[dict] = []
    seen = set()
    for number, entry in enumerate(entries, start=1):
        channel_id = match = None
        if isinstance(entry, dict):
            channel_id = entry.get("channel_id")
            match = entry.get("match")
            entry = entry.get("handle")
        if not isinstance(entry, str):
            raise ConfigError("%s entry %d needs a handle." % (name, number))
        text = entry.strip()
        url_match = _YT_URL.match(text)
        handle = url_match.group(1) if url_match else text.lstrip("@")
        if not _YT_HANDLE.match(handle):
            raise ConfigError('%s: "%s" is not a YouTube handle.' % (name, entry))
        if channel_id is not None and (not isinstance(channel_id, str) or not _YT_CHANNEL_ID.match(channel_id)):
            raise ConfigError('%s: the channel_id for "%s" should start with UC and be 24 characters.' % (name, handle))
        if handle.lower() in seen:
            continue
        seen.add(handle.lower())
        channels.append({"handle": handle, "channel_id": channel_id})
        if match is not None:
            try:
                re.compile(match)
            except (TypeError, re.error):
                raise ConfigError('%s: match for "%s" must be a valid regular expression.' % (name, handle))
            channels[-1]["match"] = match
    return channels


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError("%s is missing." % path.name)
    except (ValueError, OSError) as error:
        raise ConfigError("%s cannot be read: %s" % (path.name, error))


def _merge(base: dict, override: dict) -> dict:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _check_feeds(feeds) -> List[dict]:
    if not isinstance(feeds, list):
        raise ConfigError("feeds.json must be a list of sources.")
    checked = []
    for number, feed in enumerate(feeds, start=1):
        if not isinstance(feed, dict):
            raise ConfigError("feeds.json entry %d is not an object." % number)
        name = feed.get("name")
        url = feed.get("url")
        section = feed.get("section")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("feeds.json entry %d needs a name." % number)
        if not isinstance(url, str) or urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
            raise ConfigError('feeds.json entry "%s" needs an http(s) url.' % name)
        if section not in SECTIONS:
            raise ConfigError('feeds.json entry "%s" needs section "briefing" or "articles".' % name)
        entry = {"name": name.strip(), "url": url.strip(), "section": section}
        kind = feed.get("type", "feed")
        if kind not in ("feed", "page"):
            raise ConfigError('feeds.json entry "%s": type must be "feed" or "page".' % name)
        if kind == "page":
            links = feed.get("links")
            if not isinstance(links, str) or urlparse(links).scheme not in ("http", "https"):
                raise ConfigError('feeds.json entry "%s" is a page, so it needs "links": the address its articles start with.' % name)
            entry.update(type="page", links=links.strip())
        if "match" in feed:
            match = feed.get("match")
            try:
                re.compile(match)
            except (TypeError, re.error):
                raise ConfigError('feeds.json entry "%s": match must be a valid regular expression.' % name)
            entry["match"] = match
        if feed.get("digest") is True:
            entry["digest"] = True
        if feed.get("devlog") is True:
            entry["devlog"] = True
        checked.append(entry)
    return checked


def _check_settings(settings: dict) -> None:
    def whole(value, low, high, label):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ConfigError("settings.json: %s must be a whole number from %d to %d." % (label, low, high))

    whole(settings.get("keep_days"), 1, 90, "keep_days")
    if not isinstance(settings.get("new_page"), bool):
        raise ConfigError("settings.json: new_page must be true or false.")
    whole(settings["feeds"].get("max_items_per_feed"), 1, 200, "feeds.max_items_per_feed")
    whole(settings["youtube"].get("videos_per_channel"), 1, 30, "youtube.videos_per_channel")
    whole(settings["feeds"].get("timeout_seconds"), 1, 120, "feeds.timeout_seconds")
    x = settings["x"]
    whole(x.get("lookback_hours"), 1, 24 * 14, "x.lookback_hours")
    whole(x.get("max_posts_per_run"), 20, 5000, "x.max_posts_per_run")
    whole(x.get("handles_per_query"), 1, 20, "x.handles_per_query")
    whole(x.get("parallel_runs"), 1, 8, "x.parallel_runs")
    whole(x.get("queries_per_run"), 1, 50, "x.queries_per_run")
    if not isinstance(x.get("actor"), str) or "/" not in x["actor"]:
        raise ConfigError('settings.json: x.actor must look like "user/actor-name".')
    if not isinstance(x.get("extra_input"), dict):
        raise ConfigError("settings.json: x.extra_input must be an object.")
    sources = x.get("sources")
    if sources is not None:
        if not isinstance(sources, list) or not sources:
            raise ConfigError("settings.json: x.sources must be a list of scrapers.")
        for number, source in enumerate(sources, 1):
            if not isinstance(source, dict) or not isinstance(source.get("actor"), str) or "/" not in source["actor"]:
                raise ConfigError('settings.json: x.sources[%d] needs an "actor" like "user/actor-name".' % number)
            if not isinstance(source.get("extra_input", {}), dict):
                raise ConfigError("settings.json: x.sources[%d].extra_input must be an object." % number)


def load_config(root: Path) -> Config:
    root = Path(root)
    accounts_path = root / "accounts.txt"
    accounts_text = accounts_path.read_text(encoding="utf-8") if accounts_path.exists() else ""
    accounts, rejected = parse_accounts(accounts_text)

    feeds = _check_feeds(_read_json(root / "feeds.json"))

    settings_path = root / "settings.json"
    overrides = _read_json(settings_path) if settings_path.exists() else {}
    if not isinstance(overrides, dict):
        raise ConfigError("settings.json must be an object.")
    settings = _merge(DEFAULT_SETTINGS, overrides)
    for group in ("feeds", "x", "youtube"):
        if not isinstance(settings.get(group), dict):
            raise ConfigError('settings.json: "%s" must be an object.' % group)
    _check_settings(settings)

    youtube_path = root / "youtube.json"
    channels = parse_channels(_read_json(youtube_path)) if youtube_path.exists() else []

    talks_path = root / "talks.json"
    talks = parse_channels(_read_json(talks_path), "talks.json") if talks_path.exists() else []

    return Config(root=root, accounts=accounts, rejected_accounts=rejected, feeds=feeds, channels=channels, talks=talks, settings=settings)
