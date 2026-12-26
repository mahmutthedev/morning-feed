"""Is an outlier repeatable? For every outlier: how similar videos by other creators did, and how the creator's own did.

Misses count as much as hits: the channels read by radar.py are kept with their latest videos, whatever those got.
Used by radar.py; the results are shown on the page in Videos, Opportunities.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Callable, Dict, FrozenSet, List, Optional, Set

from .dates import parse_date

CLOSE = 0.42               # how alike two titles are, from 0 to 1, to count as the same idea
CLOSE_OWN = 0.3            # a creator words their own videos more freely
BIG = 3                    # times the usual that counts as an outlier of one's own
SETTLED_DAYS = 5           # a younger video that is still below its usual says nothing yet
SHOWN = 4                  # examples kept for the page
MIN_RATED = 10             # videos needed before a topic gets a rate

_COMMON = set("""a about actually ai all beg begging an and any anyone are as at be been before best better but by can crazy day did do does don ever every everyone everything
finally first for free from full get gets give gave go got had has have here hidden hours how i if in insane into is it its just know less let like literally
made make makes making me minute minutes more most my need never new no not now of on one only or other our out over own part people really s should so
step still stop t than that the their them then there these they this those to too top tutorial under up update use used using version very video videos
was watch way we were what when which who why will with without work works you your""".split())


@lru_cache(maxsize=None)
def words(title: str) -> FrozenSet[str]:
    """The words that say what a video is about."""
    found = re.findall(r"[a-z0-9][a-z0-9.+#-]*", re.sub(r"[\u2019']s?\b", "", title.lower()))
    clean = (word.strip(".-") for word in found)
    return frozenset(word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word for word in clean if word and word not in _COMMON)


class Titles:
    """Compares titles. A word that few titles use says more than one that many use."""

    def __init__(self, titles: List[str]):
        counted = Counter(word for title in titles for word in words(title))
        self.top = math.log(len(titles) + 1)
        self.weight = {word: math.log((len(titles) + 1) / count) for word, count in counted.items()}

    def _sum(self, chosen) -> float:
        return sum(self.weight.get(word, self.top) ** 2 for word in chosen)

    def closeness(self, one: str, other: str) -> float:
        a, b = words(one), words(other)
        shared = a & b
        if len(shared) < 2:
            return 0.0
        return self._sum(shared) / math.sqrt(self._sum(a) * self._sum(b))


def _days(row: dict, now: datetime) -> Optional[float]:
    when = parse_date(row.get("published"))
    return (now - when) / timedelta(days=1) if when else None


def _counts(row: dict, now: datetime) -> bool:
    age = _days(row, now)
    return bool(row.get("times")) and (row["times"] >= 1 or age is None or age >= SETTLED_DAYS)


def _sum_up(rows: List[dict]) -> dict:
    rows = sorted(rows, key=lambda row: -row["times"])
    # Two of the best and two of the worst, so the page shows the misses as well.
    shown = rows if len(rows) <= SHOWN else rows[:SHOWN // 2] + rows[-(SHOWN - SHOWN // 2):]
    return {"n": len(rows), "channels": len({row["handle"] for row in rows}), "beat": sum(row["times"] >= 1 for row in rows), "big": sum(row["times"] >= BIG for row in rows),
            "hits": len({row["handle"] for row in rows if row["times"] >= BIG}), "typical": round(statistics.median(row["times"] for row in rows), 1) if rows else None,
            "rows": [[row["id"], row["title"], row["times"], row["handle"]] for row in shown]}


def verdict(own: dict, others: dict) -> str:
    """both, own, others: who can repeat it. oneoff: enough others tried and it failed. early: too little to compare with."""
    enough_own, enough_others = own["n"] >= 3, others["channels"] >= 4
    own_works = enough_own and own["beat"] / own["n"] >= 0.6 and own["typical"] >= 1.5
    others_work = enough_others and others["hits"] >= 3 and others["big"] / others["n"] >= 0.3
    if own_works or others_work:
        return "both" if own_works and others_work else "own" if own_works else "others"
    own_fails = enough_own and own["beat"] / own["n"] < 0.5
    others_fail = enough_others and others["big"] / others["n"] < 0.2 and others["typical"] < 1.2
    return "oneoff" if others_fail or own_fails else "early"


def check(outliers: List[dict], channels: Dict[str, List[dict]], topic: Callable, broad: Set[str], now: datetime) -> Dict[str, dict]:
    """What the similar videos say about each outlier. A creator's own video also counts as similar when it is on the same
    narrow topic, however its title is worded."""
    rows = {row["id"]: row for videos in channels.values() for row in videos}
    titles = Titles([row["title"] for row in rows.values()])
    index = defaultdict(set)
    for row in rows.values():
        for word in words(row["title"]):
            index[word].add(row["id"])
    out = {}
    for hit in outliers:
        name = topic(hit["id"], hit["title"])
        near = Counter(ref for word in words(hit["title"]) for ref in index[word] if titles.weight.get(word, titles.top) > 1)
        others = [rows[ref] for ref, _ in near.items() if ref != hit["id"] and rows[ref]["handle"] != hit["handle"] and _counts(rows[ref], now)
                  and titles.closeness(hit["title"], rows[ref]["title"]) >= CLOSE]
        own = [row for row in channels.get(hit["handle"], []) if row["id"] != hit["id"] and _counts(row, now)
               and ((name and name not in broad and topic(row["id"], row["title"]) == name) or titles.closeness(hit["title"], row["title"]) >= CLOSE_OWN)]
        mine, theirs = _sum_up(own), _sum_up(others)
        mine["before"] = sum((row.get("published") or "") < (hit.get("published") or "") for row in own)
        out[hit["id"]] = {"own": mine, "others": theirs, "verdict": verdict(mine, theirs)}
    return out


def rates(channels: Dict[str, List[dict]], topic: Callable, picked: Set[str], now: datetime, days: int = 180) -> dict:
    """How often a video on each topic beats its channel's usual, next to any video of the same channels. Videos that the
    search itself picked are left out: they were chosen for doing well."""
    topics, everything = defaultdict(list), []
    for videos in channels.values():
        for row in videos:
            age = _days(row, now)
            if row["id"] in picked or not _counts(row, now) or (age is not None and age > days):
                continue
            everything.append(row)
            name = topic(row["id"], row["title"])
            if name:
                topics[name].append(row)

    def rate(rows):
        return {"n": len(rows), "channels": len({row["handle"] for row in rows}), "beat": sum(row["times"] >= 1 for row in rows), "big": sum(row["times"] >= BIG for row in rows)}
    return {"all": rate(everything), "topics": {name: rate(rows) for name, rows in topics.items() if len(rows) >= MIN_RATED}}
