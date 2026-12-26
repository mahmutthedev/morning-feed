"""Adds YouTubers to youtube.json from the "Add a YouTuber" box on the page.

The box opens a prefilled GitHub issue; .github/workflows/add-youtuber.yml runs this on issues of the repository's owner,
commits the list and answers in the issue. The text of an issue is only searched for handles and links, never run.

    TITLE="Add YouTuber: @handle" BODY="" python3 -m morning_feed.add_channels reply.md
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Callable, List

from . import youtube
from .config import parse_channels

FILE = "youtube.json"
MOST = 25                  # per issue
_CHANNEL = re.compile(r"(?:^|[\s,;(<])(?:(?:https?://)?(?:www\.|m\.)?youtube\.com/)?(?:@([A-Za-z0-9][A-Za-z0-9._-]{1,29}[A-Za-z0-9])|(?<=youtube\.com/)channel/(UC[A-Za-z0-9_-]{22}))(?=$|[\s,;)>/?])")
_OWN_HANDLE = re.compile(r"/@([A-Za-z0-9._-]{3,30})$")


def wanted(text: str) -> List[str]:
    """The channels a text names, as "@handle" or "channel/UC...", each once."""
    out = {}
    for handle, ref in _CHANNEL.findall(text):
        name = "@" + handle if handle else "channel/" + ref
        out.setdefault(name.lower(), name)
    return list(out.values())[:MOST]


def _plain(text: str) -> str:
    return re.sub(r"[^\w .,&'+-]", "", text or "").strip()[:60]


def add(root: Path, asked: List[str], fetch: Callable) -> str:
    """Adds the channels that load to youtube.json and says in words what happened."""
    path = root / FILE
    rows = parse_channels(json.loads(path.read_text(encoding="utf-8")))
    added, there, missing = [], [], []
    for name in asked:
        try:
            data = fetch("https://www.youtube.com/%s/videos" % name)
            channel = youtube.parse_channel_page(data)
            meta = (youtube.initial_data(data, "the channel page").get("metadata") or {}).get("channelMetadataRenderer") or {}
        except youtube.YouTubeError as error:
            print("warning: %s: %s" % (name, error))
            missing.append(name)
            continue
        own = _OWN_HANDLE.search(str(meta.get("vanityChannelUrl") or ""))
        handle = own.group(1) if own else name[1:] if name.startswith("@") else None
        if not channel["channel_id"] or not handle:
            missing.append(name)
        elif any(row["channel_id"] == channel["channel_id"] or row["handle"].lower() == handle.lower() for row in rows):
            there.append(_plain(channel["name"]) or handle)
        else:
            rows.append({"handle": handle, "channel_id": channel["channel_id"]})
            added.append(_plain(channel["name"]) or handle)
    if added:
        path.write_text("[\n%s\n]\n" % ",\n".join("  " + json.dumps({key: row[key] for key in ("handle", "channel_id") if row.get(key)}, ensure_ascii=False) for row in rows), encoding="utf-8")
    said = []
    if added:
        said.append("Added %s. All their videos are being read now and compared with their usual views, and show up under Videos, Opportunities in about 5 minutes." % ", ".join(added))
    if there:
        said.append("%s: already on your list." % ", ".join(there))
    if missing:
        said.append("Not found on YouTube: %s. Check the spelling, or paste the link of the channel." % ", ".join("`%s`" % name for name in missing))
    return "\n\n".join(said) or "No channel was found in this text. Write a handle such as `@nateherk`, or paste the link of the channel."


def main() -> int:
    text = "%s\n%s" % (os.environ.get("TITLE", ""), os.environ.get("BODY", ""))
    reply = add(Path("."), wanted(text), youtube.fetch_page)
    Path(sys.argv[1]).write_text(reply + "\n", encoding="utf-8")
    print(reply)
    return 0


if __name__ == "__main__":
    sys.exit(main())
