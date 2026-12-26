"""The Repos tab: which AI repositories on GitHub are popular, how fast they grow, and which are blowing up.

    python3 -m morning_feed.repos --data data --out out

Runs on its own through the day (.github/workflows/repos.yml), apart from the morning update, and collects
no X posts. It writes two files, which the workflow keeps on the branch "repo-data":

    state.json   every repository being tracked, with its star counts and daily history
    repos.json   what the page shows (template_new.html reads it when it is opened)
    todo.json    repositories on the page without a summary yet, with the start of their README

The summaries are in repo_notes.json, written by Claude (docs/repo-notes.md).

Where repositories come from: GitHub's search (new ones, and the biggest under each AI topic), GitHub's
Trending pages, and GitHub links on Hacker News. Once found, a repository stays tracked. Stars per day come
from GitHub's star history (GET /repos/{owner}/{repo}/stargazers/history), so a repository found today
already has its past. Between two of those, the star count of every run is kept for the hours in between.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .dates import iso, parse_date, utc_now

try:
    from zoneinfo import ZoneInfo
    STAR_DAYS = ZoneInfo("America/Los_Angeles")   # GitHub's star history counts days in Pacific time
except Exception:  # no time zone data on this machine
    STAR_DAYS = timezone(timedelta(hours=-8))

API = "https://api.github.com"
HOUR, DAY = 3600.0, 86400.0

TOPICS = ("ai", "llm", "ai-agents", "agent", "agents", "agentic-ai", "claude", "claude-code", "claude-skills", "agent-skills",
          "codex", "mcp", "mcp-server", "generative-ai", "rag", "chatgpt", "openai", "gemini", "machine-learning", "deep-learning",
          "artificial-intelligence", "large-language-models", "stable-diffusion", "text-to-speech", "computer-vision",
          "llm-inference", "vibe-coding", "ai-coding", "local-llm", "transformers")
AI_TOPICS = set(TOPICS) - {"agent", "agents"} | {
    "llms", "gpt", "gpt-4", "ai-agent", "anthropic", "ollama", "langchain", "llama", "deepseek", "qwen", "mistral", "huggingface",
    "nlp", "pytorch", "tensorflow", "diffusion-models", "text-to-image", "text-to-video", "image-generation", "speech-recognition",
    "neural-network", "neural-networks", "reinforcement-learning", "model-context-protocol", "llmops", "multi-agent", "fine-tuning",
    "prompt-engineering", "vector-database", "embeddings", "copilot", "cursor", "openai-codex", "ai-assistant", "computer-use"}
AI_WORDS = re.compile(
    r"\b(A\.?I\.?|AGI|LLMs?|VLMs?|GPT[-\w.]*|ChatGPT|OpenAI|Anthropic|Claude|Codex|Gemini|DeepSeek|Qwen|Mistral|Ollama|Copilot|"
    r"Hugging ?Face|RAG|MCP|agentic|(?:coding|autonomous|multi|sub)[- ]?agents?|agent (?:harness|skills?|framework|memory)|"
    r"(?:your|for|of) agents|language models?|machine learning|deep learning|neural|transformers?|diffusion model|"
    r"text-to-(?:speech|image|video)|speech-to-text|vibe[- ]cod\w+)(?![A-Za-z])", re.I)
# Things that get many stars and are never worth a look here.
JUNK = re.compile(
    r"jail ?-?break|破甲|破限|uncensored|nsfw|\b18\+|girlfriend|undress|deepfake|\bcrack(?:ed)?\b|keygen|aimbot|\bcheats?\b|"
    r"free[- ]api[- ]keys?|account generator|unlocker", re.I)

MAX_TRACKED = 2500
SEARCHES_PER_RUN = 10    # each run repeats this many of the wide searches, taking turns; the first run does all
PASSED_DAYS = 5          # how long a repository that isn't about AI is not looked at again
HISTORY_HOURS = 20       # star history older than this is fetched again even when nothing moved
MAX_HISTORY = 2600       # star histories fetched in one run (GitHub allows 5,000 requests an hour)
MAX_SECONDS = 600        # after this long no more star histories are fetched, so the run always gets saved
SNAPSHOT_HOURS = 80
KEEP_DAYS = 75
PAGE_DAYS = 60
PER_LIST = 60

BLOW_STARS = 100         # fewer stars than this in a day is not blowing up
BLOW_TIMES = 4           # and it has to be this many times the usual day
NEW_DAYS, NEW_STARS = 14, 150


# ---------- asking ----------

class GitHub:
    """GitHub's API, slow enough to stay inside its limits. Answers None for what isn't there."""

    def __init__(self, token: Optional[str]):
        self.token, self.remaining = token, None
        self.lock, self.next = threading.Lock(), {}

    def wait_turn(self, kind: str, gap: float) -> None:
        """Keeps requests of one kind this many seconds apart, over all threads."""
        with self.lock:
            turn = max(time.monotonic(), self.next.get(kind, 0.0))
            self.next[kind] = turn + gap
        time.sleep(max(0.0, turn - time.monotonic()))

    def ask(self, path: str, params: Optional[dict] = None, body: Optional[dict] = None):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "morning-feed"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(3):
            self.wait_turn("any", 0.075)   # GitHub slows down whoever asks more than 900 times a minute
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30) as answer:
                    if answer.headers.get("X-RateLimit-Resource") == "core":
                        self.remaining = int(answer.headers.get("X-RateLimit-Remaining") or 0)
                    return json.loads(answer.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                if error.code in (404, 409, 410, 422, 451):
                    return None
                wait = error.headers.get("Retry-After") or ""
                spent = error.headers.get("X-RateLimit-Remaining") == "0"
                if spent and error.headers.get("X-RateLimit-Resource") == "core":
                    self.remaining = 0
                if attempt == 2 or spent:   # used up for this hour: waiting a few seconds changes nothing
                    raise
                time.sleep(min(60, int(wait)) if wait.isdigit() else 5 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(3)

    def left(self) -> int:
        """How many requests are left this hour. Every job of this repository draws on the same 5,000."""
        try:
            self.remaining = int(self.ask("/rate_limit")["resources"]["core"]["remaining"])
        except Exception:
            self.remaining = self.remaining or 0
        return self.remaining

    def search(self, query: str, page: int = 1) -> List[str]:
        self.wait_turn("search", 2.1)   # 30 searches a minute
        found = self.ask("/search/repositories", {"q": query, "sort": "stars", "order": "desc", "per_page": 100, "page": page})
        return [row["full_name"] for row in (found or {}).get("items") or []]


def fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (morning-feed)"})
    with urllib.request.urlopen(request, timeout=25) as answer:
        return answer.read().decode("utf-8", "replace")


# ---------- finding repositories ----------

NOT_OWNERS = {"sponsors", "topics", "features", "orgs", "apps", "about", "login", "trending", "marketplace", "collections",
              "settings", "blog", "security", "enterprise", "users", "search", "notifications", "stars", "site"}


def repo_name(url: str) -> Optional[str]:
    match = re.match(r"https?://(?:www\.)?github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)", url or "")
    if not match or match.group(1).lower() in NOT_OWNERS:
        return None
    return match.group(1) + "/" + re.sub(r"\.git$", "", match.group(2))


def trending_names(page: str) -> List[str]:
    """The repositories on a github.com/trending page, in order."""
    names = []
    for block in page.split("<article")[1:]:
        match = re.search(r'<h2[^>]*>.*?href="/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)"', block, re.S)
        if match and match.group(1) not in names:
            names.append(match.group(1))
    return names


def hacker_news(fetch: Callable[[str], str], now: datetime) -> Dict[str, dict]:
    since = int((now - timedelta(days=7)).timestamp())
    query = urllib.parse.urlencode({"tags": "story", "query": "github.com", "restrictSearchableAttributes": "url",
                                    "numericFilters": "points>30,created_at_i>%d" % since, "hitsPerPage": 200})
    found = {}
    for hit in json.loads(fetch("https://hn.algolia.com/api/v1/search_by_date?" + query)).get("hits") or []:
        name = repo_name(hit.get("url"))
        if name and hit.get("objectID") and (hit.get("points") or 0) > found.get(name, {}).get("points", 0):
            found[name] = {"points": hit["points"], "url": "https://news.ycombinator.com/item?id=%s" % hit["objectID"]}
    return found


def wide_searches(now: datetime) -> List[str]:
    """The biggest repositories under each AI topic, for those that are popular but not new."""
    lately = (now - timedelta(days=365)).strftime("%Y-%m-%d")
    return (["topic:%s stars:>300" % topic for topic in TOPICS]
            + ["topic:%s stars:300..4000 created:>%s" % (topic, lately) for topic in TOPICS[:12]]
            + ["%s in:name,description stars:>1000" % word for word in ("LLM", '"AI agent"', "Claude", "MCP")])


def discover(github, fetch: Callable[[str], str], now: datetime, wide: List[str], log: Callable = print) -> Tuple[List[str], dict, dict, List[str]]:
    """Names of repositories to look at, who is on Trending, who is on Hacker News, and what didn't load."""
    names, trending, failed = [], {}, []

    def attempt(label, action):
        try:
            return action()
        except Exception as error:   # one source that is down must not cost the others
            failed.append(label)
            log("warning: %s did not load: %s: %s" % (label, type(error).__name__, error))
            return None

    def day(back):
        return (now - timedelta(days=back)).strftime("%Y-%m-%d")

    searches = [("created:>%s stars:>40" % day(3), 1), ("created:>%s stars:>80" % day(10), 1), ("created:>%s stars:>80" % day(10), 2),
                ("created:>%s stars:>300" % day(45), 1), ("created:>%s stars:>300" % day(45), 2)]
    searches += [(query, 1) for query in wide]
    for query, page in searches:
        names += attempt("GitHub search (%s)" % query, lambda: github.search(query, page)) or []
    for since in ("daily", "weekly"):
        for language in ("", "/python", "/typescript", "/rust"):
            label = "GitHub Trending %s%s" % (since, language)
            page = attempt(label, lambda: fetch("https://github.com/trending%s?since=%s" % (language, since)))
            found = trending_names(page) if page else []
            if page and not found:
                failed.append(label)
            names += found
            if since == "daily" and not language:
                trending = {name: place for place, name in enumerate(found, 1)}
    mentions = attempt("Hacker News", lambda: hacker_news(fetch, now)) or {}
    names += list(mentions)
    return list(dict.fromkeys(names)), trending, mentions, failed


FIELDS = ("nameWithOwner description stargazerCount forkCount createdAt pushedAt isArchived isFork "
          "primaryLanguage { name } owner { avatarUrl(size: 80) } repositoryTopics(first: 15) { nodes { topic { name } } }")


def look_up(github, names: List[str], log: Callable = print) -> Dict[str, Optional[dict]]:
    """Today's facts of many repositories, 50 per question. None means GitHub no longer has it."""
    found: Dict[str, Optional[dict]] = {}

    def ask(batch):
        parts = []
        for index, name in enumerate(batch):
            owner, repo = name.split("/", 1)
            parts.append("r%d: repository(owner: %s, name: %s) { %s }" % (index, json.dumps(owner), json.dumps(repo), FIELDS))
        try:
            return batch, github.ask("/graphql", body={"query": "{ %s }" % " ".join(parts)}) or {}
        except Exception as error:
            log("warning: %d repositories could not be looked up: %s" % (len(batch), error))
            return batch, {}

    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(ask, [names[start:start + 50] for start in range(0, len(names), 50)]))
    for batch, answer in answers:
        rows, gone = answer.get("data") or {}, {
            error["path"][0] for error in answer.get("errors") or [] if error.get("type") == "NOT_FOUND" and error.get("path")}
        for index, name in enumerate(batch):
            row = rows.get("r%d" % index)
            if row:
                found[name] = {
                    "name": row["nameWithOwner"], "about": " ".join((row.get("description") or "").split())[:300],
                    "stars": row["stargazerCount"], "forks": row["forkCount"], "created": row["createdAt"], "pushed": row.get("pushedAt"),
                    "archived": bool(row.get("isArchived")), "fork": bool(row.get("isFork")),
                    "language": (row.get("primaryLanguage") or {}).get("name"), "avatar": (row.get("owner") or {}).get("avatarUrl"),
                    "topics": [node["topic"]["name"] for node in (row.get("repositoryTopics") or {}).get("nodes") or []]}
            elif "r%d" % index in gone:
                found[name] = None
    return found


def is_ai(repo: dict) -> bool:
    words = " ".join((repo["name"].replace("/", " ").replace("_", " ").replace("-", " "), repo.get("about") or ""))
    if JUNK.search(" ".join([repo["name"], repo.get("about") or ""] + (repo.get("topics") or []))):
        return False
    return bool(set(repo.get("topics") or []) & AI_TOPICS or AI_WORDS.search(words))


# ---------- growth ----------

def read_history(weeks) -> Dict[str, int]:
    """GitHub's weeks of daily star counts as {"2026-12-25": 2602}."""
    days = {}
    for week in weeks or []:
        sunday = datetime.fromtimestamp(week["week"], timezone.utc).date()
        for index, count in enumerate(week.get("days") or []):
            days[(sunday + timedelta(days=index)).isoformat()] = int(count)
    return days


def _midnight(day: date) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=STAR_DAYS).timestamp()


def star_day(moment: float) -> date:
    return datetime.fromtimestamp(moment, STAR_DAYS).date()


def curve(repo: dict) -> List[Tuple[float, float]]:
    """(time, stars) points that never go down: every midnight of the star history, then each count since."""
    points = []
    history = repo.get("history")
    if history:
        taken, stars = history["at"], float(history["stars"])
        points.append((taken, stars))
        day = star_day(taken)
        while day.isoformat() in history["days"]:
            stars -= history["days"][day.isoformat()]
            points.append((_midnight(day), max(0.0, stars)))
            day -= timedelta(days=1)
    points += [(moment, float(count)) for moment, count in repo.get("counts") or []]
    points.sort()
    # Removed stars make a count smaller than an earlier one: bring the earlier ones down to it.
    for index in range(len(points) - 2, -1, -1):
        if points[index][1] > points[index + 1][1]:
            points[index] = (points[index][0], points[index + 1][1])
    return points


def stars_at(points: List[Tuple[float, float]], moment: float) -> Optional[float]:
    """The number of stars at a moment, on a straight line between the two nearest points."""
    if not points or moment < points[0][0]:
        return None
    for (early, low), (late, high) in zip(points, points[1:]):
        if moment <= late:
            return low + (high - low) * ((moment - early) / (late - early) if late > early else 1)
    return points[-1][1]


def growth(repo: dict, now: float) -> dict:
    """Stars gained in the last 24 hours, 7 days and 30 days, and in the same stretch before each."""
    points = curve(repo)
    born = parse_date(repo["created"]).timestamp()

    def level(moment):
        return 0.0 if moment <= born else stars_at(points, moment)

    def gained(start, end):
        first, last = level(now - start), level(now - end)
        return None if first is None or last is None else int(round(last - first))

    out = {}
    for key, length in (("day", DAY), ("week", 7 * DAY), ("month", 30 * DAY)):
        full = now - length * 2 >= born   # a repository younger than two stretches has nothing to compare with
        out[key] = gained(length, 0)
        out[key + "_before"] = gained(length * 2, length) if full else None
    return out


def usual_day(repo: dict, now: float) -> Optional[float]:
    """The median day of the four weeks before the last two days. None for a repository younger than ten days."""
    if now - parse_date(repo["created"]).timestamp() < 10 * DAY or not repo.get("history"):
        return None
    today, days = star_day(now), repo["history"]["days"]
    past = [days.get((today - timedelta(days=back)).isoformat()) for back in range(3, 31)]
    first = star_day(parse_date(repo["created"]).timestamp()).isoformat()
    past = [count for back, count in zip(range(3, 31), past)
            if count is not None and (today - timedelta(days=back)).isoformat() >= first]
    return statistics.median(past) if len(past) >= 5 else None


def blowing_up(repo: dict, grown: dict, now: float) -> Optional[dict]:
    """Why a repository counts as blowing up right now, or None."""
    day = grown.get("day")
    if day is None:
        return None
    age = (now - parse_date(repo["created"]).timestamp()) / DAY
    usual = usual_day(repo, now)
    days = (repo.get("history") or {}).get("days") or {}
    peak = max([days.get((star_day(now) - timedelta(days=back)).isoformat()) or 0 for back in range(0, 8)])
    pace, over = day, 24
    # The last few hours, from this program's own counts: catches a jump long before a full day has passed.
    recent = [moment for moment, _ in repo.get("counts") or [] if 1.5 * HOUR <= now - moment <= 6 * HOUR]
    if recent:
        points = curve(repo)
        hours = (now - max(recent)) / HOUR
        lately = stars_at(points, now) - stars_at(points, max(recent))
        if lately >= 40 and lately * 24 / hours > pace * 1.5:
            pace, over = lately * 24 / hours, hours
    if pace < 0.35 * peak:
        return None    # it did blow up, but that is over
    if usual is not None and pace >= BLOW_STARS and pace >= BLOW_TIMES * max(usual, 5):
        return {"times": round(pace / max(usual, 1), 1), "usual": int(round(usual)), "hours": round(over, 1),
                "stars": int(round(pace * over / 24))}
    if age <= NEW_DAYS and pace >= NEW_STARS:
        return {"new": True, "hours": round(over, 1), "stars": int(round(pace * over / 24))}
    return None


def direction(repo: dict, grown: dict, now: float) -> Optional[str]:
    """Whether the last two days run faster or slower than the days before them."""
    points, born = curve(repo), parse_date(repo["created"]).timestamp()
    if now - born < 4 * DAY or (grown.get("week") or 0) < 20:
        return None
    start = max(born, now - 9 * DAY)
    middle, first = stars_at(points, now - 2 * DAY), 0.0 if start == born else stars_at(points, start)
    if middle is None or first is None or not points:
        return None
    lately = (points[-1][1] - middle) / 2
    before = (middle - first) / ((now - 2 * DAY - start) / DAY)
    return "up" if lately > 1.3 * before else "down" if lately < 0.7 * before else "steady"


# ---------- summaries ----------

NOTES = "repo_notes.json"
README_CHARS = 1500


def load_notes(path: Path) -> Dict[str, str]:
    """{"owner/name": "What it is, in a sentence or two."}, without regard to capitals in the name."""
    try:
        notes = json.loads(Path(path).read_text(encoding="utf-8"))
        return {str(name).lower(): " ".join(text.split())[:400] for name, text in notes.items() if isinstance(text, str) and text.strip()}
    except (OSError, ValueError, AttributeError):
        return {}


def readme_start(text: str) -> str:
    """The first words of a README, without badges, pictures, tags and link addresses."""
    text = re.sub(r"<!--.*?-->|<(style|svg|table)\b.*?</\1>|^---\n.*?\n---\n", " ", text, flags=re.S | re.I)
    text = re.sub(r"!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])", " ", text)
    text = re.sub(r"\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])", r"\1", text)
    text = re.sub(r"<[^>]*>|^\[[^\]]+\]:.*$|[#|>]+|-{3,}", " ", text, flags=re.M)
    text = re.sub(r"[*`]+", "", text)
    return " ".join(text.split())[:README_CHARS]


def add_notes(page: dict, notes: Dict[str, str], fetch: Callable[[str], str]) -> List[dict]:
    """Puts the summaries on the page's rows and returns what still needs one."""
    todo = []
    for row in page["repos"]:
        note = notes.get(row["name"].lower())
        if note:
            row["note"] = note
        else:
            todo.append({"name": row["name"], "about": row.get("about"), "stars": row["stars"], "blowing_up": bool(row.get("blow"))})

    def read(row):
        for file in ("README.md", "readme.md", "README.rst", "README_EN.md"):
            try:
                row["readme"] = readme_start(fetch("https://raw.githubusercontent.com/%s/HEAD/%s" % (row["name"], file)))
                return
            except Exception:
                continue   # not there under this name

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(read, todo))
    return sorted(todo, key=lambda row: not row["blowing_up"])


# ---------- one run ----------

def history_due(repo: dict, now: float) -> float:
    """How much a repository needs a new star history: 0 for not at all."""
    history = repo.get("history")
    if not history:
        age = max(2.0, (now - parse_date(repo["created"]).timestamp()) / DAY)
        return 1e9 + 1e4 * repo["stars"] / age   # the fastest growing first
    moved = repo["stars"] - history["stars"]
    old = (now - history["at"]) / HOUR
    if old < 0.9:
        return 0
    if moved >= max(25, 0.02 * history["stars"]) or star_day(now) != star_day(history["at"]) and moved >= 25:
        return 1e6 + moved
    return old if old >= HISTORY_HOURS else 0


def update(state: dict, github, fetch: Callable[[str], str], when: datetime, log: Callable = print, workers: int = 8) -> dict:
    """Brings the state up to date and returns what the page shows."""
    now = when.timestamp()
    repos: Dict[str, dict] = state.setdefault("repos", {})
    clock = time.monotonic()
    wide = wide_searches(when)
    turn = state.get("turn", 0) % len(wide)
    state["turn"] = turn + SEARCHES_PER_RUN if repos else 0
    if repos:
        wide = (wide + wide)[turn:turn + SEARCHES_PER_RUN]
    names, trending, mentions, failed = discover(github, fetch, when, wide, log)
    log("%d repositories found in %d s" % (len(names), time.monotonic() - clock))
    passed = state["passed"] = {name: moment for name, moment in (state.get("passed") or {}).items() if now - moment < PASSED_DAYS * DAY}
    known = {name.lower() for name in repos} | set(passed)
    wanted = list(repos) + [name for name in names if name.lower() not in known]
    facts = look_up(github, wanted, log)
    if wanted and not any(facts.values()):
        raise RuntimeError("GitHub answered for none of the repositories")
    log("%d looked up after %d s" % (len(facts), time.monotonic() - clock))

    renamed = {}
    for asked, fact in facts.items():
        old = repos.pop(asked, None)
        if not fact or fact["fork"] or fact["archived"] or not is_ai(fact):
            passed[asked.lower()] = int(now)
            continue
        repo = repos.get(fact["name"]) or old or {"found": now, "counts": []}
        repo.update(fact)
        repo["counts"] = [row for row in repo["counts"] if now - row[0] <= SNAPSHOT_HOURS * HOUR and row[0] < now] + [[int(now), fact["stars"]]]
        repos[fact["name"]] = repo
        renamed[asked.lower()] = fact["name"]
    trending = {renamed.get(name.lower(), name): place for name, place in trending.items()}
    mentions = {renamed.get(name.lower(), name): row for name, row in mentions.items()}

    room = max(0, min(MAX_HISTORY, github.left() - 500))
    due = sorted((name for name in repos if history_due(repos[name], now) > 0), key=lambda name: -history_due(repos[name], now))
    log("%d repositories tracked, %d need their star history, room for %d" % (len(repos), len(due), room))

    def get_history(name):
        if github.remaining == 0 or time.monotonic() - clock > MAX_SECONDS:
            return name, "no requests or time left, the next run goes on"
        try:
            weeks = github.ask("/repos/%s/stargazers/history" % name, {"per_page": 12})
            return name, read_history(weeks) if weeks is not None else None
        except Exception as error:
            return name, error

    missed, reason = 0, None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name, days in pool.map(get_history, due[:room]):
            if not isinstance(days, dict):
                missed, reason = missed + 1, days
                continue
            oldest = (star_day(now) - timedelta(days=KEEP_DAYS)).isoformat()
            repos[name]["history"] = {"at": int(now), "stars": repos[name]["stars"],
                                      "days": {day: count for day, count in days.items() if oldest <= day <= star_day(now).isoformat()}}
    log("%d star histories after %d s" % (len(due[:room]) - missed, time.monotonic() - clock))
    if missed:
        log("warning: %d star histories did not load (%s)" % (missed, reason))
    if missed > 20 and missed > len(due[:room]) / 2:
        failed.append("GitHub star history")

    rows = []
    for name, repo in repos.items():
        grown = growth(repo, now)
        rows.append((name, repo, grown, blowing_up(repo, grown, now)))
    for name, repo, grown, blow in rows:
        if blow:
            repo["blow_since"] = repo.get("blow_since") or int(now)
            repo["blow_seen"] = int(now)
        elif now - repo.get("blow_seen", 0) > 2 * DAY:
            repo.pop("blow_since", None)   # the next time counts as a new one
    if len(rows) > MAX_TRACKED:
        ranked = sorted(rows, key=lambda row: (row[3] is None, -(row[2]["month"] or 0) - row[1]["stars"] / 50))
        for name, _, _, _ in ranked[MAX_TRACKED:]:
            del repos[name]
        rows = ranked[:MAX_TRACKED]

    shown = {}
    for key in ("day", "week", "month"):
        for row in sorted(rows, key=lambda row: -(row[2][key] or 0))[:PER_LIST]:
            shown[row[0]] = row
    for row in sorted(rows, key=lambda row: -row[1]["stars"])[:PER_LIST]:
        shown[row[0]] = row
    for row in rows:
        if row[3]:
            shown[row[0]] = row
    state["updated"] = iso(when)
    return {
        "updated": iso(when), "tracked": len(rows), "failed": failed,
        "repos": sorted((page_row(repo, grown, blow, trending.get(name), mentions.get(name), now)
                         for name, repo, grown, blow in shown.values()), key=lambda row: -(row["day"] or 0)),
    }


def page_row(repo: dict, grown: dict, blow: Optional[dict], place: Optional[int], mention: Optional[dict], now: float) -> dict:
    row = {key: repo.get(key) for key in ("name", "about", "stars", "forks", "created", "language", "avatar")}
    row["url"] = "https://github.com/" + repo["name"]
    row.update(grown, direction=direction(repo, grown, now))
    days = (repo.get("history") or {}).get("days") or {}
    born, today = star_day(parse_date(repo["created"]).timestamp()), star_day(now)
    # What came in after the last star history belongs to today.
    late = max(0, repo["stars"] - repo["history"]["stars"]) if days else 0
    series = [[day, days.get(day, 0) + (late if back == 0 else 0)] for back, day in
              ((back, (today - timedelta(days=back)).isoformat()) for back in range(PAGE_DAYS - 1, -1, -1))
              if day >= born.isoformat() and (day in days or back == 0)]
    if days:
        row["first_day"], row["days"] = series[0][0], [count for _, count in series]
    if blow:
        row["blow"] = dict(blow, since=iso(datetime.fromtimestamp(repo["blow_since"], timezone.utc)))
    if place:
        row["trending"] = place
    if mention:
        row["hn"] = mention
    # Real projects get forked. Thousands of stars with hardly a fork is what bought stars look like.
    if repo["stars"] >= 500 and repo["forks"] < 0.01 * repo["stars"] and not mention:
        row["few_forks"] = True
    return row


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m morning_feed.repos")
    parser.add_argument("--data", default="data", help="folder with the last run's state.json")
    parser.add_argument("--out", default="out", help="folder to write state.json and repos.json to")
    args = parser.parse_args(argv)
    try:
        state = json.loads((Path(args.data) / "state.json").read_text(encoding="utf-8"))
        assert isinstance(state["repos"], dict)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        print("No state from an earlier run: starting afresh.")
        state = {}
    page = update(state, GitHub(os.environ.get("GH_TOKEN")), fetch_text, utc_now())
    todo = add_notes(page, load_notes(Path(NOTES)), fetch_text)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, value in (("state.json", state), ("repos.json", page), ("todo.json", todo)):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    blowing = [row for row in page["repos"] if row.get("blow")]
    print("%d repositories on the page, %d blowing up, %d without a summary" % (len(page["repos"]), len(blowing), len(todo)))
    for row in blowing:
        print("  %-45s %6d stars, +%s in 24 h, %s" % (row["name"], row["stars"], row["day"], row["blow"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
