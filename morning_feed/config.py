"""Reads the three files a person edits: accounts.txt, feeds.json and settings.json."""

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
    "feeds": {
        "max_items_per_feed": 30,
        "timeout_seconds": 20,
    },
    "x": {
        "actor": "kaitoeasyapi/twitter-x-data-tweet-scraper-pay-per-result-cheapest",
        "lookback_hours": 36,
        "max_posts_per_run": 900,
        "handles_per_query": 2,
        "parallel_runs": 1,
        "include_replies": False,
        "include_reposts": False,
        "extra_input": {},
    },
}

_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_PROFILE_URL = re.compile(r"^(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([^/?#\s]+)", re.IGNORECASE)


class ConfigError(Exception):
    """A config file is missing or cannot be used as written."""


@dataclass
class Config:
    root: Path
    accounts: List[str] = field(default_factory=list)
    rejected_accounts: List[str] = field(default_factory=list)
    feeds: List[dict] = field(default_factory=list)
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
        checked.append({"name": name.strip(), "url": url.strip(), "section": section})
    return checked


def _check_settings(settings: dict) -> None:
    def whole(value, low, high, label):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ConfigError("settings.json: %s must be a whole number from %d to %d." % (label, low, high))

    whole(settings.get("keep_days"), 1, 90, "keep_days")
    whole(settings["feeds"].get("max_items_per_feed"), 1, 200, "feeds.max_items_per_feed")
    whole(settings["feeds"].get("timeout_seconds"), 1, 120, "feeds.timeout_seconds")
    x = settings["x"]
    whole(x.get("lookback_hours"), 1, 24 * 14, "x.lookback_hours")
    whole(x.get("max_posts_per_run"), 20, 5000, "x.max_posts_per_run")
    whole(x.get("handles_per_query"), 1, 20, "x.handles_per_query")
    whole(x.get("parallel_runs"), 1, 8, "x.parallel_runs")
    if not isinstance(x.get("actor"), str) or "/" not in x["actor"]:
        raise ConfigError('settings.json: x.actor must look like "user/actor-name".')
    if not isinstance(x.get("extra_input"), dict):
        raise ConfigError("settings.json: x.extra_input must be an object.")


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
    for group in ("feeds", "x"):
        if not isinstance(settings.get(group), dict):
            raise ConfigError('settings.json: "%s" must be an object.' % group)
    _check_settings(settings)

    return Config(root=root, accounts=accounts, rejected_accounts=rejected, feeds=feeds, settings=settings)
