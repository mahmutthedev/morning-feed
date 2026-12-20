"""One-off trial of the Apify actor altimis/scweet for X posts (branch only, not used by the page).

Runs Scweet once with the same 12 searches the page uses (two accounts each, last 48 hours,
no replies), times it, maps the rows with the page's own normalise_post, and writes
trials/scweet/result.json: counts per account, time, cost, the run's status message, and the
field names of the rows (plus one sample row, which is a public post). Nothing about the
Apify account is written: only status/log lines about tweets, the trial or errors are kept.
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from morning_feed import xposts  # noqa: E402
from morning_feed.config import load_config  # noqa: E402

ACTOR = "altimis/scweet"
KEEP_LINE = re.compile(r"tweet|trial|remain|cooldown|capacity|error|fail|saved|row|quota|limit", re.I)
DROP_LINE = re.compile(r"user|email|account|token|plan id|proxy", re.I)


def clean_lines(lines):
    return [l for l in lines if KEEP_LINE.search(l) and not DROP_LINE.search(l)]


def keys(value, depth=0):
    if isinstance(value, dict) and depth < 3:
        return {k: keys(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list) and value and depth < 3:
        return [keys(value[0], depth + 1)]
    return type(value).__name__


def adapt(row):
    """Scweet rows keep X's own tweet object under `tweet`; lift media/entities from it."""
    if not isinstance(row, dict):
        return row
    merged = dict(row)
    inner = row.get("tweet")
    # Scweet's ids look like "tweet-2133985631860846733"; the number is also tweet.rest_id.
    rest = str((inner or {}).get("rest_id") or row.get("id") or "")
    merged["id"] = rest.replace("tweet-", "")
    merged["url"] = row.get("tweet_url")
    if isinstance(inner, dict) and isinstance(inner.get("media"), list) and inner["media"]:
        merged["media"] = inner["media"]
    if isinstance(inner, dict):
        legacy = inner.get("legacy") if isinstance(inner.get("legacy"), dict) else inner
        for key in ("extended_entities", "entities", "quoted_status", "retweeted_status", "card"):
            if key not in merged and legacy.get(key) is not None:
                merged[key] = legacy[key]
    return merged


def main():
    token = os.environ.get("APIFY_TOKEN") or ""
    if not token:
        sys.exit("APIFY_TOKEN missing")
    config = load_config(ROOT)
    x = config.settings["x"]
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=x["lookback_hours"])
    queries = xposts.build_queries(config.accounts, since, per_query=x["handles_per_query"])
    actor_input = {
        "search_terms": queries,
        "search_sort": "Latest",
        "max_items": 600,
        "per_input_limit": 100,
    }
    result = {"actor": ACTOR, "started_utc": now.isoformat(), "input": actor_input, "accounts": len(config.accounts)}
    attempts = []
    rows = []
    t0 = time.monotonic()
    for attempt in range(1, 4):
        a0 = time.monotonic()
        try:
            rows = xposts.run_actor(ACTOR, actor_input, token, 1000, timeout=900)
            info = dict(getattr(rows, "info", {}) or {})
            info["log_tail"] = clean_lines(info.get("log_tail") or [])
            info.pop("options", None)
            attempts.append({"attempt": attempt, "ok": True, "rows": len(rows),
                             "wall_seconds": round(time.monotonic() - a0, 1), "run": info})
            break
        except Exception as error:  # noqa: BLE001
            message = str(error).replace(token, "***")[:500]
            attempts.append({"attempt": attempt, "ok": False, "error": message,
                             "wall_seconds": round(time.monotonic() - a0, 1)})
            if "trial" in message.lower() or "subscribe" in message.lower():
                break
            time.sleep(60)
    result["attempts"] = attempts
    result["total_wall_seconds"] = round(time.monotonic() - t0, 1)

    wanted = {h.lower(): h for h in config.accounts}
    per_account = {h: 0 for h in config.accounts}
    dropped = {"not_on_list": 0, "reply": 0, "repost": 0, "too_old": 0, "unreadable": 0}
    with_media = 0
    for row in rows:
        post = xposts.normalise_post(adapt(row))
        if post is None:
            dropped["unreadable"] += 1
            continue
        handle = wanted.get(post["handle"].lower())
        if handle is None:
            dropped["not_on_list"] += 1
        elif post["is_reply"]:
            dropped["reply"] += 1
        elif post["is_repost"]:
            dropped["repost"] += 1
        elif post["published"] < since.strftime("%Y-%m-%dT%H:%M:%SZ"):
            dropped["too_old"] += 1
        else:
            per_account[handle] += 1
            with_media += bool(post["media"])
    result["kept"] = sum(per_account.values())
    result["kept_with_media"] = with_media
    result["accounts_with_posts"] = sum(1 for v in per_account.values() if v)
    result["per_account"] = per_account
    result["dropped"] = dropped
    result["row_fields"] = keys(rows[0]) if rows else None
    result["sample_row"] = rows[0] if rows else None
    result["sample_with_media"] = next((r for r in rows if (r.get("tweet") or {}).get("media")), None)
    result["sample_quote"] = next((r for r in rows if r.get("is_quote")), None)
    result["normalised_with_media"] = xposts.normalise_post(adapt(result["sample_with_media"])) if result["sample_with_media"] else None
    if result["normalised_with_media"]:
        result["normalised_with_media"].pop("drop", None)
    result["rows_compact"] = [[r.get("handle"), r.get("created_at"), r.get("is_reply"), r.get("is_quote"),
                               len((r.get("tweet") or {}).get("media") or [])] for r in rows]
    out = ROOT / "trials" / "scweet" / "result.json"
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False, default=str))
    print(json.dumps({k: v for k, v in result.items() if k not in ("sample_row", "row_fields")}, indent=1, default=str))


if __name__ == "__main__":
    main()
