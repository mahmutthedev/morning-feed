"""X posts read straight from X's own API (api.x.com, v2), without Apify.

Used instead of the Apify scraper when the secret X_BEARER_TOKEN reaches the run.
X bills its API per post read (pay-per-use, about $0.005 a post in Dec 2026, each post
counted once per UTC day) and does not bill requests that return nothing. To pay for
each post about once, every account is asked only for posts newer than the newest one
the last update saw (since_id, kept in report.json), and account ids are looked up once
and kept in report.json too (an id lookup is billed per user).

The result has the same shape as xposts.collect_posts: (posts, status).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

from .dates import iso, parse_date
from .xposts import normalise_post

API = "https://api.x.com/2"
PRICE_PER_POST = 0.005   # US dollars, X API pay-per-use, Dec 2026
PRICE_PER_USER = 0.010
RETRY_WAITS = [5, 15, 30]  # seconds, for 5xx answers and dropped connections

TWEET_FIELDS = ("created_at,author_id,entities,attachments,public_metrics,referenced_tweets,"
                "note_tweet,in_reply_to_user_id,conversation_id")
EXPANSIONS = "attachments.media_keys,author_id,referenced_tweets.id,referenced_tweets.id.author_id,attachments.poll_ids"
MEDIA_FIELDS = "url,preview_image_url,type,variants,width,height,duration_ms"
USER_FIELDS = "name,username,profile_image_url,verified"
POLL_FIELDS = "options"


class XApiError(Exception):
    def __init__(self, message: str, code: int = 0, reset: Optional[float] = None):
        super().__init__(message)
        self.code = code
        self.reset = reset


def http_get(url: str, token: str, timeout: float = 30.0) -> dict:
    """One GET to the X API. The token travels in a header only."""
    request = urllib.request.Request(url)
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("User-Agent", "morning-feed")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        reset = error.headers.get("x-rate-limit-reset") if error.headers else None
        body = error.read().decode("utf-8", "replace")[:300]
        raise XApiError("X API answered %d: %s" % (error.code, body.replace(token, "***")), error.code,
                        float(reset) if reset and reset.isdigit() else None)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise XApiError("X API could not be reached: %s" % type(error).__name__)


# --------------------------------------------------------------------------- v2 -> row

def _user_row(user: dict) -> dict:
    return {
        "userName": user.get("username"),
        "name": user.get("name"),
        "profilePicture": user.get("profile_image_url"),
        "isVerified": bool(user.get("verified")),
    }


def _media_rows(keys: List[str], media: Dict[str, dict]) -> List[dict]:
    rows = []
    for key in keys or []:
        item = media.get(key)
        if not item:
            continue
        kind = item.get("type") or "photo"
        row = {
            "type": "animated_gif" if kind == "animated_gif" else kind,
            "media_url_https": item.get("url") or item.get("preview_image_url"),
        }
        if item.get("width") and item.get("height"):
            row["original_info"] = {"width": item["width"], "height": item["height"]}
        if kind != "photo":
            row["video_info"] = {
                "variants": [{"content_type": v.get("content_type"), "url": v.get("url"), "bitrate": v.get("bit_rate")}
                             for v in item.get("variants") or [] if isinstance(v, dict)],
                "duration_millis": item.get("duration_ms"),
            }
        rows.append(row)
    return rows


def to_row(tweet: dict, includes: dict, depth: int = 0) -> dict:
    """One v2 post as the kind of row normalise_post reads."""
    users = {u.get("id"): u for u in includes.get("users") or []}
    media = {m.get("media_key"): m for m in includes.get("media") or []}
    tweets = {t.get("id"): t for t in includes.get("tweets") or []}
    polls = {p.get("id"): p for p in includes.get("polls") or []}

    note = tweet.get("note_tweet") or {}
    text = note.get("text") or tweet.get("text") or ""
    entities = (note.get("entities") if note.get("text") else None) or tweet.get("entities") or {}
    metrics = tweet.get("public_metrics") or {}
    refs = {r.get("type"): r.get("id") for r in tweet.get("referenced_tweets") or [] if isinstance(r, dict)}
    attachments = tweet.get("attachments") or {}

    row = {
        "type": "tweet",
        "id": tweet.get("id"),
        "text": text,
        "createdAt": tweet.get("created_at"),
        "author": _user_row(users.get(tweet.get("author_id")) or {}),
        "entities": {"urls": [
            {"url": u.get("url"), "expanded_url": u.get("unwound_url") or u.get("expanded_url"), "display_url": u.get("display_url")}
            for u in entities.get("urls") or [] if isinstance(u, dict) and not u.get("media_key")]},
        "extended_entities": {"media": _media_rows(attachments.get("media_keys"), media)},
        "likeCount": metrics.get("like_count"),
        "retweetCount": metrics.get("retweet_count"),
        "replyCount": metrics.get("reply_count"),
        "quoteCount": metrics.get("quote_count"),
        "viewCount": metrics.get("impression_count"),
        "isReply": "replied_to" in refs,
        "isRetweet": "retweeted" in refs,
    }
    # The t.co links that stand for media in the text, so they leave the text.
    shorts = [u.get("url") for u in entities.get("urls") or [] if isinstance(u, dict) and u.get("media_key")]
    for item, short in zip(row["extended_entities"]["media"], shorts):
        item["url"] = short
    for poll_id in attachments.get("poll_ids") or []:
        options = (polls.get(poll_id) or {}).get("options") or []
        values = {}
        for option in options:
            values["choice%d_label" % option.get("position", 0)] = {"string_value": option.get("label")}
            values["choice%d_count" % option.get("position", 0)] = {"string_value": str(option.get("votes", 0))}
        row["card"] = {"binding_values": values}
    if depth == 0 and refs.get("quoted") in tweets:
        row["quoted_tweet"] = to_row(tweets[refs["quoted"]], includes, depth + 1)
    return row


# --------------------------------------------------------------------------- collecting

def collect_posts(
    handles: List[str],
    settings: dict,
    now: datetime,
    token: Optional[str],
    last_x: Optional[dict] = None,
    http: Optional[Callable] = None,
    sleep: Callable = time.sleep,
    clock: Callable = time.time,
    log: Callable = lambda message: None,
) -> Tuple[List[dict], dict]:
    """Fetch recent posts from the listed handles through the X API. Never raises."""
    options = settings["x"]
    http = http or http_get
    last_x = last_x if isinstance(last_x, dict) else {}
    started = clock()
    since = now - timedelta(hours=options["lookback_hours"])
    listed = {h.lower(): h for h in handles}
    status = {
        "source": "x_api", "configured": bool(token), "ok": False, "error": None, "since": iso(since),
        "fetched": 0, "kept": 0, "per_account": {h: 0 for h in handles},
        "dropped": {"not_on_list": 0, "reply": 0, "repost": 0, "too_old": 0, "unreadable": 0},
        "requests": 0, "retries": 0, "failed_requests": 0, "user_lookups": 0,
    }
    if not handles:
        status["error"] = "No accounts are listed in accounts.txt."
        return [], status
    if not token:
        status["error"] = "X posts are off: no X API token reached this run (repository secret X_BEARER_TOKEN)."
        return [], status

    def ask(path: str, params: dict) -> dict:
        url = API + path + "?" + urllib.parse.urlencode(params)
        waits = list(RETRY_WAITS)
        while True:
            status["requests"] += 1
            try:
                return http(url, token)
            except XApiError as error:
                if error.code == 429 and error.reset and waits:
                    wait = max(1, min(900, error.reset - clock()))
                elif (error.code >= 500 or error.code == 0) and waits:
                    wait = waits[0]
                else:
                    raise
                waits.pop(0)
                status["retries"] += 1
                log("X API: %s, trying again in %d s" % (str(error)[:120], wait))
                sleep(wait)

    # Account ids: the last report's, and one lookup (100 names a request) for the rest.
    ids = {k.lower(): v for k, v in (last_x.get("user_ids") or {}).items() if isinstance(v, str) and v.isdigit()}
    missing = [h for h in handles if h.lower() not in ids]
    for start in range(0, len(missing), 100):
        try:
            answer = ask("/users/by", {"usernames": ",".join(missing[start:start + 100])})
        except XApiError as error:
            status["error"] = str(error).replace(token, "***")
            status["seconds"] = round(clock() - started, 1)
            return [], status
        for user in answer.get("data") or []:
            ids[str(user.get("username", "")).lower()] = user.get("id")
            status["user_lookups"] += 1
    status["user_ids"] = {h: ids[h.lower()] for h in handles if h.lower() in ids}

    newest_before = {k.lower(): v for k, v in (last_x.get("newest_ids") or {}).items() if isinstance(v, str) and v.isdigit()}
    newest = dict(newest_before)
    rows, failed, errors = [], [], []
    for handle in handles:
        user_id = ids.get(handle.lower())
        if not user_id:
            failed.append(handle)
            errors.append("@%s: no such account" % handle)
            continue
        params = {
            "max_results": 100, "exclude": "replies,retweets", "tweet.fields": TWEET_FIELDS,
            "expansions": EXPANSIONS, "media.fields": MEDIA_FIELDS, "user.fields": USER_FIELDS, "poll.fields": POLL_FIELDS,
        }
        if handle.lower() in newest_before:
            params["since_id"] = newest_before[handle.lower()]   # only what the last update has not seen
        else:
            params["start_time"] = iso(since)
        try:
            pages = 0
            while True:
                answer = ask("/users/%s/tweets" % user_id, params)
                pages += 1
                includes = answer.get("includes") or {}
                for tweet in answer.get("data") or []:
                    rows.append(to_row(tweet, includes))
                meta = answer.get("meta") or {}
                if meta.get("newest_id") and (handle.lower() not in newest or int(meta["newest_id"]) > int(newest[handle.lower()])):
                    newest[handle.lower()] = meta["newest_id"]
                if not meta.get("next_token") or pages >= 3:
                    break
                params["pagination_token"] = meta["next_token"]
        except XApiError as error:
            failed.append(handle)
            errors.append("@%s: %s" % (handle, str(error).replace(token, "***")))
            status["failed_requests"] += 1
            log("X API: @%s failed: %s" % (handle, str(error)[:160]))

    status["newest_ids"] = {listed[k]: v for k, v in newest.items() if k in listed}
    status["fetched"] = len(rows)
    status["not_checked"] = failed or None
    if failed and len(failed) == len(handles):
        status["error"] = errors[0]
    elif failed:
        status["warning"] = "%d of %d accounts could not be read: %s" % (len(failed), len(handles), errors[0])

    posts, seen = [], set()
    dropped = status["dropped"]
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
    status["cost_usd_estimate"] = round(len(rows) * PRICE_PER_POST + status["user_lookups"] * PRICE_PER_USER, 4)
    status["seconds"] = round(clock() - started, 1)
    status["ok"] = status["error"] is None
    if status["not_checked"] is None:
        del status["not_checked"]
    return posts, status
