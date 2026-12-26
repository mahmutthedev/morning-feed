"""The video radar: every video of the listed YouTubers against their usual views, and small channels that suddenly did far better.

It runs by itself (.github/workflows/radar.yml), collects no X posts and builds no page. Results go to the branch
video-data, and the Opportunities view in Videos reads opportunities.json from there when it is opened.

1. Reads the full Videos tab of each channel in youtube.json, page by page, and gives every video its multiple: its views
   divided by what the channel's videos around that time usually get (the median of the 30 nearest uploads).
2. Searches YouTube with the phrases in patterns.json and radar.json, with what people really type after a product's name
   (YouTube's own suggestions), and with the titles of videos found lately. Every channel that turns up with a well
   watched recent video is opened, and a video counts as a breakout when the channel is small and the video has at least
   ten times the channel's usual views.
3. Looks for similar videos of every outlier, whatever those got, and reads further back on the outlier's own channel, so
   the page can say whether it can be repeated (evidence.py).
4. Reads the most popular comments of the outliers and keeps what people ask for (comments.py, demand.json).
5. Joins it all with patterns.json, where Claude files each video under a reusable topic and what it gives the viewer
   (docs/video-topics.md).

    python3 -m morning_feed.radar run  --data data --out out     # collect, then join
    python3 -m morning_feed.radar join --data data --out out     # only join again after patterns.json changed
    python3 -m morning_feed.radar pending DATA_FOLDER            # what still has to be filed
    python3 -m morning_feed.radar asked   DATA_FOLDER            # comments that still have to be sorted into demand.json
    python3 -m morning_feed.radar check [DATA_FOLDER]            # run before committing patterns.json or demand.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from . import comments, evidence, talks, youtube
from .config import parse_channels
from .dates import iso, parse_date, utc_now
from .discover import _english

PATTERNS, SETTINGS = "patterns.json", "radar.json"

# What a video fundamentally gives the person watching.
VALUES = {
    "transformation": ("Transformation", "You go from not being able to do something to doing it well"),
    "opportunity": ("Opportunity", "A way to earn or get ahead while it is still early"),
    "power": ("New power", "You see something that wasn't possible before, and that you can now do it"),
    "shortcut": ("Shortcut", "The same result with less time, effort or money"),
    "blueprint": ("Blueprint", "A finished system to copy, step by step"),
    "insider": ("Insider access", "How the best people or companies really do it"),
    "clarity": ("Clarity", "Something confusing becomes simple"),
    "verdict": ("Verdict", "Which one to choose, and whether it is worth it"),
    "warning": ("Warning", "A mistake or a loss you can still avoid"),
    "news": ("Staying current", "What just changed and what to do about it"),
    "fun": ("Fun", "A laugh or a surprise that people want to share"),
    "proof": ("Proof", "Somebody's real result, with the numbers"),
}
SKIP = "-"                 # patterns.json: a video that fits no topic worth repeating, or has nothing to do with this

# What counts as a breakout from a channel nobody listed
TIMES = 10                 # at least this many times the channel's usual views
SMALL = 100_000            # subscribers
MIN_VIEWS = 10_000         # ten times nothing is still nothing
MIN_USUAL = 50
MIN_OTHERS = 5             # other videos needed to know what is usual
MIN_SECONDS = 150
RECENT_DAYS = 60
KEEP_DAYS = 120

NEAREST = 30               # uploads that say what is usual around a video
YOUNG_DAYS = 7             # younger videos still collect views, so they don't say what is usual
MAX_PAGES = 60
MAX_CHANNELS = 1200        # channel pages opened per run for the search
MAX_COMPARED = 150         # outliers per run whose similar videos are looked up
COMPARE_AGAIN = 14         # days
COMPARE_SECONDS = 22 * 60
LOOKALIKES = 8             # channels opened per outlier
OLDER_PAGES = 3            # of 30 videos, read further back on an outlier's own channel
KEPT_VIDEOS = 130          # per channel nobody listed
OUTLIER = 3                # from this multiple on a listed channel's video is compared as well
OUTLIER_DAYS = 180
CHANNEL_DAYS = {"big": 21, "small": 2}   # when a channel is opened again
SUGGESTIONS = 6            # per name
LEARNED = 40
MAX_SECONDS = 25 * 60
LATELY = ((30, 1.0), (90, 0.6), (180, 0.3))   # how much a win still counts after so many days
WORTH_FILING = 2           # a listed channel's older video is only worth a look by hand from this multiple on
FILTERS = {"month": "EgQIBBAB", "month, most watched": "CAMSBAgEEAE%3D", "week": "EgQIAxAB"}
THIS_YEAR = "EgQIBRAB"
ABOUT_AI = re.compile(r"\b(ai|a\.i\.|agi|llms?|agents?|agentic|claude|anthropic|opus|sonnet|fable|chatgpt|gpt|openai|codex|sora|gemini|"
                      r"notebooklm|nano banana|veo|google flow|grok ?bot|grok|kling|seedance|higgsfield|muse|magi|runway|midjourney|eleven ?labs|"
                      r"n8n|make\.com|zapier|automat\w*|vibe cod\w*|cursor|lovable|replit|prompts?|jarvis|mcp|deepseek|qwen|kimi|"
                      r"hugging ?face|ollama|local models?|blender|three\.?js|motion graphics|remotion|hyperframes?)\b", re.IGNORECASE)


def load(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ---------- a channel's whole Videos tab ----------

def post_json(url: str, body: dict, timeout: float = 25.0) -> dict:
    client = body["context"]["client"]
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={
        "Content-Type": "application/json", "User-Agent": youtube.BROWSER, "Cookie": "CONSENT=YES+1; SOCS=CAI",
        "X-Youtube-Client-Name": "1", "X-Youtube-Client-Version": client["clientVersion"]})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(youtube.MAX_BYTES))
    except (OSError, ValueError) as error:
        raise youtube.YouTubeError("the next page of videos did not load (%s)" % error)


def _next_page(node, inside: bool = False) -> Optional[str]:
    """The token of "load more". The buttons Latest, Popular and Oldest carry tokens too, and those start another order."""
    if isinstance(node, dict):
        if inside and isinstance(node.get("continuationCommand"), dict):
            return node["continuationCommand"].get("token")
        found = (_next_page(value, inside or key == "continuationItemRenderer") for key, value in node.items())
    elif isinstance(node, list):
        found = (_next_page(value, inside) for value in node)
    else:
        return None
    return next((token for token in found if token), None)


def all_videos(handle: str, fetch: Callable, post: Callable, now: datetime, pause: float = 0.0, pages: int = MAX_PAGES) -> dict:
    """The channel with every video on its Videos tab, newest first. "complete" is false when a later page failed."""
    data = fetch("https://www.youtube.com/@%s/videos" % handle)
    channel = youtube.parse_channel_page(data, now)
    text = data.decode("utf-8", errors="replace")
    version = re.search(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"', text)
    token = _next_page(youtube.initial_data(data, "the channel page").get("contents")) if version else None
    videos, seen, channel["complete"] = channel["videos"], {video["id"] for video in channel["videos"]}, True
    for _ in range(pages):
        if not token:
            break
        if pause:
            time.sleep(pause)
        try:
            page = post("https://www.youtube.com/youtubei/v1/browse?prettyPrint=false", {
                "context": {"client": {"clientName": "WEB", "clientVersion": version.group(1), "hl": "en", "gl": "US"}}, "continuation": token})
        except youtube.YouTubeError:
            channel["complete"] = False
            break
        found: List[dict] = []
        youtube._walk(page.get("onResponseReceivedActions"), found, now)
        fresh = [video for video in youtube._clean(found) if video["id"] not in seen]
        if not fresh:
            break
        seen |= {video["id"] for video in fresh}
        videos += [dict(video, approx=True) for video in fresh]
        token = _next_page(page.get("onResponseReceivedActions"))
    return channel


# ---------- what is usual ----------

def _age(video: dict, now: datetime) -> Optional[float]:
    when = parse_date(video.get("published"))
    return (now - when) / timedelta(days=1) if when else None


def usual_views(videos: List[dict], index: int, now: datetime) -> Optional[int]:
    """The median views of the uploads nearest to this one, without it and without videos of the last days."""
    around = []
    for distance in range(1, len(videos)):
        for place in (index - distance, index + distance):
            if 0 <= place < len(videos) and len(around) < NEAREST:
                other, age = videos[place], _age(videos[place], now)
                if isinstance(other.get("views"), int) and (age is None or age >= YOUNG_DAYS):
                    around.append(other["views"])
        if len(around) >= NEAREST:
            break
    return int(statistics.median(around)) if len(around) >= MIN_OTHERS else None


def rate(videos: List[dict], now: datetime) -> List[dict]:
    """Adds "usual" and "times" to every video of one channel (newest first)."""
    out = []
    for index, video in enumerate(videos):
        row, usual = dict(video), usual_views(videos, index, now)
        if usual and isinstance(video.get("views"), int):
            row["usual"], row["times"] = usual, round(video["views"] / usual, 1 if video["views"] >= usual else 2)
        out.append(row)
    return out


def read_channels(channels: List[dict], old: List[dict], fetch: Callable, post: Callable, now: datetime,
                  pause: float = 0.0, log: Callable = print) -> List[dict]:
    """Every listed YouTuber with every video. What was known stays when a channel can't be read."""
    before, out = {str(row.get("handle")).lower(): row for row in old}, []
    for entry in channels:
        handle = entry["handle"]
        known = before.get(handle.lower())
        try:
            channel = all_videos(handle, fetch, post, now, pause)
            if not channel["videos"]:
                raise youtube.YouTubeError("no videos listed")
        except youtube.YouTubeError as error:
            log("warning: @%s was not read (%s)" % (handle, error))
            if known:
                out.append(known)
            continue
        dates = {video["id"]: video.get("published") for video in (known or {}).get("videos", [])}
        videos = channel["videos"]
        if known and not channel["complete"]:
            have = {video["id"] for video in videos}
            videos = videos + [video for video in known["videos"] if video["id"] not in have]
        for video in videos:
            # "3 weeks ago" gets vaguer with time, so the first rough date is the closest one.
            video["published"] = dates.get(video["id"]) or video.get("published")
        rated = rate(videos, now)
        recent = [video["views"] for video in videos[:NEAREST + 10] if isinstance(video.get("views"), int) and (_age(video, now) or 99) >= YOUNG_DAYS]
        out.append({"handle": handle, "name": channel["name"] or handle, "avatar": channel["avatar"], "subscribers": channel["subscribers"],
                    "usual": int(statistics.median(recent)) if len(recent) >= MIN_OTHERS else None,
                    "videos": [{key: video[key] for key in ("id", "title", "views", "published", "usual", "times") if video.get(key) is not None} for video in rated]})
        log("@%s: %d videos%s" % (handle, len(videos), "" if channel["complete"] else " (not all pages loaded)"))
    return out


# ---------- small channels nobody listed ----------

def suggestions(phrase: str, fetch: Callable) -> List[str]:
    """What people type into YouTube's search after this."""
    try:
        data = json.loads(fetch("https://suggestqueries.google.com/complete/search?client=firefox&ds=yt&hl=en&q=" + quote_plus(phrase)).decode("utf-8", errors="replace"))
        rows = [text for text in data[1] if isinstance(text, str) and text.lower() != phrase.lower()]
        # "gemini" also brings zodiac signs and "codex" a perfume: the name must be a whole word, without an old year.
        return [text for text in rows if re.search(r"(?<!\w)%s(?!\w)" % re.escape(phrase), text, re.IGNORECASE) and not re.search(r"\b20[01]\d|202[0-5]\b", text)][:SUGGESTIONS]
    except (youtube.YouTubeError, ValueError, IndexError, TypeError, KeyError):
        return []


_FILLER = set("a an and are as at be but by can do for from get got has have how i in into is it its just like make made me my new no not now of "
              "off on or our out so that the their them then these they this to up use using was we what when why will with you your".split())


def essence(title: str) -> str:
    """The words of a title that say what the video is about, as a search."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9.'+-]*", re.sub(r"[\(\[].*?[\)\]]", " ", title))
    return " ".join([word for word in words if word.lower().strip(".'") not in _FILLER][:6])


def plan(patterns: dict, settings: dict, breakouts: List[dict], fetch: Callable, now: datetime) -> List[Tuple[str, str]]:
    """The searches of this run as (phrase, why), without repeats."""
    rows = [(phrase, "topic: " + str(pattern.get("title"))) for pattern in patterns.get("patterns") or [] for phrase in pattern.get("search") or []]
    rows += [(phrase, group["why"]) for group in settings.get("searches") or [] for phrase in group.get("phrases") or []]
    for name in settings.get("names") or []:
        rows.append((name, "name: " + name))
        rows += [(phrase, "people type: " + name) for phrase in suggestions(name, fetch)]
    lately = sorted((row for row in breakouts if (_age({"published": row.get("found")}, now) or 0) <= 14), key=lambda row: str(row.get("found")), reverse=True)
    rows += [(essence(row["title"]), "like a breakout: " + row["title"]) for row in lately[:LEARNED]]
    out, seen = [], set()
    for phrase, why in rows:
        phrase = " ".join(str(phrase).split())
        if len(phrase) > 2 and phrase.lower() not in seen:
            seen.add(phrase.lower())
            out.append((phrase, why))
    return out


def on_topic(title: str) -> bool:
    return bool(_english(title) and ABOUT_AI.search(title) and not talks.GOSSIP.search(title))


def breakouts_of(channel: dict, now: datetime) -> List[dict]:
    """The channel's recent videos that did at least TIMES its usual, when the channel is small."""
    if channel.get("subscribers") is None or channel["subscribers"] > SMALL:
        return []
    return [video for video in rate(channel["videos"], now)
            if video.get("times", 0) >= TIMES and video["views"] >= MIN_VIEWS and video["usual"] >= MIN_USUAL
            and (_age(video, now) is not None and _age(video, now) <= RECENT_DAYS) and on_topic(video["title"])]


_ROW = ("id", "title", "views", "published", "usual", "times")


def videos_of(handle: str, known: dict) -> List[dict]:
    """The videos kept of a channel nobody listed."""
    return [dict({key: value for key, value in zip(_ROW, row) if value is not None}, handle=known.get("handle") or handle) for row in known.get("videos") or []]


def remember(channels: Dict[str, dict], handle: str, channel: dict, now: datetime, via: Tuple[str, ...] = (), deep: bool = False) -> dict:
    """Keeps a channel's videos with their multiples. "via" are the videos that led here: they say nothing about the ordinary ones."""
    old = channels.get(handle.lower()) or {}
    dates = {row["id"]: row.get("published") for row in videos_of(handle, old)}
    have = {video["id"] for video in channel["videos"]}
    videos = [dict(video, published=dates.get(video["id"]) or video.get("published")) for video in channel["videos"]]
    videos += [row for row in videos_of(handle, old) if row["id"] not in have]
    row = {"at": iso(now), "handle": handle, "name": channel.get("name") or handle, "subscribers": channel["subscribers"],
           "via": list(dict.fromkeys((old.get("via") or []) + list(via)))[-40:],
           "videos": [[video.get(key) for key in _ROW] for video in rate(videos[:KEPT_VIDEOS], now)]}
    if deep or old.get("deep"):
        row["deep"] = iso(now) if deep else old["deep"]
    channels[handle.lower()] = row
    return row


def _fatal(error: Exception) -> bool:
    """Whether YouTube itself refuses, and not just this channel."""
    return "video list" not in str(error) and "HTTP 404" not in str(error)


def compare(state: dict, outliers: List[dict], listed: set, fetch: Callable, post: Callable, now: datetime,
            pause: float = 0.0, log: Callable = print, clock: Callable = time.monotonic) -> dict:
    """For each outlier (the most important first): searches this year's videos on the same idea and opens the channels behind
    them, however few people watched, and reads further back on the outlier's own channel."""
    start, checked, channels = clock(), state.setdefault("checked", {}), state.setdefault("channels", {})
    titles = evidence.Titles([row["title"] for row in outliers] + [row[1] for known in channels.values() for row in known.get("videos") or []])
    done, opened, refused = 0, 0, 0

    def late():
        return refused >= 5 or clock() - start > COMPARE_SECONDS

    def age(when):
        return _age({"published": when}, now) if when else 999
    for hit in sorted((row for row in outliers if age(checked.get(row["id"])) >= COMPARE_AGAIN), key=lambda row: row["id"] in checked)[:MAX_COMPARED]:
        if late():
            break
        if pause:
            time.sleep(pause)
        try:
            rows = talks.parse_search(fetch("https://www.youtube.com/results?search_query=%s&sp=%s" % (quote_plus(essence(hit["title"])), THIS_YEAR)), now)
            refused = 0
        except youtube.YouTubeError as error:
            refused += 1
            log("warning: like \"%s\": %s" % (hit["title"], error))
            continue
        near: Dict[str, List[str]] = {}
        for video in rows:
            if video["handle"] and video["handle"].lower() not in listed and video["handle"] != hit["handle"] and video["length"] >= MIN_SECONDS \
                    and titles.closeness(hit["title"], video["title"]) >= evidence.CLOSE:
                near.setdefault(video["handle"], []).append(video["id"])
        wanted = [(handle, ids, 0) for handle, ids in list(near.items())[:LOOKALIKES]]
        if hit["handle"].lower() not in listed:
            wanted.append((hit["handle"], [hit["id"]], OLDER_PAGES - 1))
        for handle, ids, older in wanted:
            known = channels.get(handle.lower()) or {}
            have = {row[0] for row in known.get("videos") or []}
            if (age(known.get("deep")) < COMPARE_AGAIN) if older else have and (set(ids) <= have or age(known["at"]) < 1):
                known["via"] = list(dict.fromkeys((known.get("via") or []) + ids))[-40:]
                continue
            if late():
                break
            if pause:
                time.sleep(pause)
            try:
                channel = all_videos(handle, fetch, post, now, pause, older)
                refused = 0
            except youtube.YouTubeError as error:
                refused += _fatal(error)
                log("warning: @%s: %s" % (handle, error))
                continue
            opened += 1
            remember(channels, handle, channel, now, tuple(ids), bool(older))
        else:
            done += 1
            checked[hit["id"]] = iso(now)
    keep = {row["id"] for row in outliers}
    state["checked"] = {ref: when for ref, when in checked.items() if ref in keep}
    waiting = len(keep) - len(state["checked"])
    log("%d outliers compared, %d channels opened, %d still to compare, %d s" % (done, opened, waiting, clock() - start))
    return {"compared": done, "opened": opened, "to_compare": waiting}


def outliers_of(patterns: dict, listed: List[dict], breakouts: List[dict], now: datetime, days: int = OUTLIER_DAYS) -> List[dict]:
    """The videos worth a closer look: the newest finds first, then by multiple."""
    filed, out_of = patterns.get("videos") or {}, {handle.lower() for handle in patterns.get("skip_channels") or {}}
    rows = [row for row in breakouts if row["handle"].lower() not in out_of]
    rows += [dict(video, handle=channel["handle"]) for channel in listed for video in channel["videos"] if video.get("times", 0) >= OUTLIER]
    fresh = [row for row in {row["id"]: row for row in rows}.values() if filed.get(row["id"]) != SKIP and (_age(row, now) or 999) <= days]
    return sorted(fresh, key=lambda row: ((_age({"published": row.get("found")}, now) if row.get("found") else 9) > 2, -row["times"]))


def search(state: dict, queries: List[Tuple[str, str]], listed: set, fetch: Callable, now: datetime, pause: float = 0.0,
           log: Callable = print, clock: Callable = time.monotonic) -> dict:
    """Runs the searches, opens the channels behind the well watched videos, and keeps the breakouts in state."""
    start, errors, seen, owners, lengths, stats = clock(), 0, set(), {}, {}, state.setdefault("searches", {})
    done = 0
    for phrase, why in queries:
        if errors >= 5 or clock() - start > MAX_SECONDS * 0.6:
            break   # YouTube is refusing, or the channels would get no time
        done += 1
        for flag in FILTERS.values():
            if pause:
                time.sleep(pause)
            try:
                rows = talks.parse_search(fetch("https://www.youtube.com/results?search_query=%s&sp=%s" % (quote_plus(phrase), flag)), now)
            except youtube.YouTubeError as error:
                errors += 1   # in a row: one odd page now and then is normal
                log("warning: \"%s\": %s" % (phrase, error))
                continue
            errors = 0
            for video in rows:
                seen.add(video["id"])
                lengths[video["id"]] = video["length"]
                if video["handle"] and video["handle"].lower() not in listed and video["views"] >= MIN_VIEWS \
                        and video["length"] >= MIN_SECONDS and on_topic(video["title"]):
                    owner = owners.setdefault(video["handle"], {"views": 0, "phrases": [], "ids": []})
                    owner["ids"].append(video["id"])
                    owner["views"] = max(owner["views"], video["views"])
                    if phrase not in owner["phrases"]:
                        owner["phrases"].append(phrase)
    log("%d of %d searches, %d videos seen, %d channels to look at after %d s" % (done, len(queries), len(seen), len(owners), clock() - start))

    known, found = state.setdefault("channels", {}), {row["id"]: row for row in state.get("breakouts") or []}
    due = {row["handle"]: {"views": 0, "phrases": []} for row in found.values() if (_age(row, now) or 999) <= RECENT_DAYS}   # their numbers move
    due.update(owners)

    def waits(handle):
        last = known.get(handle.lower())
        return last and last.get("videos") and handle in owners and (_age({"published": last["at"]}, now) or 0) < CHANNEL_DAYS["big" if (last.get("subscribers") or 0) > SMALL else "small"]
    wanted = [handle for handle in due if not waits(handle)]
    opened, new, refused = 0, 0, 0
    for handle in wanted[:MAX_CHANNELS]:
        if refused >= 5 or clock() - start > MAX_SECONDS:
            break
        if pause:
            time.sleep(pause)
        try:
            channel = youtube.parse_channel_page(fetch("https://www.youtube.com/@%s/videos" % quote_plus(handle)), now)
            refused = 0
        except youtube.YouTubeError as error:
            refused += _fatal(error)
            log("warning: @%s: %s" % (handle, error))
            continue
        opened += 1
        remember(known, handle, channel, now, tuple(due[handle].get("ids") or ()))
        for video in breakouts_of(channel, now):
            if lengths.get(video["id"]) and lengths[video["id"]] < MIN_SECONDS:
                continue
            old = found.get(video["id"])
            new += old is None
            phrases = list(dict.fromkeys((old or {}).get("phrases", []) + due[handle]["phrases"]))[:5]
            found[video["id"]] = {"id": video["id"], "title": video["title"], "views": video["views"], "usual": video["usual"], "times": video["times"],
                                  "published": (old or {}).get("published") or video.get("published"), "found": (old or {}).get("found") or iso(now),
                                  "handle": handle, "channel": channel["name"] or handle, "avatar": channel["avatar"],
                                  "subscribers": channel["subscribers"], "phrases": phrases}
            if old is None:
                for phrase in due[handle]["phrases"]:
                    row = stats.setdefault(phrase, {"runs": 0, "found": 0})
                    row["found"] += 1
    for phrase, _ in queries[:done]:
        stats.setdefault(phrase, {"runs": 0, "found": 0})["runs"] += 1
    phrases = {phrase for phrase, _ in queries}
    state["searches"] = {phrase: row for phrase, row in stats.items() if phrase in phrases or row["found"]}
    state["breakouts"] = [row for row in found.values() if (_age(row, now) or 0) <= KEEP_DAYS and row["handle"].lower() not in listed]
    state["channels"] = {handle: row for handle, row in known.items() if (_age({"published": row["at"]}, now) or 0) <= 30}
    log("%d channels opened, %d new breakouts, %d kept, %d s" % (opened, new, len(state["breakouts"]), clock() - start))
    return {"searches": done, "planned": len(queries), "videos": len(seen), "channels": opened, "new": new, "complete": errors < 5 and refused < 5}


# ---------- joining with patterns.json ----------

def _strength(rows: List[dict], now: datetime) -> float:
    """How promising a topic looks: on how many different channels it lately did far better than usual, and by how much.
    Each channel counts once, with its best video, so one channel's huge hit can't outweigh a topic that works for many."""
    best: Dict[str, float] = {}
    for row in rows:
        age = _age(row, now)
        weight = next((weight for days, weight in LATELY if age is not None and age <= days), 0)
        if weight and row.get("times", 0) >= 2:
            best[row["handle"]] = max(best.get(row["handle"], 0), weight * math.log2(min(row["times"], 64)))
    return round(sum(sorted(best.values(), reverse=True)[:15]), 1)


def topic_of(patterns: dict) -> Callable:
    """Which topic a video belongs to: the one it was filed under, or else the first topic whose words fit the title."""
    filed = patterns.get("videos") or {}
    rows = [row for row in patterns.get("patterns") or [] if row.get("value") in VALUES]
    known, words = {row["id"] for row in rows}, []
    for row in rows:
        try:
            words += [(row["id"], re.compile(row["match"], re.IGNORECASE))] if row.get("match") else []
        except re.error:
            continue

    def topic(ref: str, title: str) -> Optional[str]:
        if ref in filed:
            return filed[ref] if filed[ref] in known else None
        return next((name for name, match in words if match.search(title or "")), None)
    return topic


def join(patterns: dict, channels: List[dict], breakouts: List[dict], status: dict, now: datetime,
         state: Optional[dict] = None, demand: Optional[dict] = None) -> dict:
    """What the page shows. state brings the channels read for comparison and the comments, demand what was asked in them."""
    state = state or {}
    out_of = {handle.lower() for handle in patterns.get("skip_channels") or {}}
    breakouts = [row for row in breakouts if row["handle"].lower() not in out_of]
    filed, topic, known = patterns.get("videos") or {}, topic_of(patterns), {row["id"]: row for row in patterns.get("patterns") or [] if row.get("value") in VALUES}
    videos = {}
    for channel in channels:
        for video in channel["videos"]:
            videos[video["id"]] = dict(video, handle=channel["handle"])
    for row in breakouts:
        if filed.get(row["id"]) != SKIP and row["id"] not in videos:
            videos[row["id"]] = dict({key: row[key] for key in ("id", "title", "views", "usual", "times", "published", "found", "handle") if row.get(key) is not None}, small=True)
    pool = {handle: videos_of(handle, known) for handle, known in (state.get("channels") or {}).items() if known.get("videos") and handle not in out_of}
    pool.update({channel["handle"].lower(): [dict(video, handle=channel["handle"]) for video in channel["videos"]] for channel in channels})
    broad = {row["id"] for row in patterns.get("patterns") or [] if row.get("broad")}
    hits = [dict(row) for row in outliers_of(patterns, channels, breakouts, now)] if pool else []
    checks = evidence.check(hits, pool, topic, broad, now) if hits else {}
    rates = evidence.rates(pool, topic, {ref for known in (state.get("channels") or {}).values() for ref in known.get("via") or []}, now) if pool else {"all": None, "topics": {}}
    groups: Dict[str, List[dict]] = {}
    for ref, row in videos.items():
        if ref in checks:
            row["check"] = checks[ref]
        name = topic(ref, row["title"])
        if name:
            row["pattern"] = name
            groups.setdefault(name, []).append(row)
    out = []
    for ref, rows in groups.items():
        rated = [row for row in rows if row.get("times")]
        settled = [row for row in rated if not row.get("small") and (_age(row, now) or 0) >= YOUNG_DAYS]   # chosen for being hits, breakouts can't say how often it works
        rows.sort(key=lambda row: (-(row.get("times") or 0)))
        out.append(dict({key: known[ref].get(key) for key in ("id", "title", "value", "gives", "about", "make")},
                        strength=_strength(rows, now), count=len(rows), channels=len({row["handle"] for row in rows}),
                        small=sum(1 for row in rows if row.get("small")), of=len(settled), beat=sum(1 for row in settled if row["times"] > 1),
                        typical=round(statistics.median(row["times"] for row in settled), 1) if len(settled) >= 3 else None,
                        best=rated and max(row["times"] for row in rated) or None,
                        rate=rates["topics"].get(ref),
                        last=max((row["published"] for row in rows if row.get("published")), default=None)))
    out.sort(key=lambda row: -row["strength"])
    people = {row["handle"]: {key: row.get(key) for key in ("name", "avatar", "subscribers", "usual")} for row in channels}
    for row in people.values():
        row["listed"] = True
    for row in breakouts:
        if row["id"] in videos:
            people.setdefault(row["handle"], {"name": row["channel"], "avatar": row.get("avatar"), "subscribers": row.get("subscribers")})
    names = {known.get("handle") or handle: known for handle, known in (state.get("channels") or {}).items()}
    for row in videos.values():   # the creators of the similar videos shown as examples
        for example in (row.get("check") or {}).get("others", {}).get("rows", []):
            if example[3] in names:
                people.setdefault(example[3], {"name": names[example[3]].get("name"), "subscribers": names[example[3]].get("subscribers")})
    return {"rate": rates["all"], "asks": comments.demand(demand or {}, state.get("asked") or [], list(videos.values())),
            "updated": status.get("at") or iso(now), "status": status, "values": [{"id": key, "name": name, "about": about} for key, (name, about) in VALUES.items()],
            "patterns": out, "channels": people, "videos": sorted(({key: value for key, value in row.items()} for row in videos.values()), key=lambda row: row.get("published") or "", reverse=True)}


def pending(patterns: dict, channels: List[dict], breakouts: List[dict], now: datetime) -> List[dict]:
    """Videos worth filing by hand: breakouts first, then the listed channels', best multiple first. "guess" is the topic whose words fit."""
    filed, out_of = patterns.get("videos") or {}, {handle.lower() for handle in patterns.get("skip_channels") or {}}
    topic = topic_of(dict(patterns, videos={}))
    rows = [dict(row, small=True) for row in breakouts if row["handle"].lower() not in out_of]
    rows += [dict(video, handle=channel["handle"], small=False) for channel in channels for video in channel["videos"]
             if video.get("times", 0) >= WORTH_FILING or (_age(video, now) or 0) <= RECENT_DAYS]
    return sorted((dict({key: row.get(key) for key in ("id", "title", "handle", "times", "views", "published", "small")}, guess=topic(row["id"], row["title"])) for row in rows if row["id"] not in filed),
                  key=lambda row: (not row["small"], -(row["times"] or 0)))


def problems(patterns: dict) -> List[str]:
    """Why patterns.json should not be committed yet."""
    found, seen = [], set()
    if patterns.get("version") != 1 or not isinstance(patterns.get("videos"), dict) or not isinstance(patterns.get("patterns"), list):
        return ["the file is missing or broken"]
    for row in patterns["patterns"]:
        name = row.get("id")
        if not name or name in seen or not row.get("title") or not row.get("gives") or not row.get("about") or not row.get("make"):
            found.append("%s: needs its own id, title, gives, about and make" % name)
        if row.get("value") not in VALUES:
            found.append("%s: unknown value %s" % (name, row.get("value")))
        for key, limit in (("title", 80), ("gives", 160), ("about", 240), ("make", 220)):
            if len(str(row.get(key) or "")) > limit:
                found.append("%s: %s is over %d characters" % (name, key, limit))
        if re.search("[\u2013\u2014]", "%s %s %s %s" % (row.get("title"), row.get("gives"), row.get("about"), row.get("make"))):
            found.append("%s: has a dash as punctuation" % name)
        try:
            re.compile(row.get("match") or "")
        except re.error as error:
            found.append("%s: match is not a valid expression (%s)" % (name, error))
        if not isinstance(row.get("search"), list) or not row["search"]:
            found.append("%s: needs at least one search phrase" % name)
        seen.add(name)
    found += ["%s: unknown topic %s" % (ref, name) for ref, name in patterns["videos"].items() if name != SKIP and name not in seen]
    return found


# ---------- command line ----------

def _keep_trying(fetch: Callable) -> Callable:
    """One more try for a page that failed for a passing reason."""
    def again(url, *args, **kwargs):
        try:
            return fetch(url, *args, **kwargs)
        except youtube.YouTubeError as error:
            if not re.search(r"HTTP (429|5\d\d)|connect", str(error)):
                raise
            time.sleep(8)
            return fetch(url, *args, **kwargs)
    return again


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m morning_feed.radar")
    parser.add_argument("command", choices=("run", "channels", "join", "pending", "asked", "check"))
    parser.add_argument("folder", nargs="?", help="for pending and check: the folder with state.json")
    parser.add_argument("--data", default="data", help="folder with the last run's state.json")
    parser.add_argument("--out", default="out", help="folder to write state.json and opportunities.json to")
    args = parser.parse_args(argv)
    root, now = Path("."), utc_now()
    patterns = load(root / PATTERNS)
    if args.command in ("pending", "asked", "check"):
        state = load(Path(args.folder or args.data) / "state.json")
        rows = pending(patterns, state.get("listed") or [], state.get("breakouts") or [], now)
        if args.command == "pending":
            print("\n".join(json.dumps(row, ensure_ascii=False) for row in rows))
            return 0
        demand = load(root / comments.FILE)
        waiting = comments.waiting(demand, state.get("asked") or [])
        if args.command == "asked":
            print("\n".join(json.dumps(row, ensure_ascii=False) for row in waiting))
            return 0
        found = problems(patterns) + comments.problems(demand, {row.get("id") for row in patterns.get("patterns") or []})
        print("\n".join(found) if found else "ready: %d topics, %d videos filed, %d waiting; %d asks, %d comments waiting" % (
            len(patterns["patterns"]), len(patterns["videos"]), len(rows), len(demand["asks"]), len(waiting)))
        return 1 if found else 0

    state = load(Path(args.data) / "state.json")
    if args.command != "join":
        handles = parse_channels(json.loads((root / "youtube.json").read_text(encoding="utf-8")))
        fetch = _keep_trying(youtube.fetch_page)
        state["listed"] = read_channels(handles, state.get("listed") or [], fetch, post_json, now, 0.2)
        if args.command == "run":
            queries = plan(patterns, load(root / SETTINGS), state.get("breakouts") or [], youtube.fetch_page, now)
            names = {row["handle"].lower() for row in handles}
            status = search(state, queries, names, fetch, now, 0.1)
            hits = outliers_of(patterns, state["listed"], state["breakouts"], now)
            status.update(compare(state, hits, names, fetch, post_json, now, 0.1))
            recent = [row for row in hits if (_age(row, now) or 999) <= comments.MAX_AGE_DAYS]
            recent += [dict(video, handle=row["handle"]) for row in state["listed"] for video in row["videos"]
                       if (_age(video, now) or 999) <= RECENT_DAYS / 3 and video["id"] not in {hit["id"] for hit in recent}]
            try:
                client = comments.client_of(fetch("https://www.youtube.com/@%s/videos" % handles[0]["handle"]))
                status["comments"] = comments.collect(state, recent, post_json, client, now, 0.1)
            except youtube.YouTubeError as error:
                print("warning: no comments read (%s)" % error)
            state["status"] = dict(status, at=iso(now))
    if not state.get("listed"):
        print("Nothing collected yet.")
        return 1
    page = join(patterns, state["listed"], state.get("breakouts") or [], state.get("status") or {}, now, state, load(root / comments.FILE))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, value in (("state.json", state), ("opportunities.json", page)):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print("%d topics, %d videos, %d breakouts" % (len(page["patterns"]), len(page["videos"]), sum(1 for row in page["videos"] if row.get("small"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
