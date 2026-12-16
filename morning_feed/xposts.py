"""X posts from a fixed list of accounts, fetched through an Apify actor.

The rule this module enforces: a post is kept only when its author's handle is
on the list. Whatever else the scraper returns is counted and dropped.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from html import unescape
from typing import Callable, List, Optional, Tuple
from urllib.parse import urlparse

from .dates import iso, parse_date

API = "https://api.apify.com/v2"
FINISHED = ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT")
_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_TCO = re.compile(r"https://t\.co/\w+")


class ApifyError(Exception):
    """The scraper could not be started, did not finish, or returned something unusable."""


# --------------------------------------------------------------------------- queries

def build_queries(
    handles: List[str],
    since: datetime,
    include_replies: bool = False,
    include_reposts: bool = False,
    per_query: int = 10,
    precise: bool = True,
) -> List[str]:
    """X search queries covering the handles, a few handles per query."""
    stamp = iso(since)
    when = "since:%s_%s_UTC" % (stamp[:10], stamp[11:19]) if precise else "since:%s" % stamp[:10]
    queries = []
    for start in range(0, len(handles), max(1, per_query)):
        batch = handles[start:start + max(1, per_query)]
        query = "(%s) %s" % (" OR ".join("from:" + handle for handle in batch), when)
        if not include_replies:
            query += " -filter:replies"
        if include_reposts:
            query += " include:nativeretweets"
        queries.append(query)
    return queries


# --------------------------------------------------------------------------- one post

def _first(mapping, *keys):
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _count(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().replace(",", "").isdigit():
        return int(value.strip().replace(",", ""))
    return None


def _web_url(value) -> Optional[str]:
    if not isinstance(value, str):
        return None
    parts = urlparse(value.strip())
    if parts.scheme in ("http", "https") and parts.netloc:
        return value.strip()
    return None


def _author(raw: dict) -> Tuple[Optional[str], str, Optional[str], bool]:
    author = _first(raw, "author", "user") or {}
    if not isinstance(author, dict):
        author = {}
    handle = _first(author, "userName", "username", "screen_name", "screenName", "handle")
    if not isinstance(handle, str) or not _HANDLE.match(handle.lstrip("@")):
        return None, "", None, False
    handle = handle.lstrip("@")
    name = _first(author, "name", "displayName")
    avatar = _web_url(_first(author, "profilePicture", "profile_image_url_https", "profileImageUrl", "avatar"))
    if avatar:
        avatar = avatar.replace("_normal.", "_x96.")
    verified = bool(_first(author, "isBlueVerified", "isVerified", "verified"))
    return handle, name if isinstance(name, str) else handle, avatar, verified


def _media(raw: dict) -> Tuple[List[dict], List[str]]:
    """Return (media for the page, the t.co links that stand for that media in the text)."""
    found = None
    for key in ("extendedEntities", "extended_entities", "entities"):
        container = raw.get(key)
        if isinstance(container, dict) and isinstance(container.get("media"), list) and container["media"]:
            found = container["media"]
            break
    if found is None and isinstance(raw.get("media"), list):
        found = raw["media"]

    media, shorts = [], []
    for entry in found or []:
        if isinstance(entry, str):
            url, kind = _web_url(entry), "photo"
        elif isinstance(entry, dict):
            url = _web_url(_first(entry, "media_url_https", "media_url", "thumbnail", "preview_image_url", "url"))
            kind = str(entry.get("type") or "photo").lower()
            short = entry.get("url")
            if isinstance(short, str) and _TCO.fullmatch(short):
                shorts.append(short)
                if url == short:
                    url = None
        else:
            continue
        if not url:
            continue
        kind = "video" if "video" in kind else "gif" if "gif" in kind else "photo"
        media.append({"type": kind, "url": url})
    return media[:4], shorts


def _links(raw: dict) -> List[dict]:
    entities = raw.get("entities")
    urls = entities.get("urls") if isinstance(entities, dict) else None
    links = []
    for entry in urls if isinstance(urls, list) else []:
        if not isinstance(entry, dict):
            continue
        short = entry.get("url")
        target = _web_url(_first(entry, "expanded_url", "expandedUrl", "unwound_url"))
        if not isinstance(short, str) or not target:
            continue
        display = entry.get("display_url")
        if not isinstance(display, str) or not display:
            display = re.sub(r"^https?://(www\.)?", "", target)
        links.append({"short": short, "url": target, "display": display})
    return links


def _status_id(url: str) -> Optional[str]:
    match = re.search(r"/status(?:es)?/(\d+)", url or "")
    return match.group(1) if match else None


def _quoted(raw: dict) -> Optional[dict]:
    quoted = _first(raw, "quoted_tweet", "quotedTweet", "quote", "quoted_status")
    if not isinstance(quoted, dict):
        return None
    handle, name, _avatar, _verified = _author(quoted)
    text = _first(quoted, "text", "fullText", "full_text")
    if not handle or not isinstance(text, str):
        return None
    tweet_id = _first(quoted, "id", "id_str", "tweetId")
    url = _web_url(_first(quoted, "url", "twitterUrl"))
    if not url or "/status/" not in url:
        url = "https://x.com/%s/status/%s" % (handle, tweet_id) if tweet_id else "https://x.com/" + handle
    return {
        "handle": handle,
        "name": name,
        "text": unescape(text).strip(),
        "url": url.replace("https://twitter.com/", "https://x.com/"),
    }


def normalise_post(raw) -> Optional[dict]:
    """Map one row from the scraper to the post shape. Returns None when it is not a readable post."""
    if not isinstance(raw, dict):
        return None
    if raw.get("type") not in (None, "tweet"):
        return None

    tweet_id = _first(raw, "id", "id_str", "tweetId", "tweet_id")
    if isinstance(tweet_id, bool) or not str(tweet_id or "").isdigit():
        return None
    tweet_id = str(tweet_id)

    text = _first(raw, "text", "fullText", "full_text")
    published = parse_date(_first(raw, "createdAt", "created_at"))
    handle, name, avatar, verified = _author(raw)
    if not isinstance(text, str) or published is None or handle is None:
        return None

    url = _web_url(_first(raw, "url", "twitterUrl"))
    if not url or "/status/" not in url:
        url = "https://x.com/%s/status/%s" % (handle, tweet_id)
    url = url.replace("https://twitter.com/", "https://x.com/")

    media, media_shorts = _media(raw)
    links = _links(raw)
    quoted = _quoted(raw)

    # The text ends with t.co links standing for attached media and for the quoted post.
    # Both are shown in their own right, so the links are removed from the text.
    drop = set(media_shorts)
    if quoted:
        quoted_id = _status_id(quoted["url"])
        for link in list(links):
            if quoted_id and _status_id(link["url"]) == quoted_id:
                drop.add(link["short"])
                links.remove(link)
    text = unescape(text)
    for short in drop:
        text = text.replace(short, "")
    text = "\n".join(" ".join(line.split()) for line in text.strip().splitlines()).strip()

    is_reply = bool(raw.get("isReply")) or bool(_first(raw, "inReplyToId", "in_reply_to_status_id_str"))
    is_repost = (
        bool(raw.get("isRetweet"))
        or isinstance(_first(raw, "retweeted_tweet", "retweeted_status", "retweet"), dict)
        or text.startswith("RT @")
    )

    return {
        "id": "x:" + tweet_id,
        "kind": "post",
        "section": "posts",
        "handle": handle,
        "name": name,
        "avatar": avatar,
        "verified": verified,
        "text": text,
        "url": url,
        "published": iso(published),
        "metrics": {
            "likes": _count(_first(raw, "likeCount", "favorite_count", "likes")) or 0,
            "reposts": _count(_first(raw, "retweetCount", "retweet_count", "retweets")) or 0,
            "replies": _count(_first(raw, "replyCount", "reply_count", "replies")) or 0,
            "quotes": _count(_first(raw, "quoteCount", "quote_count", "quotes")) or 0,
            "views": _count(_first(raw, "viewCount", "view_count", "views")),
        },
        "media": media,
        "links": links,
        "quoted": quoted,
        "is_reply": is_reply,
        "is_repost": is_repost,
    }


# --------------------------------------------------------------------------- Apify

def http_json(method: str, url: str, token: str, body=None, timeout: float = 60.0):
    """One JSON request to Apify. The token travels in a header and never in the URL."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            payload = json.loads(error.read().decode("utf-8"))
            detail = (payload.get("error") or {}).get("message") or ""
        except Exception:
            pass
        raise ApifyError("Apify answered HTTP %d%s" % (error.code, ": " + detail if detail else ""))
    except urllib.error.URLError as error:
        raise ApifyError("could not reach Apify (%s)" % error.reason)
    except (OSError, ValueError) as error:
        raise ApifyError("could not read Apify's answer (%s)" % (error or type(error).__name__))


def run_actor(
    actor: str,
    actor_input: dict,
    token: str,
    max_items: int,
    timeout: float = 300.0,
    http: Callable = http_json,
    sleep: Callable = time.sleep,
    clock: Callable = time.monotonic,
) -> List[dict]:
    """Start the actor, wait for it to finish, return the rows it produced."""
    deadline = clock() + timeout
    started = http("POST", "%s/acts/%s/runs" % (API, actor.replace("/", "~")), token, actor_input)
    run = started.get("data") if isinstance(started, dict) else None
    if not isinstance(run, dict) or not run.get("id"):
        raise ApifyError("Apify did not start the scraper run")
    run_id = run["id"]

    while run.get("status") not in FINISHED:
        if clock() > deadline:
            raise ApifyError("the scraper run did not finish within %d seconds" % int(timeout))
        sleep(2)
        polled = http("GET", "%s/actor-runs/%s?waitForFinish=30" % (API, run_id), token)
        run = polled.get("data") if isinstance(polled, dict) else None
        if not isinstance(run, dict):
            raise ApifyError("Apify stopped reporting on the scraper run")

    if run.get("status") != "SUCCEEDED":
        reason = run.get("statusMessage")
        raise ApifyError("the scraper run ended as %s%s" % (run.get("status"), ": %s" % reason if reason else ""))

    dataset = run.get("defaultDatasetId")
    if not dataset:
        raise ApifyError("the scraper run has no results to read")
    rows = http("GET", "%s/datasets/%s/items?format=json&clean=true&limit=%d" % (API, dataset, int(max_items)), token)
    if not isinstance(rows, list):
        raise ApifyError("the scraper results were not a list")
    return rows


def _shape(rows) -> dict:
    """Field names (never values) of the first row the scraper returned.

    Scrapers change their output without notice. This is what to look at when posts
    stop appearing or lose their pictures.
    """
    first = next((row for row in rows if isinstance(row, dict)), None)
    if first is None:
        return {}
    shape = {"fields": sorted(str(key) for key in first)[:80]}
    for key in ("author", "user", "entities", "extendedEntities", "extended_entities",
                "quoted_tweet", "quote", "retweeted_tweet"):
        value = first.get(key)
        if isinstance(value, dict):
            shape[key] = sorted(str(inner) for inner in value)[:60]
    for row in rows:
        media = row.get("media") if isinstance(row, dict) else None
        if isinstance(media, list) and media:
            entry = media[0]
            shape["media"] = sorted(str(inner) for inner in entry)[:40] if isinstance(entry, dict) else type(entry).__name__
            break
    return shape


# --------------------------------------------------------------------------- collect

def collect_posts(
    handles: List[str],
    settings: dict,
    now: datetime,
    token: Optional[str],
    run: Callable = run_actor,
    keep_rows: bool = False,
) -> Tuple[List[dict], dict]:
    """Fetch recent posts from the listed handles. Returns (posts, status). Never raises.

    With keep_rows the untouched scraper rows are returned in status["raw_rows"], for
    looking at what a scraper sends. The caller must take them out before reporting.
    """
    options = settings["x"]
    dropped = {"not_on_list": 0, "reply": 0, "repost": 0, "too_old": 0, "unreadable": 0}
    status = {
        "configured": False, "ok": False, "error": None, "since": None, "queries": [],
        "fetched": 0, "kept": 0, "per_account": {handle: 0 for handle in handles}, "dropped": dropped,
    }
    if not handles:
        status["error"] = "No accounts are listed in accounts.txt."
        return [], status
    if not token:
        status["error"] = (
            "X posts are off because no Apify token reached this run. Save it as a repository secret "
            "named APIFY_TOKEN: Settings, Secrets and variables, Actions, Secrets tab, New repository secret."
        )
        return [], status
    status["configured"] = True

    since = now - timedelta(hours=options["lookback_hours"])
    status["since"] = iso(since)
    listed = {handle.lower(): handle for handle in handles}
    max_items = int(options["max_posts_per_run"])

    def fetch(precise: bool) -> List[dict]:
        queries = build_queries(
            handles, since,
            include_replies=options["include_replies"], include_reposts=options["include_reposts"],
            per_query=options["handles_per_query"], precise=precise,
        )
        status["queries"] = queries
        # The actor applies maxItems to each query, so the run's total stays within the cap.
        per_query = max(20, max_items // len(queries))
        actor_input = {"searchTerms": queries, "maxItems": per_query, "queryType": "Latest"}
        actor_input.update(options.get("extra_input") or {})
        rows = run(options["actor"], actor_input, token, max_items)
        return rows if isinstance(rows, list) else []

    try:
        rows = fetch(precise=True)
        if not rows:
            # Some scrapers ignore the time-of-day form of "since:". The plain date always works.
            rows = fetch(precise=False)
    except Exception as error:
        message = str(error) if isinstance(error, ApifyError) else "%s: %s" % (type(error).__name__, error)
        status["error"] = message.replace(token, "***")
        return [], status

    status["fetched"] = len(rows)
    status["row_shape"] = _shape(rows)
    if keep_rows:
        status["raw_rows"] = rows
    posts, seen = [], set()
    for row in rows:
        post = normalise_post(row)
        if post is None:
            dropped["unreadable"] += 1
        elif post["handle"].lower() not in listed:
            dropped["not_on_list"] += 1
        elif post["is_repost"] and not options["include_reposts"]:
            dropped["repost"] += 1
        elif post["is_reply"] and not options["include_replies"]:
            dropped["reply"] += 1
        elif parse_date(post["published"]) < since:
            dropped["too_old"] += 1
        elif post["id"] not in seen:
            seen.add(post["id"])
            post["handle"] = listed[post["handle"].lower()]
            status["per_account"][post["handle"]] += 1
            posts.append(post)

    status["kept"] = len(posts)
    status["ok"] = True
    return posts, status
