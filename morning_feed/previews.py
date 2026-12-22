"""Pictures and descriptions for the articles the New page shows.

Most feeds carry no picture. Nearly every article page names one for link previews (og:image), so
the pages behind the articles in the brief are read once and the answer is kept in previews.json.
A page that can't be read simply gives no picture.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import urljoin, urlparse

from .dates import iso, parse_date

FILE = "previews.json"
KEEP_DAYS = 30
TIMEOUT = 8.0
BUDGET_SECONDS = 45.0
MAX_PAGES = 80
SHARED_BY = 3   # a picture named by this many pages of one site is its logo, not the article's picture


class _Meta(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: dict = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            values = dict(attrs)
            name = (values.get("property") or values.get("name") or "").lower()
            if name and values.get("content"):
                self.found.setdefault(name, values["content"].strip())


def read_page(data: bytes, url: str) -> dict:
    parser = _Meta()
    try:
        parser.feed(data.decode("utf-8", "replace"))
    except Exception:  # a broken page still gives whatever was read so far
        pass
    image = None
    for name in ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src"):
        value = parser.found.get(name)
        if value:
            candidate = urljoin(url, value)
            if urlparse(candidate).scheme == "https":
                image = candidate
                break
    text = parser.found.get("og:description") or parser.found.get("description") or ""
    return {"image": image, "description": re.sub(r"\s+", " ", text)[:400]}


def load(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {url: row for url, row in data.items() if isinstance(row, dict)} if isinstance(data, dict) else {}


def refresh(cache: dict, urls: Iterable[str], fetch: Optional[Callable], now: datetime, log: Callable = print) -> dict:
    """The cache with the missing pages read, and entries nobody asked about for a month dropped."""
    urls = list(dict.fromkeys(url for url in urls if urlparse(url or "").scheme in ("http", "https")))
    kept = {url: row for url, row in cache.items()
            if url in urls or (parse_date(row.get("read")) or now) > now - timedelta(days=KEEP_DAYS)}
    missing = [url for url in urls if url not in kept][:MAX_PAGES]
    if not fetch or not missing:
        return kept
    pool = ThreadPoolExecutor(max_workers=8)
    jobs = {pool.submit(fetch, url, TIMEOUT): url for url in missing}
    started, failed = time.monotonic(), 0
    try:
        for job in as_completed(jobs, timeout=BUDGET_SECONDS):
            try:
                kept[jobs[job]] = dict(read_page(job.result(), jobs[job]), read=iso(now))
            except Exception:
                failed += 1   # asked again next time
    except TimeoutError:
        pass
    pool.shutdown(wait=False, cancel_futures=True)
    log("previews: %d pages read, %d could not be read, %.0f s" % (sum(1 for u in missing if u in kept), failed, time.monotonic() - started))
    return kept


def pictures(cache: dict) -> dict:
    """url -> picture, leaving out the ones a site uses for every page."""
    used = Counter((urlparse(url).netloc, row.get("image")) for url, row in cache.items())
    return {url: row["image"] for url, row in cache.items()
            if row.get("image") and used[(urlparse(url).netloc, row["image"])] < SHARED_BY}
