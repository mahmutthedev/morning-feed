"""Trial of the xquik/x-tweet-scraper Apify actor with the page's own collection code.

Runs only from .github/workflows/xquik-trial.yml on a test branch. It never builds or publishes
the page. It writes trials/xquik/result.json: counts, timings and costs, never the token, the
Apify account or any log line.
"""

import functools
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from morning_feed import xposts  # noqa: E402
from morning_feed.config import load_config  # noqa: E402
from morning_feed.dates import iso  # noqa: E402

ACTOR = "xquik/x-tweet-scraper"
PRICE_PER_TWEET = 0.00015  # USD, on every plan including Free (store pricing page, 20 Dec 2026)


def main() -> int:
    token = os.environ.get("APIFY_TOKEN") or ""
    variant = (ROOT / "trials" / "xquik" / "variant").read_text().strip() if (ROOT / "trials" / "xquik" / "variant").exists() else "one-run"
    config = load_config(ROOT)
    settings = json.loads(json.dumps(config.settings))
    settings["x"]["actor"] = ACTOR
    # one-run: all 12 searches (2 accounts each) in a single scraper run.
    # per-group: one run per search, like the page does today.
    settings["x"]["queries_per_run"] = 12 if variant == "one-run" else 1

    lines = []
    started = time.time()

    def log(message):
        line = "%5.0f s  %s" % (time.time() - started, message.replace(token, "***") if token else message)
        print(line, flush=True)
        lines.append(line)

    runs = []

    def run(actor, actor_input, tok, max_items):
        t0 = time.time()
        try:
            rows = xposts.run_actor(actor, actor_input, tok, max_items, timeout=420)
        except Exception as error:
            runs.append({"terms": len(actor_input.get("searchTerms") or []), "seconds": round(time.time() - t0),
                         "error": str(error).replace(tok, "***")[:200]})
            raise
        info = getattr(rows, "info", {}) or {}
        runs.append({"terms": len(actor_input.get("searchTerms") or []), "seconds": round(time.time() - t0),
                     "rows": len(rows), "apify_seconds": info.get("seconds"),
                     "platform_usd": info.get("cost_usd"), "charged": info.get("charged"),
                     "message": str(info.get("status_message") or "")[:200]})
        return rows

    now = datetime.now(timezone.utc)
    posts, status = xposts.collect_posts(config.accounts, settings, now, token, run=run, log=log)
    total = round(time.time() - started)

    rich = {
        "with_media": sum(1 for p in posts if p["media"]),
        "with_video_file": sum(1 for p in posts if any(m.get("video") for m in p["media"])),
        "with_links": sum(1 for p in posts if p["links"]),
        "with_quoted": sum(1 for p in posts if p["quoted"]),
        "with_card": sum(1 for p in posts if p["card"]),
        "with_avatar": sum(1 for p in posts if p["avatar"]),
        "with_views": sum(1 for p in posts if p["metrics"]["views"] is not None),
    }
    fetched = status.get("fetched") or 0
    result = {
        "actor": ACTOR,
        "variant": variant,
        "started": iso(now),
        "github_run": os.environ.get("GITHUB_RUN_ID"),
        "total_seconds": total,
        "accounts": len(config.accounts),
        "accounts_with_posts": sum(1 for n in status["per_account"].values() if n),
        "accounts_returned_anything": sum(1 for n in (status.get("returned_per_account") or {}).values() if n),
        "not_checked": status.get("not_checked") or [],
        "ok": status["ok"], "error": status["error"], "warning": status.get("warning"),
        "held": status.get("held"),
        "scraper_runs": runs,
        "fetched": fetched, "kept": status["kept"], "dropped": status["dropped"],
        "per_account": status["per_account"],
        "returned_per_account": status.get("returned_per_account"),
        "rich": rich,
        "row_shape": status.get("row_shape"),
        "tweet_cost_usd": round(fetched * PRICE_PER_TWEET, 4),
        "platform_usd": round(sum(r.get("platform_usd") or 0 for r in runs), 4),
        "log": lines,
    }
    out = ROOT / "trials" / "xquik" / "result.json"
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("total_seconds", "accounts_with_posts", "fetched", "kept", "not_checked", "error")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
