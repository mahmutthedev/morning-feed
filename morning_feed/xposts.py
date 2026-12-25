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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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
    size = max(1, per_query)
    batches = [handles[start:start + size] for start in range(0, len(handles), size)]
    if size > 1 and len(batches) > 1 and len(batches[-1]) == 1:
        # A search for one account alone also returns its reposts, which are paid for and then
        # thrown away. A lone last account joins the group before it instead.
        batches[-2].extend(batches.pop())
    queries = []
    for batch in batches:
        query = "(%s) %s" % (" OR ".join("from:" + handle for handle in batch), when)
        if not include_replies:
            query += " -filter:replies"
        if include_reposts:
            query += " include:nativeretweets"
        queries.append(query)
    return queries


# --------------------------------------------------------------------------- one post

MAX_VIDEO_BITRATE = 2_500_000  # about 720p: sharp enough to watch in the feed, light enough to start quickly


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


def _https_url(value) -> Optional[str]:
    url = _web_url(value)
    return url if url and url.startswith("https://") else None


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


def _video_file(entry: dict) -> Optional[str]:
    """The mp4 to play: the best one that is not heavier than about 720p, else the lightest."""
    info = entry.get("video_info") or entry.get("videoInfo")
    variants = info.get("variants") if isinstance(info, dict) else None
    files = []
    for variant in variants if isinstance(variants, list) else []:
        if not isinstance(variant, dict) or "mp4" not in str(variant.get("content_type") or variant.get("contentType") or ""):
            continue
        url = _https_url(variant.get("url"))
        if url:
            files.append((_count(variant.get("bitrate")) or 0, url))
    if not files:
        return None
    light = [item for item in files if item[0] <= MAX_VIDEO_BITRATE]
    return max(light)[1] if light else min(files)[1]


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
            url = _web_url(entry)
            if url:
                media.append({"type": "photo", "url": url})
            continue
        if not isinstance(entry, dict):
            continue
        url = _web_url(_first(entry, "media_url_https", "media_url", "mediaUrl", "thumbnail", "preview_image_url", "url"))
        short = entry.get("url")
        if isinstance(short, str) and _TCO.fullmatch(short):
            shorts.append(short)
            if url == short:
                url = None
        if not url:
            continue
        kind = str(entry.get("type") or "photo").lower()
        kind = "video" if "video" in kind else "gif" if "gif" in kind else "photo"
        item = {"type": kind, "url": url}
        size = entry.get("original_info") or entry.get("originalInfo") or entry
        if isinstance(size, dict):
            width, height = _count(size.get("width")), _count(size.get("height"))
            if width and height:
                item["w"], item["h"] = width, height
        if kind != "photo":
            playable = _video_file(entry)
            if playable:
                item["video"] = playable
            info = entry.get("video_info") or {}
            length = _count(info.get("duration_millis")) if isinstance(info, dict) else None
            if length:
                item["duration"] = int(round(length / 1000.0))
        media.append(item)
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


def _card_values(card: dict) -> dict:
    """A link card's values by name, whichever of X's two layouts the scraper passed on."""
    values = card.get("binding_values") or card.get("bindingValues")
    pairs = []
    if isinstance(values, list):
        pairs = [(entry.get("key"), entry.get("value")) for entry in values if isinstance(entry, dict)]
    elif isinstance(values, dict):
        pairs = list(values.items())
    found = {}
    for key, value in pairs:
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        if isinstance(value.get("string_value"), str):
            found[key] = value["string_value"]
        elif isinstance(value.get("image_value"), dict):
            found[key] = value["image_value"].get("url")
    return found


def _card_and_poll(raw: dict, links: List[dict]) -> Tuple[Optional[dict], Optional[List[dict]], Optional[str]]:
    """Return (link card, poll choices, the t.co link the card stands for)."""
    card = raw.get("card")
    if not isinstance(card, dict):
        return None, None, None
    values = _card_values(card)

    choices = []
    for number in range(1, 5):
        label = values.get("choice%d_label" % number)
        if isinstance(label, str) and label:
            choices.append({"label": label, "votes": _count(values.get("choice%d_count" % number)) or 0})
    if len(choices) >= 2:
        return None, choices, None

    short = card.get("url") if isinstance(card.get("url"), str) else values.get("card_url")
    target = None
    for link in links:
        if link["short"] == short:
            target = link["url"]
    target = target or _web_url(short if short and not _TCO.fullmatch(str(short)) else None)
    title = values.get("title")
    if not (isinstance(title, str) and title.strip() and target):
        return None, None, None
    image = None
    for key in ("summary_photo_image_large", "photo_image_full_size_large", "thumbnail_image_large",
                "summary_photo_image", "photo_image_full_size", "thumbnail_image", "player_image_large", "player_image"):
        image = _https_url(values.get(key))
        if image:
            break
    domain = values.get("vanity_url") or values.get("domain") or urlparse(target).netloc
    return {
        "title": title.strip(),
        "description": (values.get("description") or "").strip(),
        "domain": re.sub(r"^www\.", "", str(domain)),
        "image": image,
        "url": target,
    }, None, short


def _status_id(url: str) -> Optional[str]:
    match = re.search(r"/status(?:es)?/(\d+)", url or "")
    return match.group(1) if match else None


def _tidy(text: str, drop) -> str:
    text = unescape(text)
    for short in drop:
        text = text.replace(short, "")
    return "\n".join(" ".join(line.split()) for line in text.strip().splitlines()).strip()


def _body(raw: dict) -> Optional[dict]:
    """What a post and a quoted post have in common. None when it is not a readable post."""
    handle, name, avatar, verified = _author(raw)
    text = _first(raw, "text", "fullText", "full_text")
    if handle is None or not isinstance(text, str):
        return None
    tweet_id = _first(raw, "id", "id_str", "tweetId", "tweet_id")
    tweet_id = str(tweet_id) if not isinstance(tweet_id, bool) and str(tweet_id or "").isdigit() else None

    url = _web_url(_first(raw, "url", "twitterUrl"))
    if not url or "/status/" not in url:
        url = "https://x.com/%s/status/%s" % (handle, tweet_id) if tweet_id else "https://x.com/" + handle
    published = parse_date(_first(raw, "createdAt", "created_at"))
    media, media_shorts = _media(raw)
    return {
        "tweet_id": tweet_id,
        "handle": handle,
        "name": name,
        "avatar": avatar,
        "verified": verified,
        "text": text,
        "url": url.replace("https://twitter.com/", "https://x.com/"),
        "published": iso(published) if published else None,
        "media": media,
        "links": _links(raw),
        "drop": set(media_shorts),
    }


def _quoted(raw: dict) -> Optional[dict]:
    quoted = _first(raw, "quoted_tweet", "quotedTweet", "quote", "quoted_status")
    body = _body(quoted) if isinstance(quoted, dict) else None
    if body is None:
        return None
    return {
        "handle": body["handle"],
        "name": body["name"],
        "avatar": body["avatar"],
        "verified": body["verified"],
        "text": _tidy(body["text"], body["drop"]),
        "url": body["url"],
        "published": body["published"],
        "links": body["links"],
        "media": body["media"],
    }


def normalise_post(raw) -> Optional[dict]:
    """Map one row from the scraper to the post shape. Returns None when it is not a readable post."""
    if not isinstance(raw, dict):
        return None
    if raw.get("type") not in (None, "tweet"):
        return None
    body = _body(raw)
    if body is None or body["tweet_id"] is None or body["published"] is None:
        return None

    links = body["links"]
    quoted = _quoted(raw)
    card, poll, card_short = _card_and_poll(raw, links)

    # The text carries t.co links standing for attached media, for the quoted post and for
    # the link card. Each of those is shown in its own right, so its link leaves the text.
    drop = set(body["drop"])
    if quoted:
        quoted_id = _status_id(quoted["url"])
        for link in list(links):
            if quoted_id and _status_id(link["url"]) == quoted_id:
                drop.add(link["short"])
                links.remove(link)
    if card and card_short and body["text"].rstrip().endswith(card_short):
        drop.add(card_short)
        links[:] = [link for link in links if link["short"] != card_short]
    text = _tidy(body["text"], drop)

    article = raw.get("article")
    if isinstance(article, dict) and article:
        article = {
            "title": str(_first(article, "title") or "").strip(),
            "preview": str(_first(article, "preview_text", "previewText", "description") or "").strip(),
        }
    else:
        article = None

    is_reply = bool(raw.get("isReply")) or bool(_first(raw, "inReplyToId", "in_reply_to_status_id_str"))
    is_repost = (
        bool(raw.get("isRetweet"))
        or isinstance(_first(raw, "retweeted_tweet", "retweeted_status", "retweet"), dict)
        or text.startswith("RT @")
    )

    return {
        "id": "x:" + body["tweet_id"],
        "kind": "post",
        "section": "posts",
        "handle": body["handle"],
        "name": body["name"],
        "avatar": body["avatar"],
        "verified": body["verified"],
        "text": text,
        "url": body["url"],
        "published": body["published"],
        "metrics": {
            "likes": _count(_first(raw, "likeCount", "favorite_count", "likes")) or 0,
            "reposts": _count(_first(raw, "retweetCount", "retweet_count", "retweets")) or 0,
            "replies": _count(_first(raw, "replyCount", "reply_count", "replies")) or 0,
            "quotes": _count(_first(raw, "quoteCount", "quote_count", "quotes")) or 0,
            "views": _count(_first(raw, "viewCount", "view_count", "views")),
        },
        "media": body["media"],
        "links": links,
        "quoted": quoted,
        "card": card,
        "poll": poll,
        "article": article,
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


class RunRows(list):
    """The rows of a finished run, plus what Apify said about the run itself."""

    info: dict = {}


def _log_tail(run_id: str, token: str, lines: int = 25) -> List[str]:
    """The last lines the scraper logged. Only for the report; never fails the run."""
    request = urllib.request.Request("%s/actor-runs/%s/log" % (API, run_id))
    request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read(400_000).decode("utf-8", "replace")
    except Exception:
        return []
    return [line[:300].replace(token, "***") for line in text.strip().splitlines()[-lines:]]


def run_actor(
    actor: str,
    actor_input: dict,
    token: str,
    max_items: int,
    timeout: float = 150.0,  # good runs take about 25 seconds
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
            return _stop_slow_run(run, token, max_items, timeout, http)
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
    result = RunRows(rows)
    stats = run.get("stats") if isinstance(run.get("stats"), dict) else {}
    result.info = {
        "status_message": run.get("statusMessage"),
        "options": run.get("options"),
        "seconds": stats.get("runTimeSecs"),
        "cost_usd": run.get("usageTotalUsd"),
        "charged": run.get("chargedEventCounts"),
        "log_tail": _log_tail(run_id, token) if http is http_json else [],
    }
    return result


def _stop_slow_run(run: dict, token: str, max_items: int, timeout: float, http: Callable) -> List[dict]:
    """A run that takes too long is stopped on Apify, so it costs nothing more, and what it saved is kept.

    The new scraper waits by itself when X has no capacity, sometimes for many minutes. Stopping it
    lets the update try that group again later instead of sitting on one run.
    """
    try:
        http("POST", "%s/actor-runs/%s/abort" % (API, run["id"]), token)
    except Exception:  # best effort: the run stops by itself in the end
        pass
    rows = []
    dataset = run.get("defaultDatasetId")
    if dataset:
        try:
            got = http("GET", "%s/datasets/%s/items?format=json&clean=true&limit=%d" % (API, dataset, int(max_items)), token)
            rows = got if isinstance(got, list) else []
        except Exception:
            rows = []
    if not rows:
        raise ApifyError("the scraper run did not finish within %d seconds and was stopped" % int(timeout))
    result = RunRows(rows)
    result.info = {"status_message": "Saved %d tweets, then the run stopped: it did not finish within %d seconds"
                   % (len(rows), int(timeout)), "log_tail": []}
    return result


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

RUN_LIMIT_ON_FREE_PLAN = 200  # clearcaption: about 10 requests (~200 posts) per run on the free plan


# When Apify holds a run back (its free queue is busy, or the hourly fair-use limit), wait and ask
# again, waiting a little longer each time: 1, 2, 3, 4, then 5 minutes, about half an hour in all.
# The waits are shared by the whole update, so it ends inside the job's 60 minutes. On 18 Dec a
# busy queue held runs for more than 5.5 minutes and had cleared 8 minutes later.
HELD_RETRY_WAITS = (60, 120, 180, 240, 300, 300, 300, 300)

# Scweet says "The service is at its capacity for a moment. Please retry in a few minutes." and ends as a success.
HELD_BACK = re.compile(r"fair-use|limit reached|status=\w*_SKIP|at its capacity|retry in a few minutes", re.IGNORECASE)


def _held_back(rows) -> Optional[str]:
    """Apify's own words when a run came back empty because the plan held it back, otherwise None.

    On the free plan this scraper has an hourly fair-use limit. A run over the limit still ends
    as a success, with no posts, so without this check it looks like nobody posted.
    """
    info = getattr(rows, "info", None)
    if rows or not isinstance(info, dict):
        return None
    message = str(info.get("status_message") or "")
    if HELD_BACK.search(message):
        return message
    for line in info.get("log_tail") or []:
        if HELD_BACK.search(str(line)):
            return str(line).split("Z ", 1)[-1]
    return None


# Failures worth trying again: X had no capacity, or the scraper's data provider did not answer.
TRY_AGAIN = re.compile(r"no_capacity|did not respond|temporarily unavailable|HTTP 5\d\d|run stopped|did not finish", re.IGNORECASE)


# xquik/x-tweet-scraper ends a run as a success when some of its searches failed because it was busy
# ("Xquik was busy, so 2 targets failed"). Asking again shortly after usually gets them.
_BUSY = re.compile(r"was busy, so \d+ targets? failed", re.IGNORECASE)
BUSY_WAIT = 20
BUSY_RETRIES = 3


def _busy(result) -> bool:
    rows, error = result
    info = getattr(rows, "info", None)
    return not error and isinstance(info, dict) and bool(_BUSY.search(str(info.get("status_message") or "")))


# A scraper that will not run for this account at all ("requires a paid Apify plan", a used-up trial,
# a discontinued actor). Its empty answer is a refusal, not "nobody posted", so the next scraper is asked.
REFUSED = re.compile(r"requires a paid|paid (apify )?plan|upgrade to|not available on (the )?free|trial (has )?(ended|expired)"
                     r"|trial.{0,20}used up|permanently discontinued|410 gone|subscribe to", re.IGNORECASE)


def _refused(rows) -> Optional[str]:
    info = getattr(rows, "info", None)
    if rows or not isinstance(info, dict):
        return None
    message = str(info.get("status_message") or "")
    return message if REFUSED.search(message) else None


SKIPPED = re.compile(r"skipped \d+|could not find \d+ target", re.IGNORECASE)


def _try_again(result) -> bool:
    """True when a run failed, or stopped partway, for a reason that a later try can fix."""
    rows, error = result
    if error:
        return bool(TRY_AGAIN.search(error))
    info = getattr(rows, "info", None)
    return isinstance(info, dict) and "run stopped" in str(info.get("status_message") or "").lower()


def scweet_row(row):
    """altimis/scweet keeps X's own tweet object under `tweet`: lift the id, link, media and entities."""
    if not isinstance(row, dict):
        return row
    merged = dict(row)
    inner = row.get("tweet") if isinstance(row.get("tweet"), dict) else {}
    merged["id"] = str(inner.get("rest_id") or row.get("id") or "").replace("tweet-", "")
    if row.get("tweet_url"):
        merged["url"] = row.get("tweet_url")
    if isinstance(inner.get("media"), list) and inner["media"]:
        merged["media"] = inner["media"]
    legacy = inner.get("legacy") if isinstance(inner.get("legacy"), dict) else inner
    for key in ("extended_entities", "entities", "quoted_status", "retweeted_status", "card"):
        if key not in merged and legacy.get(key) is not None:
            merged[key] = legacy[key]
    return merged


def _missed_a_page(info: dict) -> bool:
    return any(re.search(r"unrec_pages=[1-9]", line) for line in info.get("log_tail") or [])


def collect_posts(
    handles: List[str],
    settings: dict,
    now: datetime,
    token: Optional[str],
    run: Callable = run_actor,
    keep_rows: bool = False,
    sleep: Callable = time.sleep,
    progress: Optional[Callable] = None,
    clock: Callable = time.time,
    log: Callable = lambda message: None,
    budget_seconds: float = 35 * 60,
) -> Tuple[List[dict], dict]:
    """Fetch recent posts from the listed handles. Returns (posts, status). Never raises.

    The handles are split into small groups and each group gets its own scraper run,
    because a run returns a limited number of posts. One failed group does not lose the rest.

    With keep_rows the untouched scraper rows are returned in status["raw_rows"], for
    looking at what a scraper sends. The caller must take them out before reporting.

    progress(posts, status) is called before each wait for a held-back run, with what has come in
    so far: status["in_progress"] is True, status["not_checked"] lists the accounts still to come
    and status["next_try_at"] says when the next try starts. The caller can publish that page.
    """
    options = settings["x"]

    def new_status():
        return {
            "configured": False, "ok": False, "error": None, "since": None, "queries": [],
            "fetched": 0, "kept": 0, "per_account": {handle: 0 for handle in handles},
            "dropped": {"not_on_list": 0, "reply": 0, "repost": 0, "too_old": 0, "unreadable": 0},
            "runs": 0, "failed_runs": 0, "capped_runs": 0,
        }

    status = new_status()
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

    def explain(error: Exception) -> str:
        message = str(error) if isinstance(error, ApifyError) else "%s: %s" % (type(error).__name__, error)
        return message.replace(token, "***")

    def one_run(query: str, cap: int):
        started = clock()
        rows, error = _one_run(query, cap)
        group = " ".join(re.findall(r"from:\w+", query))
        said = error or str((getattr(rows, "info", None) or {}).get("status_message") or "")
        log("scraper %s: %d posts in %d s. %s" % (group, len(rows or []), clock() - started, said[:160]))
        return rows, error

    def _one_run(query: str, cap: int):
        # A run can carry several searches, one per line (x.queries_per_run). Each search keeps
        # its own cap, so one busy account cannot crowd out the others.
        terms = query.split("\n")
        if options.get("input_style") == "scweet":
            actor_input = {"search_terms": terms, "search_sort": "Latest", "max_items": cap * len(terms),
                           "per_input_limit": cap}
        else:
            actor_input = {"searchTerms": terms, "maxItems": cap * len(terms), "queryType": "Latest"}
            if len(terms) > 1:
                actor_input["maxItemsPerTarget"] = cap
        actor_input.update(options.get("extra_input") or {})
        cap = cap * len(terms)
        extra = {"timeout": float(options["run_timeout_seconds"])} if options.get("run_timeout_seconds") and run is run_actor else {}
        try:
            rows = run(options["actor"], actor_input, token, cap, **extra)
            if options.get("input_style") == "scweet" and isinstance(rows, list):
                adapted = RunRows([scweet_row(row) for row in rows])
                adapted.info = getattr(rows, "info", None)
                rows = adapted
            rows = rows if isinstance(rows, list) else []
            info = getattr(rows, "info", None)
            if info and _missed_a_page(info):
                # The scraper said it could not read one page of results: ask once more and keep both.
                again = run(options["actor"], actor_input, token, cap)
                merged = RunRows(list(rows) + (list(again) if isinstance(again, list) else []))
                merged.info = dict(info, retried=True)
                rows = merged
            return rows, None
        except Exception as error:  # one group failing must not lose the others
            return None, explain(error)

    waits = list(HELD_RETRY_WAITS)
    holds = {"times": 0, "waited_seconds": 0}
    # The whole X part must end in time for the page to be published inside the job's 60 minutes.
    begun = clock()

    def fetch(precise: bool):
        queries = build_queries(
            handles, since,
            include_replies=options["include_replies"], include_reposts=options["include_reposts"],
            per_query=options["handles_per_query"], precise=precise,
        )
        cap = max(20, max_items // len(queries))
        per_run = max(1, int(options.get("queries_per_run", 1)))
        queries = ["\n".join(queries[start:start + per_run]) for start in range(0, len(queries), per_run)]
        workers = max(1, min(int(options.get("parallel_runs", 1)), len(queries)))
        def attempt(query, done):
            took = clock()
            result = one_run(query, cap)
            took = clock() - took
            kept = []  # rows from a run that stopped partway are kept when it is asked again
            busy_tries = 0
            while True:
                if clock() - begun + took > budget_seconds:
                    break  # another try would not finish in time: the next scraper takes over
                if _busy(result) and busy_tries < BUSY_RETRIES:
                    # Only some searches failed because the scraper was busy: ask again soon.
                    busy_tries += 1
                    wait = BUSY_WAIT
                elif (_held_back(result[0]) or _try_again(result)) and waits \
                        and clock() - begun + waits[0] < budget_seconds:
                    wait = waits.pop(0)
                    holds["times"] += 1
                    holds["waited_seconds"] += wait
                    if progress is not None:
                        report_progress(queries, cap, done + [result], wait)
                else:
                    break
                kept.extend(result[0] or [])
                sleep(wait)
                took = clock()
                result = one_run(query, cap)
                took = clock() - took
            if kept:
                merged = RunRows(kept + list(result[0] or []))
                merged.info = getattr(result[0], "info", None)
                result = (merged, result[1])
            return result

        if workers == 1:
            results = []
            for query in queries:
                if clock() - begun > budget_seconds:
                    log("out of time: the groups left are handed on")
                    break
                result = attempt(query, results)
                results.append(result)
                if _held_back(result[0]):
                    break  # the plan is holding runs back, so the rest would come back empty too
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(lambda query: attempt(query, []), queries))
        return queries, cap, results

    def report_progress(queries, cap, results, wait):
        try:
            posts, partial = summarise(queries, cap, results)
            partial["in_progress"] = True
            partial["next_try_at"] = iso(datetime.fromtimestamp(clock() + wait, tz=timezone.utc))
            progress(posts, partial)
        except Exception:  # a page that can't be shown early must not stop the update
            pass

    def summarise(queries, cap, results):
        status = new_status()
        status["configured"] = True
        status["since"] = iso(since)
        dropped = status["dropped"]
        return _summarise(status, dropped, queries, cap, results)

    def _summarise(status, dropped, queries, cap, results):
        status["queries"] = queries
        status["runs"] = len(results)
        if holds["times"]:
            # How long Apify held runs back, so the cool-down can be measured over several mornings.
            status["held"] = dict(holds, cleared=not _held_back(results[-1][0]))
        def names(indexes):
            return [listed[name.lower()] for index in sorted(indexes)
                    for name in re.findall(r"from:(\w+)", queries[index]) if name.lower() in listed]

        reasons = [_held_back(group) for group, _error in results]
        held = [index for index, reason in enumerate(reasons) if reason]
        held += range(len(results), len(queries))  # the ones after it were never started
        # Runs that still failed for lack of capacity: their accounts were not checked either.
        failed = [index for index, result in enumerate(results)
                  if (result[1] and _try_again(result)) or _busy(result)]
        # A run that says it skipped some searches ("Read 7 targets & skipped 1") does not say which:
        # its accounts that came back with nothing count as not checked, so the next scraper asks for them.
        skipped = []
        for index, (group, error) in enumerate(results):
            info = getattr(group, "info", None)
            if not error and isinstance(info, dict) and SKIPPED.search(str(info.get("status_message") or "")):
                authors = {str(_author(row)[0] or "").lower() for row in group if isinstance(row, dict)}
                skipped += [name for name in names([index]) if name.lower() not in authors]
        refused = [index for index, (group, error) in enumerate(results)
                   if _refused(group) or (error and REFUSED.search(error))]
        if held or failed or skipped or refused:
            missing = set(names(set(held) | set(failed) | set(refused))) | set(skipped)
            status["not_checked"] = [handle for handle in handles if handle in missing]
        if refused and len(refused) == len(results):
            said = _refused(results[refused[0]][0]) or results[refused[0]][1]
            status["error"] = "The scraper refused to run: %s" % said[:200].replace(token, "***")

        errors = [error for _rows, error in results if error]
        status["failed_runs"] = len(errors)
        if errors and len(errors) == len(results):
            status["error"] = errors[0]
            return [], status
        if errors:
            status["warning"] = "%d of %d scraper runs failed: %s" % (len(errors), len(results), errors[0])

        if held:
            missed = names(held)
            said = next((reason for reason in reasons if reason), "the update ran out of time before reaching them")
            said = said.split(", or upgrade")[0][:160].replace(token, "***")
            if len(held) == len(queries):
                status["error"] = "Apify's free plan held the scraper back before any account was checked. Apify said: %s." % said
            else:
                note = (
                    "Apify's free plan held the scraper back partway, so %d of %d accounts were not checked in this "
                    "update. The next update looks back %d hours and picks up what was missed. Apify said: %s."
                    % (len(missed), len(handles), options["lookback_hours"], said)
                )
                status["warning"] = "%s %s" % (status["warning"], note) if status.get("warning") else note

        rows = []
        for group, _error in results:
            if group is None:
                continue
            rows.extend(group)
            if cap > RUN_LIMIT_ON_FREE_PLAN and len(group) == RUN_LIMIT_ON_FREE_PLAN:
                status["capped_runs"] += 1
            info = getattr(group, "info", None)
            if info:
                if status.get("run") is None:
                    # The log itself is not published: it names the Apify account. Only the notes below are kept.
                    status["run"] = {key: value for key, value in info.items() if key != "log_tail"}
                notes = [line.split("Z ", 1)[-1] for line in info.get("log_tail") or []
                         if re.search(r"PlanAccess|RunSummary|max pay|limit|quota|rate", line, re.IGNORECASE)
                         and "user_id" not in line]
                status.setdefault("run_log", []).append(
                    {"rows": len(group), "message": (info.get("status_message") or "")[:40], "notes": notes[:6]})

        status["fetched"] = len(rows)
        status["row_shape"] = _shape(rows)
        returned = {handle: 0 for handle in handles}  # rows per account before anything is left out
        for row in rows:
            author = (row.get("author") or {}) if isinstance(row, dict) else {}
            name = str(author.get("userName") or author.get("username") or author.get("screen_name") or "").lower() if isinstance(author, dict) else ""
            if name in listed:
                returned[listed[name]] += 1
        status["returned_per_account"] = returned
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
        status["ok"] = status["error"] is None
        return posts, status

    queries, cap, results = fetch(precise=True)
    if all(rows == [] and not _held_back(rows) and not _refused(rows) for rows, _error in results):
        # Some scrapers ignore the time-of-day form of "since:". The plain date always works.
        queries, cap, results = fetch(precise=False)
    return summarise(queries, cap, results)


# --------------------------------------------------------------------------- several scrapers

def collect_from_sources(
    handles: List[str],
    settings: dict,
    now: datetime,
    token: Optional[str],
    run: Callable = run_actor,
    sleep: Callable = time.sleep,
    progress: Optional[Callable] = None,
    log: Callable = lambda message: None,
    clock: Callable = time.time,
    keep_rows: bool = False,
    extra_sources: Optional[List[Tuple[str, Callable]]] = None,
) -> Tuple[List[dict], dict]:
    """Ask the scrapers in settings["x"]["sources"] one after the other. Each one is asked only
    for the accounts the ones before it could not check, so one fills in what another missed.

    extra_sources are (name, fetch) pairs tried last, each fetch(handles) -> (posts, status),
    such as X's own API when its key exists.
    """
    options = settings["x"]
    sources = options.get("sources") or [{"name": options["actor"].split("/")[0], "actor": options["actor"]}]
    remaining = list(handles)
    posts: List[dict] = []
    seen = set()
    steps: List[dict] = []
    statuses: List[dict] = []

    def add(new_posts):
        for post in new_posts:
            if post["id"] not in seen:
                seen.add(post["id"])
                posts.append(post)

    def combined(last: dict, missing: List[str]) -> dict:
        status = dict(last)
        status["per_account"] = {handle: 0 for handle in handles}
        for post in posts:
            if post["handle"] in status["per_account"]:
                status["per_account"][post["handle"]] += 1
        status["kept"] = len(posts)
        status["fetched"] = sum(one.get("fetched", 0) for one in statuses)
        status["sources"] = steps
        status["configured"] = any(one.get("configured") for one in statuses) or bool(last.get("configured"))
        status.pop("not_checked", None)
        status.pop("in_progress", None)
        if missing:
            status["not_checked"] = [handle for handle in handles if handle in set(missing)]
        held = [one["held"] for one in statuses if one.get("held")]
        if held:
            status["held"] = {"times": sum(h["times"] for h in held),
                              "waited_seconds": sum(h["waited_seconds"] for h in held),
                              "cleared": not missing}
        status["run_log"] = [entry for one in statuses for entry in one.get("run_log") or []]
        ok = [one for one in statuses if one.get("ok")]
        status["ok"] = bool(ok) and len(missing) < len(handles)
        status["error"] = None if status["ok"] else next((one.get("error") for one in statuses if one.get("error")), None)
        if missing and status["ok"]:
            status["warning"] = ("%d of %d accounts could not be checked by any scraper in this update: %s."
                                 % (len(missing), len(handles), ", ".join("@" + h for h in status["not_checked"])))
        else:
            status["warning"] = None
        return status

    def ask(name, fetch):
        nonlocal remaining
        started = clock()
        new_posts, status = fetch(remaining)
        add(new_posts)
        statuses.append(status)
        if status.get("not_checked") is not None:
            missed = list(status["not_checked"])
        elif status.get("ok"):
            missed = []
        else:
            missed = list(remaining)
        step = {"name": name, "asked": len(remaining), "posts": len(new_posts), "missed": len(missed),
                "seconds": round(clock() - started), "error": status.get("error"), "warning": status.get("warning")}
        if status.get("cost_usd") is not None:
            step["cost_usd"] = status["cost_usd"]
        steps.append(step)
        log("%s: asked for %d accounts, %d posts, %d accounts missed, %d s" % (
            name, step["asked"], step["posts"], step["missed"], step["seconds"]))
        remaining = [handle for handle in remaining if handle in set(missed)]

    for source in sources:
        if not remaining:
            break
        local = dict(options)
        local.update({key: value for key, value in source.items() if key not in ("name", "budget_minutes")})
        budget = float(source.get("budget_minutes", 35)) * 60

        def early(partial_posts, partial_status, _name=source.get("name")):
            if progress is None:
                return
            mine = list(posts) + [p for p in partial_posts if p["id"] not in seen]
            missing = list(partial_status.get("not_checked") or [])
            saved = list(posts)
            posts[:] = mine
            try:
                snapshot = combined(partial_status, missing)
            finally:
                posts[:] = saved
            snapshot["in_progress"] = True
            snapshot["next_try_at"] = partial_status.get("next_try_at")
            progress(mine, snapshot)

        def fetch(wanted, _local=local, _budget=budget, _early=early):
            return collect_posts(wanted, {"x": _local}, now, token, run=run, keep_rows=keep_rows,
                                 sleep=sleep, progress=_early, clock=clock, log=log, budget_seconds=_budget)

        ask(source.get("name") or local["actor"], fetch)

    for name, fetch in extra_sources or []:
        if not remaining:
            break
        ask(name, fetch)

    if not statuses:
        return [], {"configured": False, "ok": False, "error": "No scraper is set up.", "per_account": {h: 0 for h in handles}}
    status = combined(statuses[-1], remaining)
    if keep_rows:
        status["raw_rows"] = [row for one in statuses for row in one.pop("raw_rows", None) or []]
    return posts, status
