"""The Features tab: everything Anthropic, OpenAI and xAI publish about their apps, tool by tool.

Runs in a job of its own (features.yml) and writes features.json to the branch feature-data, which the
page reads when it is opened. Reads the companies' own changelogs and nothing else:

- every changelog is read in full each time, and whatever was seen once is kept, also after it has
  dropped off the end of the changelog;
- where a company publishes the same releases in two places both are read, so one being late or
  broken doesn't lose anything;
- a changelog that can't be read, is suddenly empty, or no longer joins up with what was read last time
  is reported by name on the page. Silence never means "nothing new" unless the check really worked.

What the changelogs leave out (some launches are only announced on X) is added by hand or by the
scheduled Claude task in feature_extra.json. See docs/features.md.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .dates import iso, parse_date, utc_now
from .feeds import USER_AGENT, FeedError, fetch_url, strip_html

NOTES, EXTRA, NAMES = "feature_notes.json", "feature_extra.json", "feature_names.json"

# What the page shows, in this order.
COMPANIES = [
    {"id": "anthropic", "name": "Anthropic", "tools": [["claude", "Claude"], ["claude-code", "Claude Code"], ["claude-duet", "Claude Duet"]]},
    {"id": "openai", "name": "OpenAI", "tools": [["chatgpt", "ChatGPT"], ["codex", "Codex"]]},
    {"id": "grok", "name": "Grok", "tools": [["grok-bot", "Grok Bot"], ["grok", "Grok"], ["grok-build", "Grok Build"]]},
]
TOOLS = {tool: company["id"] for company in COMPANIES for tool, _ in company["tools"]}

CLAUDE = "https://claude.com/changelog"
SOURCES = [
    {"id": "claude", "name": "Claude changelog", "url": CLAUDE + "/rss.xml", "page": CLAUDE},
    {"id": "claude-pages", "name": "Claude changelog page", "url": CLAUDE, "page": CLAUDE},
    {"id": "claude-code", "name": "Claude Code changelog", "url": "https://code.claude.com/docs/en/changelog/rss.xml", "page": "https://code.claude.com/docs/en/changelog"},
    {"id": "claude-code-file", "name": "Claude Code's CHANGELOG file", "url": "https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md", "page": "https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md"},
    {"id": "claude-desktop", "name": "Claude Desktop changelog", "url": "https://claude.com/docs/cowork/changelog/rss.xml", "page": "https://claude.com/docs/cowork/changelog"},
    {"id": "openai", "name": "OpenAI release notes", "url": "https://openai.com/products/release-notes/rss.xml", "page": "https://openai.com/products/release-notes/"},
    {"id": "codex", "name": "ChatGPT and Codex changelog", "url": "https://learn.chatgpt.com/docs/changelog/rss.xml", "page": "https://learn.chatgpt.com/docs/changelog"},
    {"id": "codex-cli", "name": "Codex releases on GitHub", "url": "https://api.github.com/repos/openai/codex/releases/latest", "page": "https://github.com/openai/codex/releases"},
    {"id": "grok-bot", "name": "Grok Bot changelog", "url": "https://grok.com/product/bot/changelog/rss.xml", "page": "https://grok.com/product/bot/changelog"},
    {"id": "grok", "name": "Grok changelog", "url": "https://grok.com/product/grok/changelog/rss.xml", "page": "https://grok.com/product/grok/changelog"},
    {"id": "grok-build", "name": "Grok Build changelog", "url": "https://grok.com/product/build/changelog/rss.xml", "page": "https://grok.com/product/build/changelog"},
]

FORMAT = 2               # never raise this: a lower number in the saved state starts the collection afresh
FIRST_RUN_DAYS = 60      # how far back the page starts
FIRST_RUN_PAGES = 9      # pages of the Claude changelog read on the first run (20 entries each)
KEEP_ON_FIRST_RUN = 5    # but at least so many of every changelog
MAX_DETAILS = 60         # Claude changelog entries opened in one run
MAX_TRIES = 6
OTHER_LINES_DAYS = 90    # older versions keep only the number of their smaller changes
LINE_LIMIT, TEXT_LIMIT = 700, 6000


# ---------- reading text ----------

class _Blocks(HTMLParser):
    """An HTML fragment as a list of [kind, text], kind being "h", "p" or "li". A line inside a list
    inside a list carries the outer line in front: "Chat: Search is faster"."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: List[List[str]] = []
        self.lists: List[dict] = []
        self.text: List[str] = []
        self.bold = 0
        self.plain = False
        self.heading = False
        self.skip = 0

    def flush(self, kind="p"):
        text = " ".join("".join(self.text).replace("\xa0", " ").split())
        bold = bool(text) and not self.plain
        self.text, self.plain = [], False
        if not text:
            return
        if self.lists:
            self.lists[-1]["text"] = (self.lists[-1]["text"] + " " + text).strip()
        elif self.heading or kind == "h":
            self.blocks.append(["h", text])
        else:
            self.blocks.append(["h" if bold and len(text) < 80 else "p", text])

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "template", "svg"):
            self.skip += 1
        elif tag in ("b", "strong"):
            self.bold += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.flush()
            self.heading = True
        elif tag == "li":
            self.flush()
            self.lists.append({"text": "", "inner": False})
        elif tag in ("p", "div", "ul", "ol", "br", "tr", "table", "pre", "blockquote", "section", "figure", "hr"):
            self.flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template", "svg"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("b", "strong"):
            self.bold = max(0, self.bold - 1)
        elif re.fullmatch(r"h[1-6]", tag):
            self.flush("h")
            self.heading = False
        elif tag == "li" and self.lists:
            self.flush()
            line = self.lists.pop()
            if line["text"] and not line["inner"]:
                outer = self.lists[-1]["text"] if self.lists else ""
                text = outer.rstrip(" :") + ": " + line["text"] if outer and len(outer) < 90 else line["text"]
                self.blocks.append(["li", text])
            if self.lists:
                self.lists[-1]["inner"] = True
        elif tag in ("p", "div", "ul", "ol", "tr", "table", "pre", "blockquote", "section", "figure"):
            self.flush()

    def handle_data(self, data):
        if self.skip:
            return
        if data.strip() and not self.bold:
            self.plain = True
        self.text.append(data)


def blocks(html: str) -> List[List[str]]:
    parser = _Blocks()
    parser.feed(html or "")
    parser.close()
    parser.flush()
    return [[kind, _cut(text, LINE_LIMIT if kind == "li" else 1500)] for kind, text in parser.blocks]


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


_NEW_HEADING = re.compile(r"^(what.s )?new\b|\bfeatures?\b|^added\b|^highlights\b", re.I)
_OTHER_HEADING = re.compile(r"\b(fix(es|ed)?|bugs?|improve(d|ments?)|performance|chores?|documentation|docs|deprecat\w+|removed|changed|maintenance|known issues|reliability)\b", re.I)
_DROPPED_HEADING = re.compile(r"^(full )?changelog\b|^contributors\b|^new contributors\b", re.I)
_PREFIX = r"^(?:\[[^\]]+\]\s*|[A-Z][\w /.-]{1,30}:\s+)*"
_NEW_LINE = re.compile(_PREFIX + r"(?:Added|Add|New|Introduc\w+|Launch\w*|You can now|Now)\b")
_OTHER_LINE = re.compile(_PREFIX + r"(?:Fix\w*|Improv\w+|Chang\w+|Remov\w+|Updat\w+|Reduc\w+|Bug fixes|Various|Minor|Correct\w*|Restor\w+|Revert\w*|Deprecat\w+|Renam\w+|Refactor\w*|Polish\w*)\b", re.I)


# In a changelog without headings, words that give away a repair: "Pasted text no longer leaks …".
_REPAIR = re.compile(r"\bno longer\b|\binstead of\b|\bfewer\b|\bfaster\b|\bless memory\b", re.I)


def sort_lines(body: List[List[str]], undecided_new: bool) -> Tuple[List[str], List[str]]:
    """The lines of a release that bring something new, and all its other lines.

    The heading above a line decides; under a heading that says nothing about it ("General"), the line's
    own first word does. undecided_new is for changelogs that don't start their lines with such a word."""
    new, other, group, name = [], [], None, ""
    used = True
    for kind, text in body + [["h", ""]]:
        if kind == "h":
            # A heading with only sentences under it is a feature with its description.
            if not used and undecided_new and group is None and name:
                new.append(name)
            name, used = text, False
            group = "drop" if _DROPPED_HEADING.search(text) else "other" if _OTHER_HEADING.search(text) \
                else "new" if _NEW_HEADING.search(text) else None
        elif kind == "p":
            if group is None and name and undecided_new and not used:
                new.append(_cut(name + ": " + text, LINE_LIMIT))
                used = True
        elif group != "drop":
            used = True
            if group == "new":
                fresh = True
            elif group == "other":
                fresh = False
            else:
                fresh = bool(_NEW_LINE.search(text)) or (undecided_new and not _OTHER_LINE.search(text) and not _REPAIR.search(text))
            (new if fresh else other).append(text)
    return new, other


def _plain(text: str) -> str:
    text = re.sub(r"!?\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)", r"\1", text).replace("**", "")
    return " ".join(re.sub(r"(`+)(.+?)\1", r"\2", text).split())


def markdown_blocks(text: str) -> List[List[str]]:
    out: List[List[str]] = []
    joined = False   # whether the next plain line still belongs to the paragraph or list line above
    for line in text.splitlines():
        heading, bullet = re.match(r"^\s*#{1,6}\s+(.+)", line), re.match(r"^\s*[-*+]\s+(.+)", line)
        if heading or bullet:
            out.append(["h" if heading else "li", _plain((heading or bullet)[1])])
            joined = bool(bullet)
        elif not line.strip():
            joined = False
        elif joined:
            out[-1][1] += " " + _plain(line)
        else:
            out.append(["p", _plain(line)])
            joined = True
    return [[kind, _cut(words, LINE_LIMIT if kind == "li" else 1500)] for kind, words in out if words]


def read_body(text: str, title: str = "") -> List[List[str]]:
    """The text of an entry, which some feeds give as HTML and some as Markdown or plain text."""
    if re.search(r"</?(p|ul|ol|li|h[1-6]|div|br|strong|table)\b[^>]*>", text):
        body = blocks(text)
    else:
        # OpenAI's plain text loses its line breaks: "keep it visible.In Code Review, open …"
        body = markdown_blocks(re.sub(r"(?<=[a-z)\]][.!?])(?=[A-Z][a-z]+ )", "\n\n", text))
    return body[1:] if body and body[0][0] == "h" and _title_key(body[0][1]) == _title_key(title) else body


def _tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def read_feed(data: bytes) -> List[dict]:
    """The entries of an RSS or Atom feed, with their full text."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise FeedError("not a readable feed (%s)" % error)
    entries = []
    for node in root.iter():
        if _tag(node) not in ("item", "entry"):
            continue
        row = {"title": "", "url": "", "guid": "", "date": None, "html": "", "tags": [], "image": None}
        for child in node:
            name, text = _tag(child), "".join(child.itertext()).strip()
            if name == "title":
                row["title"] = strip_html(text)
            elif name == "link":
                row["url"] = row["url"] or (child.get("href") or text).strip()
            elif name in ("guid", "id"):
                row["guid"] = text
            elif name in ("pubDate", "published", "updated", "date"):
                moment = parse_date(text)
                if moment and (row["date"] is None or name != "updated"):
                    row["date"] = iso(moment)
            elif name in ("description", "summary", "encoded", "content"):
                if (child.get("medium") or child.get("type") or "").startswith("image"):
                    row["image"] = row["image"] or child.get("url")
                elif len(text) > len(row["html"]):
                    row["html"] = text
            elif name == "category":
                row["tags"].append((child.get("term") or text).strip().lower())
            elif name in ("thumbnail", "enclosure") and str(child.get("url") or "").startswith("https://"):
                row["image"] = row["image"] or child.get("url")
        if row["title"] or row["html"]:
            entries.append(row)
    return entries


# ---------- one reader for each changelog ----------

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:90]


def _release(ident: str, tools: List[str], title: str, url: str, date, body, undecided_new: bool) -> dict:
    new, other = sort_lines(body, undecided_new)
    # Pull request numbers at the end of a line say nothing to a reader: "(#68372, #68972)".
    new, other = ([re.sub(r"\s*\((?:[\w./-]*#\d+(?:,\s*)?)+\)\.?$", "", text) for text in lines] for lines in (new, other))
    return {"id": ident, "tools": tools, "kind": "release", "title": title, "url": url, "date": date, "new": new, "other": other}


def claude_feed(data: bytes) -> List[dict]:
    return [{"id": "claude:" + row["url"].rstrip("/").rsplit("/", 1)[-1], "kind": "post", "title": row["title"], "url": row["url"],
             "date": row["date"], "image": row["image"], "open": True} for row in read_feed(data) if "/changelog/" in row["url"]]


_LISTED = re.compile(r'<h2[^>]*>\s*<a\b[^>]*href="(?:https://claude\.com)?/changelog/([a-z0-9][\w-]*)"[^>]*>(.*?)</a>', re.S)
_LISTED_DATE = re.compile(r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2}, 20\d\d)\b")


def _american(text: str) -> Optional[str]:
    match = _LISTED_DATE.search(text)
    if not match:
        return None
    month, day, year = match[1].replace(",", "").split()
    try:
        return iso(datetime.strptime("%s %s %s +0000" % (month[:3], day, year), "%b %d %Y %z"))
    except ValueError:
        return None


def claude_list(data: bytes) -> List[dict]:
    page = data.decode("utf-8", "replace")
    page = re.sub(r"<(script|style)\b.*?</\1>", "", page, flags=re.S)
    rows, last = [], 0
    for match in _LISTED.finditer(page):
        dates = _LISTED_DATE.findall(page[last:match.start()])
        last = match.end()
        rows.append({"id": "claude:" + match[1], "kind": "post", "title": strip_html(match[2]), "url": CLAUDE + "/" + match[1],
                     "date": _american(dates[-1]) if dates else (rows[-1]["date"] if rows else None), "open": True})
    return rows


def claude_entry(data: bytes) -> dict:
    """What an entry's own page says: which products it is about, its text and its picture."""
    page = data.decode("utf-8", "replace")
    page = re.sub(r"<(script|style)\b.*?</\1>", "", page, flags=re.S)
    start = page.find("<h1")
    if start < 0:
        raise FeedError("the entry has no heading")
    stage = re.findall(r'href="/changelog\?stage=([a-z]+)"', page[max(0, start - 800):start])
    page = page[start:]
    end = page.find(">Earlier updates<")
    page = page[:end] if end > 0 else page
    article = re.search(r"<article\b[^>]*>(.*?)</article>", page, re.S)
    about = page[: article.start()] if article else page
    lead = re.search(r"</h1>\s*<p\b[^>]*>(.*?)</p>", about, re.S)
    image = re.search(r'<img\b[^>]*\bsrc="(https://assets\.claude\.com/[^"]+)"', article[1] if article else "")
    products = list(dict.fromkeys(re.findall(r'href="/changelog\?product=([a-z0-9-]+)"', about)))
    if not article and not products:
        raise FeedError("the entry could not be read")
    return {"products": products, "lead": strip_html(lead[1]) if lead else "", "body": blocks(article[1]) if article else [],
            "image": unescape(image[1]) if image else None, "stage": stage[-1] if stage else None}


def apply_entry(entry: dict, found: dict) -> None:
    entry.update({key: found[key] for key in ("lead", "stage") if found.get(key)})
    entry["image"] = found.get("image") or entry.get("image")
    tools = [tool for tool in found["products"] if tool in TOOLS]
    # An entry only for people who build on the API is left out. One without a known product is not:
    # better one too many under Claude than one that nobody sees.
    entry["left_out"] = not tools and bool(found["products"]) and set(found["products"]) <= {"claude-developer-platform", "claude-managed-agents"}
    entry["tools"] = tools or ["claude"]
    if entry["id"].startswith("claude:also-shipped"):   # the weekly list of smaller features
        entry["kind"] = "release"
        entry["new"], entry["other"] = sort_lines(found["body"], True)
    else:
        entry["body"] = found["body"]
    entry.pop("open", None)


def claude_code_feed(data: bytes) -> List[dict]:
    return [_release("claude-code:" + row["title"], ["claude-code"], "Claude Code " + row["title"], row["url"], row["date"], blocks(row["html"]), False)
            for row in read_feed(data) if re.fullmatch(r"\d+(\.\d+)+", row["title"])]


def claude_code_file(data: bytes) -> List[dict]:
    parts = re.split(r"^## +v?(\d+(?:\.\d+)+)[^\n]*$", data.decode("utf-8", "replace"), flags=re.M)
    return [_release("claude-code:" + version, ["claude-code"], "Claude Code " + version,
                     "https://code.claude.com/docs/en/changelog#" + version.replace(".", "-"), None, markdown_blocks(text), False)
            for version, text in list(zip(parts[1::2], parts[2::2]))[:40]]


def claude_desktop(data: bytes) -> List[dict]:
    return [_release("claude-desktop:" + row["title"].lstrip("v"), ["claude"], "Claude Desktop " + row["title"].lstrip("v"), row["url"], row["date"],
                     blocks(row["html"]), False) for row in read_feed(data)]


_APP_SUMMARY = re.compile(r"^(codex app|chatgpt for ios|chatgpt for android) updates\b", re.I)


def openai_notes(data: bytes) -> List[dict]:
    rows = []
    for row in read_feed(data):
        tags = " ".join(row["tags"])
        tools = [tool for tool in ("chatgpt", "codex") if tool in tags]
        if re.search(r"\bcodex\b", row["title"], re.I) and "codex" not in tools:
            tools.append("codex")
        app = _APP_SUMMARY.match(row["title"])
        rows.append({"id": "openai:" + _slug((row["guid"] or row["url"]).split("#")[-1] if "#" in (row["guid"] or row["url"]) else row["title"]),
                     "kind": "post", "title": row["title"], "url": row["url"], "date": row["date"], "image": row["image"],
                     "tools": tools or ["chatgpt"], "left_out": bool(tags) and not tools, "body": read_body(row["html"], row["title"]),
                     "same_as": app[1].lower() if app else None})
    return rows


_APP = re.compile(r"^(codex app|codex ide\w*|codex for \w+|chatgpt for (?:ios|android)|chatgpt desktop app)\b", re.I)


def codex_feed(data: bytes) -> List[dict]:
    rows = []
    for row in read_feed(data):
        cli = re.search(r"codex cli\D*(\d+\.\d+\.\d+)", row["title"], re.I)
        body = read_body(row["html"], row["title"])
        if cli:
            rows.append(_release("codex-cli:" + cli[1], ["codex"], "Codex CLI " + cli[1], row["url"], row["date"], body, True))
            continue
        ident = "codex:%s:%s" % ((row["date"] or "")[:10], _slug(row["title"]))
        tools = [tool for tool in ("chatgpt", "codex") if tool in row["title"].lower()] or ["chatgpt"]
        if re.match(r"chatgpt for (ios|android)", row["title"], re.I):
            tools = ["codex", "chatgpt"]   # this changelog only lists what is new for Codex in the phone apps
        if _APP.match(row["title"]) and any(kind == "li" for kind, _ in body):
            rows.append(_release(ident, tools, row["title"], row["url"], row["date"], body, True))
        else:
            rows.append({"id": ident, "kind": "post", "title": row["title"], "url": row["url"], "date": row["date"], "tools": tools, "body": body})
    return rows


def codex_releases(data: bytes) -> List[dict]:
    rows = []
    found = json.loads(data)
    for row in found if isinstance(found, list) else [found]:   # the whole list is over 30 MB, so only the newest is read
        stable = re.fullmatch(r"rust-v(\d+\.\d+\.\d+)", str(row.get("tag_name")))
        if stable and not row.get("draft") and not row.get("prerelease"):
            rows.append(_release("codex-cli:" + stable[1], ["codex"], "Codex CLI " + stable[1], row["html_url"], row.get("published_at"),
                                 markdown_blocks(row.get("body") or ""), True))
    return rows


def grok_reader(tool: str, name: str) -> Callable[[bytes], List[dict]]:
    def read(data: bytes) -> List[dict]:
        rows = []
        for row in read_feed(data):
            spot = (row["guid"] or row["url"]).split("#")[-1] if "#" in (row["guid"] or row["url"]) else (row["date"] or "")[:10] + "-" + _slug(row["title"])
            title = row["title"] if name.lower() in row["title"].lower() or tool != "grok-build" else name + ": " + row["title"]
            entry = _release(tool + ":" + spot, [tool], title, row["url"], row["date"], read_body(row["html"]), True)
            rows.append(entry)
        return rows
    return read


READERS: Dict[str, Callable[[bytes], List[dict]]] = {
    "claude": claude_feed, "claude-pages": claude_list, "claude-code": claude_code_feed, "claude-code-file": claude_code_file,
    "claude-desktop": claude_desktop, "openai": openai_notes, "codex": codex_feed, "codex-cli": codex_releases,
    "grok-bot": grok_reader("grok-bot", "Grok Bot"), "grok": grok_reader("grok", "Grok"), "grok-build": grok_reader("grok-build", "Grok Build"),
}
# The first name in a pair is the better text; the second only fills in what the first doesn't have (yet).
BACKUPS = {"claude-pages": "claude", "claude-code-file": "claude-code", "codex-cli": "codex"}


# ---------- one check ----------

def fetch(url: str) -> bytes:
    """GitHub allows far more reads with the workflow's own token."""
    token = os.environ.get("GH_TOKEN")
    if not (token and url.startswith("https://api.github.com/")):
        return fetch_url(url)
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise FeedError("HTTP %d" % error.code)
    except (OSError, http.client.HTTPException) as error:
        raise FeedError("could not connect (%s)" % error)


def fetch_patiently(fetch: Callable[[str], bytes], url: str, wait: float = 4.0) -> bytes:
    for attempt in range(3):
        try:
            return fetch(url)
        except FeedError as error:
            if attempt == 2 or re.match(r"HTTP 4(?!29|08)", str(error)):
                raise
            time.sleep(wait * (attempt + 1))
    raise AssertionError


def check(state: dict, fetch: Callable[[str], bytes], now: datetime, log: Callable = print, wait: float = 4.0) -> None:
    """Reads every changelog into state. Nothing that was read before is ever taken out."""
    entries, sources = state.setdefault("entries", {}), state.setdefault("sources", {})
    first = not state.get("started")
    state.setdefault("started", iso(now))
    state["format"] = FORMAT
    oldest = parse_date(state["started"]) - timedelta(days=FIRST_RUN_DAYS)
    # What was too old for the page at the start. It stays in the changelogs, so without this list it
    # would look new the next time.
    skipped = set(state.get("skipped") or [])
    for source in SOURCES:
        ident, status = source["id"], sources.setdefault(source["id"], {})
        known = set(status.get("known") or [])
        try:
            rows = READERS[ident](fetch_patiently(fetch, source["url"], wait))
            if not rows:
                raise FeedError("no entries found")
        except Exception as error:  # one broken changelog must not stop the others
            status.update(ok=False, error=str(error)[:200] or type(error).__name__, since=status.get("since") or iso(now))
            log("  %-18s FAILED: %s" % (ident, error))
            continue
        if ident == "claude-pages" and not known:
            for number in range(2, FIRST_RUN_PAGES + 1):
                try:
                    rows += claude_list(fetch_patiently(fetch, source["url"] + "?page=%d" % number, wait))
                except FeedError as error:
                    log("  page %d of the Claude changelog: %s" % (number, error))
            for tool in ("claude-duet",):   # few entries, so from the very beginning
                try:
                    for row in claude_list(fetch_patiently(fetch, source["url"] + "?product=" + tool, wait)):
                        rows.append(dict(row, always=True))
                except FeedError as error:
                    log("  %s: %s" % (tool, error))
        # If not one entry is known from last time, more came out than the changelog holds, and some may be missing.
        gap = bool(known) and len(rows) >= 5 and not any(row["id"] in known for row in rows)
        status.update(ok=True, error=None, since=None, checked=iso(now), count=len(rows))
        if gap:
            status["gap"] = iso(now)
        status["known"] = [row["id"] for row in rows][:400]
        added = 0
        newest = set() if known else {row["id"] for row in rows[:KEEP_ON_FIRST_RUN] if row.get("date")}   # a changelog that has been quiet for months still shows its last entries
        for row in rows:
            when = parse_date(row.get("date"))
            old = entries.get(row["id"])
            if old is None:
                always = row.pop("always", False)
                # Undated versions count only once there is something to compare them with.
                old_one = when < oldest if when else (first or not known) and ident == "claude-code-file"
                if row["id"] in skipped or (old_one and not always and row["id"] not in newest):
                    skipped.add(row["id"])
                    continue
                row.setdefault("date", None)
                entries[row["id"]] = dict(row, seen=iso(now), source=ident, dated=when is not None, date=row["date"] or iso(now))
                added += 1
                continue
            merge(old, row, ident, now)
        log("  %-18s %d entries, %d new%s" % (ident, len(rows), added, ", GAP" if gap else ""))

    state["skipped"] = sorted(skipped - set(entries))
    waiting = sorted((entry for entry in entries.values() if entry.get("open") and entry.get("tries", 0) < MAX_TRIES),
                     key=lambda entry: entry["date"], reverse=True)
    for entry in waiting[:MAX_DETAILS if not first else 10 * MAX_DETAILS]:
        try:
            apply_entry(entry, claude_entry(fetch_patiently(fetch, entry["url"], wait)))
        except Exception as error:   # the title is on the page already; the text follows with a later check
            entry["tries"] = entry.get("tries", 0) + 1
            log("  %s: %s" % (entry["id"], error))
    for entry in entries.values():
        entry.setdefault("tools", ["claude"])
        stamp_lines(entry, now)
    state["checked"] = iso(now)


def merge(old: dict, row: dict, source: str, now: datetime) -> None:
    """A changelog entry can still change after it came out: newer text wins, and nothing gets lost."""
    better = BACKUPS.get(source) != old.get("source") and source not in BACKUPS or source == old.get("source")
    if better:
        for key in ("title", "url", "new", "other", "body", "tools", "left_out", "same_as"):
            if row.get(key) is not None and row.get(key) != []:
                old[key] = row[key]
        old["source"] = source
    if row.get("image") and not old.get("image"):
        old["image"] = row["image"]
    if row.get("date") and (not old.get("dated") or (better and source != "claude-pages")):
        if not (old.get("dated") and row["date"][11:] == "00:00:00Z" and old["date"][:10] == row["date"][:10]):
            old["date"], old["dated"] = row["date"], True


def line_key(text: str) -> str:
    """Stays the same when only the end of a line is reworded, so a line marked as done stays marked."""
    return hashlib.sha1(" ".join(re.findall(r"\w+", text.lower()))[:80].encode()).hexdigest()[:8]


def stamp_lines(entry: dict, now: datetime) -> None:
    if entry["kind"] != "release":
        return
    before = entry.get("lines") or {}
    entry["lines"] = {line_key(text): before.get(line_key(text)) or iso(now) for text in entry.get("new") or []}


# ---------- what the page gets ----------

def _title_key(text: str) -> str:
    return " ".join(re.findall(r"\w+", str(text).lower()))


def load_json(path: Path, kind: type):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return kind()
    return value if isinstance(value, kind) else kind()


def extras(rows: List[dict], now: datetime) -> List[dict]:
    """Launches the changelogs left out, from feature_extra.json."""
    out = []
    for row in rows:
        tools = [tool for tool in (row.get("tools") if isinstance(row, dict) else None) or [] if tool in TOOLS]
        if not tools or not row.get("title") or not str(row.get("url") or "").startswith("https://") or not parse_date(row.get("date")):
            continue
        out.append({"id": "extra:" + _slug(row.get("id") or row["title"]), "kind": "post", "tools": tools, "title": str(row["title"])[:200],
                    "url": row["url"], "date": iso(parse_date(row["date"])), "seen": row.get("added") or row["date"], "source": "extra",
                    "lead": str(row.get("text") or "")[:1000], "body": []})
    return out


def visible(entries: List[dict]) -> List[dict]:
    """Without the API-only entries, and with a launch that two changelogs carry shown once."""
    rows, titles, apps = [], {}, {}
    for entry in entries:
        if entry["id"].startswith("codex:") and entry["kind"] == "release":
            for name in ("codex app", "chatgpt for ios", "chatgpt for android"):
                if entry["title"].lower().startswith(name):
                    apps.setdefault(name, set()).add(entry["date"][:10])
    order = {"openai": 1, "extra": 2}
    for entry in sorted(entries, key=lambda row: order.get(row.get("source"), 0)):
        if entry.get("left_out"):
            continue
        # "Codex app updates: …" is OpenAI's summary of a version that is here in full.
        if entry.get("same_as") and entry["date"][:10] in apps.get(entry["same_as"], ()):
            continue
        key = (TOOLS[entry["tools"][0]], _title_key(entry["title"]))
        twin = titles.get(key)
        if twin and abs(parse_date(twin["date"]) - parse_date(entry["date"])) <= timedelta(days=4):
            if entry["seen"] < twin["seen"]:   # keeps the marks and the note it got under its first name
                twin["id"], twin["seen"] = entry["id"], entry["seen"]
            twin["tools"] = list(dict.fromkeys(twin["tools"] + entry["tools"]))
            if len(json.dumps(entry.get("body") or [])) > len(json.dumps(twin.get("body") or [])):
                twin["body"] = entry["body"]
            continue
        row = dict(entry)
        titles[key] = row
        rows.append(row)
    return rows


GRADES = ("yes", "maybe", "no")   # for a video: for sure, he decides, only a devlog entry


def _version(ident: str) -> List[int]:
    return [int(part) for part in re.findall(r"\d+", ident)[:5]]


def plain_words(names: dict, key: str) -> Optional[dict]:
    """The friendly name, the plain line and the drawing of one feature, or None while they aren't
    written yet. "inside" is for changes behind the scenes, which get no drawing."""
    found = names.get(key)
    if not isinstance(found, dict) or not found.get("name") or not found.get("line"):
        return None
    words = {name: str(found[name])[:200] for name in ("name", "line", "art") if found.get(name)}
    if found.get("inside"):
        return dict(words, inside=True)
    if found.get("grade") in GRADES:
        words["grade"] = found["grade"]
        if found.get("why"):
            words["why"] = str(found["why"])[:200]
    return words


def _open(words: Optional[dict]) -> bool:
    return not words or not (words.get("inside") or words.get("grade"))


def page_data(state: dict, notes: dict, extra: List[dict], now: datetime, names: Optional[dict] = None) -> dict:
    rows, names = [], names or {}
    for entry in visible(list(state["entries"].values()) + extras(extra, now)):
        note = notes.get(entry["id"]) if isinstance(notes.get(entry["id"]), dict) else {}
        tools = list(entry["tools"])
        if "claude" in tools and "claude-duet" not in tools and "Claude Duet" in json.dumps([entry["title"], entry.get("lead"), entry.get("body")]):
            tools.append("claude-duet")   # Anthropic doesn't tag everything that reaches Duet as well
        row = {"id": entry["id"], "tools": tools, "title": entry["title"], "url": entry["url"], "date": entry["date"], "seen": entry["seen"]}
        for key in ("lead", "stage", "image"):
            if entry.get(key):
                row[key] = entry[key]
        if note.get("note"):
            row["note"] = str(note["note"])[:600]
        if entry["kind"] == "release":
            lines = entry.get("lines") or {}
            row["new"] = [[line_key(text), text] for text in entry.get("new") or []]
            for line in row["new"]:
                words = plain_words(names, entry["id"] + "#" + line[0])
                if words:
                    line.append(words)
            row["more"] = len(entry.get("other") or [])
            if now - parse_date(entry["date"]) < timedelta(days=OTHER_LINES_DAYS):
                row["other"] = entry.get("other") or []
            latest = max(lines.values(), default=entry["seen"])
            if latest > entry["seen"]:
                row["grew"] = latest
        else:
            body, size = [], 0
            for kind, text in entry.get("body") or []:
                size += len(text)
                if size > TEXT_LIMIT:
                    body.append(["p", "…"])
                    break
                body.append([kind, text])
            row["body"] = body
            words = plain_words(names, entry["id"])
            if words:
                row["plain"] = words
        rows.append(row)
    rows.sort(key=lambda row: (row["date"][:10], row["date"], _version(row["id"])), reverse=True)
    checks = []
    for source in SOURCES:
        status = state["sources"].get(source["id"]) or {}
        checks.append({"id": source["id"], "name": source["name"], "url": source["page"], "ok": bool(status.get("ok")), "checked": status.get("checked"),
                       "error": status.get("error"), "since": status.get("since"), "gap": status.get("gap"), "backup": BACKUPS.get(source["id"])})
    return {"checked": state["checked"], "started": state["started"], "companies": COMPANIES, "sources": checks, "entries": rows}


def unannounced(page: dict, notes: dict) -> List[dict]:
    """What Mahmut hasn't been told about: entries that came in after the start and have no note yet,
    and releases that got more features after their note was written."""
    out = []
    for row in page["entries"]:
        note = notes.get(row["id"]) if isinstance(notes.get(row["id"]), dict) else None
        fresh = row["seen"] > page["started"] or row["id"].startswith("extra:")
        count = len(row.get("new") or []) if "new" in row else 1
        if (note is None and fresh) or (note is not None and count > int(note.get("n") or 0) and "new" in row):
            out.append({"id": row["id"], "tools": row["tools"], "title": row["title"], "url": row["url"], "date": row["date"], "n": count,
                        "lead": row.get("lead"), "new": [line[1] for line in row.get("new") or []], "more": row.get("more", 0),
                        "text": "\n".join(text for _, text in row.get("body") or [])[:2500], "had": (note or {}).get("n")})
    return out


def unnamed(page: dict) -> List[dict]:
    """The features that still miss their friendly words or their grade for a video."""
    out = []
    for row in page["entries"]:
        about = {"tools": row["tools"], "from": row["title"], "url": row["url"]}
        if "new" in row:
            out += [dict(about, key=row["id"] + "#" + line[0], text=line[1]) for line in row["new"] if _open(line[2] if len(line) > 2 else None)]
        elif _open(row.get("plain")):
            text = " ".join([row.get("lead") or ""] + [text for _, text in row.get("body") or []]).strip()
            out.append(dict(about, key=row["id"], text=text[:1500]))
    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m morning_feed.features")
    parser.add_argument("--data", default="data", help="folder with the last run's features_state.json")
    parser.add_argument("--out", default="out", help="folder to write the files to")
    args = parser.parse_args(argv)
    path = Path(args.data) / "features_state.json"
    state: dict = {}
    if path.exists():
        # A damaged file must stop the run: starting afresh would overwrite everything collected so far.
        state = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(state["entries"], dict) and state["started"]
        if state.get("format", 0) < FORMAT:   # only for the trial runs of 29 December 2026
            state = {}
    else:
        print("No state from an earlier run: starting afresh.")
    now = utc_now()
    check(state, fetch, now)
    notes = load_json(Path(NOTES), dict)
    page = page_data(state, notes, load_json(Path(EXTRA), list), now, load_json(Path(NAMES), dict))
    todo = {"checked": page["checked"], "problems": [row for row in page["sources"] if not row["ok"] or row["gap"]], "entries": unannounced(page, notes), "unnamed": unnamed(page)}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, value in (("features_state.json", state), ("features.json", page), ("features_todo.json", todo)):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print("%d entries on the page, %d not announced yet, %d features without a name, %d sources with a problem" % (len(page["entries"]), len(todo["entries"]), len(todo["unnamed"]), len(todo["problems"])))
    counts: Dict[str, int] = {}
    for row in page["entries"]:
        for tool in row["tools"]:
            counts[tool] = counts.get(tool, 0) + 1
    print("  " + ", ".join("%s %d" % (tool, counts.get(tool, 0)) for tool in TOOLS))
    for company in COMPANIES:
        for tool, name in company["tools"]:
            for row in [row for row in page["entries"] if tool in row["tools"]][:4]:
                print("  %-12s %s  %s%s" % (tool, row["date"][:10], row["title"][:90], "  (%d new, %d other)" % (len(row["new"]), row["more"]) if "new" in row else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
