"""Fetches RSS and Atom feeds and turns their entries into article items."""

from __future__ import annotations

import hashlib
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timedelta
from html.parser import HTMLParser
from typing import Callable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from .dates import iso, parse_date

USER_AGENT = "morning-feed/1.0 (personal feed reader; +https://github.com/mahmutthedev/morning-feed)"
MAX_BYTES = 8 * 1024 * 1024
SUMMARY_LIMIT = 280

_BLOCK_TAGS = {
    "p", "br", "div", "li", "ul", "ol", "tr", "td", "th", "table", "hr", "blockquote",
    "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "figure", "figcaption",
}
_SKIPPED_TAGS = {"script", "style", "template", "noscript"}
_DATE_TAGS = ("pubDate", "published", "date", "issued", "created", "updated", "modified")
_SUMMARY_TAGS = ("description", "summary", "encoded", "content")


class FeedError(Exception):
    """A feed could not be fetched or read."""


class _TextOnly(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in _SKIPPED_TAGS:
            self._skipping = max(0, self._skipping - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skipping:
            self.parts.append(data)


def strip_html(value: str) -> str:
    """Return the readable text of an HTML fragment, on one line."""
    if not value:
        return ""
    parser = _TextOnly()
    try:
        parser.feed(value)
        parser.close()
    except Exception:  # a broken fragment still yields whatever was read so far
        pass
    return " ".join("".join(parser.parts).replace("\xa0", " ").split())


def _truncate(text: str, limit: int = SUMMARY_LIMIT) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _text(element) -> str:
    return "".join(element.itertext()).strip() if element is not None else ""


def _is_web_url(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _entry_link(children: dict) -> str:
    links = children.get("link", [])
    for element in links:  # Atom: <link href="..." rel="alternate"/>
        href = (element.get("href") or "").strip()
        if href and (element.get("rel") or "alternate") == "alternate":
            return href
    for element in links:  # RSS: <link>https://...</link>
        if _text(element):
            return _text(element)
    for element in children.get("guid", []):
        if element.get("isPermaLink", "true").lower() != "false" and _text(element):
            return _text(element)
    for element in children.get("id", []):
        if _text(element).startswith(("http://", "https://")):
            return _text(element)
    return ""


_IMG_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_IMG_SRC = re.compile(r"""\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_TINY = re.compile(r"""\b(?:width|height)\s*=\s*["']?[01]["']?(?:\D|$)""", re.IGNORECASE)


def _https_picture(base: str, value) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(base, value.strip())
    if url.startswith("http://www.techmeme.com/"):
        url = "https" + url[4:]  # the feed still writes http, the site serves both
    parts = urlparse(url)
    return url if parts.scheme == "https" and parts.netloc else None


def _entry_image(entry, children: dict, base: str) -> Optional[str]:
    """A picture for the entry: one the feed declares, else the first real one in its body."""
    for child in entry:
        name = _local(child.tag)
        kind = (child.get("type") or "").lower()
        declared = None
        if name == "thumbnail":
            declared = child.get("url")
        elif name == "content" and child.get("url") and (child.get("medium") == "image" or kind.startswith("image/")):
            declared = child.get("url")
        elif name == "enclosure" and kind.startswith("image/"):
            declared = child.get("url") or child.get("href")
        elif name == "link" and child.get("rel") == "enclosure" and kind.startswith("image/"):
            declared = child.get("href")
        picture = _https_picture(base, declared)
        if picture:
            return picture
    for tag in _SUMMARY_TAGS:
        for element in children.get(tag, []):
            for image_tag in _IMG_TAG.findall(_text(element)):
                if _TINY.search(image_tag):
                    continue  # tracking pixels
                source = _IMG_SRC.search(image_tag)
                picture = _https_picture(base, source.group(1)) if source else None
                if picture:
                    return picture
    return None


def _techmeme_original(children: dict) -> Optional[str]:
    """Techmeme entries link to Techmeme; the article itself is the first other link in the text."""
    for element in children.get("description", []):
        parser = _Links()
        try:
            parser.feed(_text(element))
            parser.close()
        except Exception:
            pass
        for href, *_ in parser.links:
            parts = urlparse(href.strip())
            if parts.scheme in ("http", "https") and parts.netloc and not parts.netloc.endswith("techmeme.com"):
                # Sharing links can carry a reader's token, so only a bare address keeps its query.
                return parts._replace(query="" if len(parts.path) > 1 else parts.query, fragment="").geturl()
    return None


def parse_feed(data: bytes, feed: dict, now: datetime) -> List[dict]:
    """Turn the bytes of an RSS or Atom document into article items."""
    data = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if b"<!ENTITY" in data:
        raise FeedError("the feed declares XML entities, which are not accepted")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise FeedError("not a readable feed (%s)" % error)

    entries = [element for element in root.iter() if _local(element.tag) in ("item", "entry")]
    if not entries:
        raise FeedError("the feed has no entries")

    items = []
    for entry in entries:
        children: dict = {}
        for child in entry:
            children.setdefault(_local(child.tag), []).append(child)

        url = urljoin(feed["url"], _entry_link(children))
        if not _is_web_url(url):
            continue

        published = None
        for tag in _DATE_TAGS:
            for element in children.get(tag, []):
                published = parse_date(_text(element))
                if published:
                    break
            if published:
                break
        if published and published > now + timedelta(days=1):
            published = now  # some feeds post-date entries

        summary = ""
        for tag in _SUMMARY_TAGS:
            for element in children.get(tag, []):
                summary = strip_html(_text(element))
                if summary:
                    break
            if summary:
                break

        title = strip_html(_text(children["title"][0])) if children.get("title") else ""
        if not title:
            title = _truncate(summary, 90) or url

        identity = ""
        for tag in ("guid", "id"):
            if children.get(tag) and _text(children[tag][0]):
                identity = _text(children[tag][0])
                break
        digest = hashlib.sha1((feed["name"] + "\n" + (identity or url)).encode("utf-8")).hexdigest()

        items.append({
            "id": "a:" + digest[:16],
            "kind": "article",
            "section": feed["section"],
            "source": feed["name"],
            "title": title,
            "url": url,
            "summary": _truncate(summary),
            "image": _entry_image(entry, children, feed["url"]),
            "published": iso(published) if published else None,
        })
        if (urlparse(url).netloc or "").endswith("techmeme.com"):
            original = _techmeme_original(children)
            if original:
                items[-1]["original"] = original
    return items


class _Links(HTMLParser):
    """Collects every <a href> on a page with the text inside it, and the text of any heading inside it."""

    _HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: List[Tuple[str, str, str]] = []
        self._open: List[dict] = []
        self._skipping = 0
        self._heading = 0

    def _space(self):
        for link in self._open:
            link["text"].append(" ")
            link["heading"].append(" ")

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag == "a":
            self._open.append({"href": dict(attrs).get("href") or "", "text": [], "heading": []})
        else:
            if tag in self._HEADINGS:
                self._heading += 1
            if tag in _BLOCK_TAGS:
                self._space()

    def handle_endtag(self, tag):
        if tag in _SKIPPED_TAGS:
            self._skipping = max(0, self._skipping - 1)
        elif tag == "a" and self._open:
            link = self._open.pop()
            flat = lambda parts: " ".join("".join(parts).split())
            self.links.append((link["href"], flat(link["text"]), flat(link["heading"])))
        else:
            if tag in self._HEADINGS:
                self._heading = max(0, self._heading - 1)
            if tag in _BLOCK_TAGS:
                self._space()

    def handle_data(self, data):
        if not self._skipping:
            for link in self._open:
                link["text"].append(data)
                if self._heading:
                    link["heading"].append(data)


# Capitalised month names, also straight after other text ("FeaturedDec 21, 2026" when spans touch).
_MONTH_DATE = re.compile(r"(?:(?<=[a-z])|\b)(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[a-zA-Z]*\.? (\d{1,2}),? (\d{4})")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_READ_TIME = re.compile(r"\b\d+\s*(?:min|mins|minutes?)(?: read)?\b", re.IGNORECASE)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _date_in(text: str) -> Optional[str]:
    """The first date written in a link's text ("Dec 21, 2026" or "2026-12-21"), as a day."""
    found = _MONTH_DATE.search(text)
    if found:
        parts = (int(found.group(3)), _MONTHS.index(found.group(1).lower()) + 1, int(found.group(2)))
    else:
        found = _ISO_DATE.search(text)
        if not found:
            return None
        parts = (int(found.group(1)), int(found.group(2)), int(found.group(3)))
    try:
        return datetime(*parts).strftime("%Y-%m-%dT00:00:00Z")
    except ValueError:
        return None


def _title_from_slug(text: str, url: str) -> str:
    """A card with no heading mixes its labels and author into the title ("Featured Getting the most out of
    Opus 5.6 Addy Osmani"). Keep the run of words that the link's own address spells out."""
    slug = [word for word in re.split(r"[^a-z0-9]+", url.rstrip("/").rsplit("/", 1)[-1].lower()) if word]
    tokens = text.split()
    if len(slug) < 2 or not tokens:
        return text
    joined = {"".join(slug[i:j]) for i in range(len(slug)) for j in range(i + 1, min(len(slug), i + 3) + 1)}
    hits = [index for index, token in enumerate(tokens) if re.sub(r"[^a-z0-9]", "", token.lower()) in joined]
    if len(hits) * 2 < len(slug):
        return text
    end = hits[-1] + 1 if len(tokens) - hits[-1] - 1 <= 3 else len(tokens)  # a name after it, not a subtitle
    return " ".join(tokens[hits[0]:end])


def parse_page(data: bytes, feed: dict, now: datetime) -> List[dict]:
    """Read the article links off a page that has no feed (feed["links"] is the address they start with).
    A link whose text holds a date gets that date. One without a date is dated by when it first appeared,
    and what is on the page the first time it is read counts as old."""
    parser = _Links()
    try:
        parser.feed(data.decode("utf-8", "replace"))
        parser.close()
    except Exception:
        pass
    prefix = feed["links"]
    page = feed["url"].split("#")[0].rstrip("/")
    found: dict = {}
    for href, text, heading in parser.links:
        url = urljoin(feed["url"], href.strip()).split("#")[0]
        if not url.startswith(prefix) or url.rstrip("/") in (page, prefix.rstrip("/")):
            continue
        entry = found.setdefault(url, {"title": "", "published": None})
        entry["published"] = entry["published"] or _date_in(text)
        title = heading or _title_from_slug(
            " ".join(_READ_TIME.sub(" ", _ISO_DATE.sub(" ", _MONTH_DATE.sub(" ", text))).split()), url)
        if heading and not entry.get("heading"):
            entry.update(title=heading, heading=True)
        elif not entry.get("heading") and len(title) > len(entry["title"]):
            entry["title"] = title
    if not found:
        raise FeedError("no links starting with %s on the page" % prefix)
    items = []
    for url, entry in found.items():
        text = entry["title"]
        title = _truncate(text, 200) if text else url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").capitalize()
        digest = hashlib.sha1((feed["name"] + "\n" + url.rstrip("/")).encode("utf-8")).hexdigest()
        item = {
            "id": "a:" + digest[:16], "kind": "article", "section": feed["section"], "source": feed["name"],
            "title": title, "url": url, "summary": "", "image": None, "published": entry["published"],
        }
        if not entry["published"]:
            item["from_page"] = True
        items.append(item)
    return items


def digest_by_day(items: List[dict], feed: dict) -> List[dict]:
    """Fold a busy feed (a changelog with ten small entries a day) into one article per day."""
    days: dict = {}
    for item in items:
        if item.get("published"):
            days.setdefault(item["published"][:10], []).append(item)
    digests = []
    for day, entries in days.items():
        titles = [entry["title"] for entry in entries]
        label = datetime.strptime(day, "%Y-%m-%d").strftime("%-d %b")
        if len(titles) == 1:
            title = titles[0]
        else:
            title = "%d updates, %s: %s" % (len(titles), label, "; ".join(titles[:2]))
            if len(titles) > 2:
                title += " and %d more" % (len(titles) - 2)
        digest = hashlib.sha1((feed["name"] + "\n" + day).encode("utf-8")).hexdigest()
        digests.append({
            "id": "a:" + digest[:16], "kind": "article", "section": feed["section"], "source": feed["name"],
            "title": title,
            # Every day's digest needs its own address: links are de-duplicated by address.
            "url": entries[0]["url"] if len(entries) == 1 else entries[0]["url"].rstrip("/").rsplit("/", 1)[0] + "/#" + day,
            "summary": _truncate(" · ".join(titles)),
            "image": None,
            "published": max(entry["published"] for entry in entries),
        })
    return digests


def fetch_url(url: str, timeout: float = 20.0) -> bytes:
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, text/html;q=0.7, */*;q=0.5",
        "Accept-Encoding": "gzip",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(MAX_BYTES + 1)
            encoding = (response.headers.get("Content-Encoding") or "").lower()
    except urllib.error.HTTPError as error:
        raise FeedError("HTTP %d" % error.code)
    except urllib.error.URLError as error:
        raise FeedError("could not connect (%s)" % error.reason)
    except OSError as error:
        raise FeedError("could not connect (%s)" % (error or type(error).__name__))

    if len(data) > MAX_BYTES:
        raise FeedError("the feed is larger than 8 MB")
    if encoding == "gzip" or data[:2] == b"\x1f\x8b":
        try:
            unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = unpacker.decompress(data, MAX_BYTES * 4)
            if unpacker.unconsumed_tail:
                raise FeedError("the feed is too large once unpacked")
        except zlib.error as error:
            raise FeedError("could not unpack the feed (%s)" % error)
    return data


def _is_temporary(error: FeedError) -> bool:
    message = str(error)
    return message.startswith(("HTTP 5", "HTTP 429", "could not connect"))


def collect_feeds(
    feeds: List[dict],
    now: datetime,
    max_items: int = 30,
    timeout: float = 20.0,
    fetch: Callable = fetch_url,
    retry_wait: float = 0.0,
) -> Tuple[List[dict], List[dict]]:
    """Fetch every feed. Returns (items, one status per feed). A failing feed never raises."""
    items: List[dict] = []
    statuses: List[dict] = []
    seen_urls = set()

    for feed in feeds:
        status = {"name": feed["name"], "section": feed["section"], "ok": False, "items": 0, "error": None}
        try:
            try:
                data = fetch(feed["url"], timeout=timeout)
            except FeedError as error:
                if not (retry_wait and _is_temporary(error)):
                    raise
                time.sleep(retry_wait)
                data = fetch(feed["url"], timeout=timeout)
            parsed = (parse_page if feed.get("type") == "page" else parse_feed)(data, feed, now)
            if feed.get("match"):
                wanted = re.compile(feed["match"], re.IGNORECASE)
                parsed = [item for item in parsed if wanted.search(item["title"] + " " + item["summary"])]
            if feed.get("digest"):
                parsed = digest_by_day(parsed, feed)
        except FeedError as error:
            status["error"] = str(error)
        except Exception as error:  # one odd feed must not stop the morning's run
            status["error"] = "%s: %s" % (type(error).__name__, error)
        else:
            parsed.sort(key=lambda item: item["published"] or "", reverse=True)
            kept = 0
            for item in parsed:
                if kept >= max_items:
                    break
                if item["url"] in seen_urls:
                    continue
                seen_urls.add(item["url"])
                items.append(item)
                kept += 1
            status["ok"] = True
            status["items"] = kept
        statuses.append(status)
    return items, statuses
