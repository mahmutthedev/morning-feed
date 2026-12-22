"""video_topics.json: what each YouTube video is about, and which videos cover the same thing.

Written by Claude after reading each video's transcript; the rules are in docs/video-topics.md.
It holds Claude's own words and moments to jump to, never the transcript itself. Views and scores
come from the last update. A video nobody has sorted yet is sorted by the words in its title and
marked as guessed.

    python3 -m morning_feed.topics pending YOUTUBE [TOPICS]     # videos still to sort
    python3 -m morning_feed.topics add YOUTUBE NEW [TOPICS]     # merge new entries, refresh the numbers
    python3 -m morning_feed.topics check YOUTUBE [TOPICS]       # run before committing
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

from .dates import iso, parse_date, utc_now

FILE = "video_topics.json"
KEEP_DAYS = 120       # how long a video stays after it left the channel's latest list
LIVES = ("now", "season", "evergreen")
FORMATS = ("Tutorial", "List", "Breakdown", "Feature news", "Model test", "Feature test", "Opinion", "Demo", "Course",
           "Interview", "Reaction", "Experiment", "Comparison", "Deep dive", "Film")
# id: name, what belongs there, and the title words that give a first guess
TOPICS = {
    "edit": ("Video editing", "Cutting, captions and motion graphics", r"video edit|edit(?:s|ing)? (?:my |your )?video|motion graphics"),
    "3d": ("3D and animation", "3D scenes, games and motion made with AI", r"\b3d\b|blender|\bgames?\b|animation"),
    "aivideo": ("AI video", "Clips, ads and films made by video models", r"ai video|seedance|kling|\bmuse\b|\bmagi\b|wan\b|\bveo\b|\bugc\b|ai film|trailer|micro drama"),
    "design": ("Design and websites", "Websites, images and visual style", r"design|website|nano banana|\bui\b|photo"),
    "repos": ("GitHub and free tools", "Open-source projects worth trying", r"git ?hub|\brepos?\b|open.source"),
    "model": ("New AI models", "Launches, tests and comparisons", r"\bgpt|\bopus \d|\bfable \d|\bsonnet \d|gemini \d|new model|astra"),
    "claude": ("Claude features", "What Anthropic just shipped and how to use it", r"claude(?:\u2019s|'s)? new|new claude|anthropic just|claude (?:projects|design|duet|meetings|dashboards|apps|\d\.0)"),
    "setup": ("Using Claude better", "Prompts, skills, memory and usage limits", r"skills?\b|prompt|memory|second brain|token|claude code|setup|master claude"),
    "agents": ("Agents and assistants", "AI that works by itself", r"agents?\b|jarvis|assistant|automat|n8n|\bbot\b"),
    "uses": ("Real uses", "What people do with AI, one example after another", r"ways to use|ways people|hacks|crazy things"),
    "money": ("Money and careers", "Jobs, skills and businesses", r"business|career|money|millionaire|paying|\bjobs?\b|\$\d"),
    "news": ("News and opinion", "What is happening and what it means", r"bubble|hack(?:ed)? was|ipo\b|robots?\b|internet"),
}
_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def load(path) -> Optional[dict]:
    """The file as it is, or None when it is missing or broken."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _videos(data) -> dict:
    rows = data.get("videos") if isinstance(data, dict) and data.get("version") == 1 else None
    if not isinstance(rows, dict):
        return {}
    return {ref: row for ref, row in rows.items() if _ID.match(ref) and isinstance(row, dict)}


def _groups(data) -> List[dict]:
    rows = data.get("groups") if isinstance(data, dict) and data.get("version") == 1 else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _live(channels) -> dict:
    """{video id: (video, channel handle)} for everything the last update lists."""
    out = {}
    for channel in channels or []:
        if isinstance(channel, dict):
            for video in channel.get("videos") or []:
                if isinstance(video, dict) and _ID.match(str(video.get("id"))):
                    out[video["id"]] = (video, channel.get("handle"))
    return out


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1].rsplit(" ", 1)[0] + "\u2026"


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _points(row: dict) -> list:
    length = _number(row.get("length"))
    out = []
    for point in row.get("points") if isinstance(row.get("points"), list) else []:
        if isinstance(point, list) and len(point) == 2 and isinstance(point[0], int) and point[0] >= 0 \
                and (length is None or point[0] < length) and _text(point[1], 120):
            out.append([point[0], _text(point[1], 120)])
    return sorted(out)[:8]


def guess(title: str) -> dict:
    """A first sorting from the title alone, until the video has been read."""
    title = str(title or "").lower()
    return {"topics": [key for key, (_, _, words) in TOPICS.items() if re.search(words, title)][:3], "guessed": True}


def _sorted_words(row: dict) -> Optional[dict]:
    """The part Claude wrote, or None when the entry can't be used."""
    names = [key for key in row["topics"] if key in TOPICS] if isinstance(row.get("topics"), list) \
        and all(isinstance(key, str) for key in row["topics"]) else []
    summary = _text(row.get("summary"), 260)
    if not names or not summary or row.get("life") not in LIVES:
        return None
    return {"topics": names[:3], "life": row["life"], "format": row.get("format") if row.get("format") in FORMATS else "",
            "look": _text(row.get("look"), 60), "summary": summary, "points": _points(row)}


def check(data: Optional[dict], channels, now: datetime) -> Optional[dict]:
    """What the page shows: every listed video, plus sorted ones that left the list lately. None without channels."""
    handles = {channel.get("handle") for channel in channels or [] if isinstance(channel, dict)}
    if not handles:
        return None
    saved, live, rows = _videos(data), _live(channels), []
    for ref in list(live) + [ref for ref in saved if ref not in live]:
        row = saved.get(ref, {})
        video, handle = live.get(ref, (None, row.get("channel")))
        words = _sorted_words(row)
        out = {"id": ref, "channel": handle, "length": _number(row.get("length"))}
        if video:
            out.update(title=_text(video.get("title"), 200), published=video.get("published"), views=_number(video.get("views")),
                       score=_number(video.get("outlier")))
            if video.get("approx"):
                if parse_date(row.get("published")):
                    out["published"] = row["published"]
                else:
                    out["approx"] = True
        else:
            published = parse_date(row.get("published"))
            if words is None or handle not in handles or published is None or published < now - timedelta(days=KEEP_DAYS):
                continue
            out.update(title=_text(row.get("title"), 200), published=iso(published), views=_number(row.get("views")),
                       score=_number(row.get("score")))
        out.update(words or guess(out["title"]))
        rows.append(out)
    rows.sort(key=lambda row: row.get("published") or "", reverse=True)

    owner, groups = {row["id"]: row["channel"] for row in rows}, []
    for row in _groups(data):
        refs = [ref for ref in row["videos"] if isinstance(ref, str) and ref in owner] if isinstance(row.get("videos"), list) else []
        group = {"id": _text(row.get("id"), 40), "title": _text(row.get("title"), 90), "text": _text(row.get("text"), 420),
                 "try": _text(row.get("try"), 260), "life": row.get("life") if row.get("life") in LIVES else "season",
                 "videos": list(dict.fromkeys(refs))}
        if group["title"] and group["text"] and len({owner[ref] for ref in refs}) >= 2:
            groups.append(group)
    written = data.get("written_at") if isinstance(data, dict) else None
    return {"written_at": written if parse_date(written) else None,
            "topics": [{"id": key, "name": name, "about": about} for key, (name, about, _) in TOPICS.items()],
            "groups": groups, "videos": rows}


# ---------- for the writer ----------

def pending(data: Optional[dict], channels) -> List[dict]:
    """Listed videos without a usable entry."""
    saved = _videos(data)
    return [{"id": ref, "channel": handle, "title": video.get("title"), "published": video.get("published")}
            for ref, (video, handle) in _live(channels).items() if _sorted_words(saved.get(ref, {})) is None]


def add(data: Optional[dict], new: dict, channels, now: datetime) -> dict:
    """The file with new entries merged in and every listed video's title, views and score refreshed."""
    videos = dict(_videos(data))
    for ref, row in (new.get("videos") or {}).items():
        videos[ref] = dict(videos.get(ref, {}), **row)
    for ref, (video, handle) in _live(channels).items():
        if ref in videos:
            row = dict(videos[ref], title=video.get("title"), channel=handle, views=video.get("views"), score=video.get("outlier"))
            if not row.get("published") or not video.get("approx"):
                row["published"] = video.get("published")
            videos[ref] = row
    return {"version": 1, "written_at": iso(now), "videos": videos, "groups": new["groups"] if "groups" in new else _groups(data)}


def problems(data: Optional[dict], channels) -> List[str]:
    """Why this file should not be committed yet."""
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("videos"), dict) \
            or not parse_date(data.get("written_at")):
        return ["the file is missing or broken, or version or written_at is wrong"]
    found, saved = [], _videos(data)
    found += ["%s: not a YouTube video id with an entry" % ref for ref in data["videos"] if ref not in saved]
    for ref, row in saved.items():
        if _sorted_words(row) is None:
            found.append("%s: needs known topics (got %s), a summary, and a life of %s" % (ref, row.get("topics"), "/".join(LIVES)))
        if row.get("format") not in FORMATS:
            found.append("%s: unknown format %s" % (ref, row.get("format")))
        if not parse_date(row.get("published")) or not row.get("title") or not row.get("channel"):
            found.append("%s: title, channel or published is missing" % ref)
        points = row.get("points") if isinstance(row.get("points"), list) else []
        if len(_points(row)) != len(points):
            found.append("%s: a point is empty, past the end of the video, or one of more than 8" % ref)
        words = [row.get("summary")] + [point[-1] for point in points if isinstance(point, list) and point]
        if re.search("[\u2013\u2014]", " ".join(str(word) for word in words)):
            found.append("%s: has a dash as punctuation" % ref)
        if len(str(row.get("summary"))) > 260:
            found.append("%s: the summary is over 260 characters" % ref)
    seen = set()
    for row in _groups(data):
        refs = row.get("videos") if isinstance(row.get("videos"), list) else []
        found += ["group %s: %s has no entry" % (row.get("id"), ref) for ref in refs if ref not in saved]
        if not row.get("id") or row["id"] in seen or not row.get("title") or not row.get("text") or row.get("life") not in LIVES:
            found.append("group %s: needs its own id, a title, a text and a life" % row.get("id"))
        if len(str(row.get("text"))) > 420 or len(str(row.get("try") or "")) > 260:
            found.append("group %s: text or try is too long" % row.get("id"))
        if len({saved[ref].get("channel") for ref in refs if ref in saved}) < 2:
            found.append("group %s: needs videos from two channels" % row.get("id"))
        if re.search("[\u2013\u2014]", "%s %s" % (row.get("text"), row.get("try"))):
            found.append("group %s: has a dash as punctuation" % row.get("id"))
        seen.add(row.get("id"))
    return found


def main(argv: List[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("pending", "add", "check") or (argv[0] == "add" and len(argv) < 3):
        print(__doc__)
        return 2
    command, youtube = argv[0], load(argv[1])
    if youtube is None:
        print("can't read " + argv[1])
        return 2
    channels = youtube.get("channels")
    rest = argv[3:] if command == "add" else argv[2:]
    path = Path(rest[0] if rest else FILE)
    data = load(path)
    if command == "pending":
        print(json.dumps(pending(data, channels), ensure_ascii=False, indent=1))
        return 0
    if command == "add":
        new = load(argv[2])
        if new is None or (data is None and path.exists()):
            print("can't read " + (argv[2] if new is None else str(path)))
            return 2
        data = add(data, new, channels, utc_now())
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    found = problems(data, channels)
    print("\n".join(found) if found else "ready: %d videos sorted, %d groups, %d still to sort"
          % (len(data["videos"]), len(data["groups"]), len(pending(data, channels))))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
