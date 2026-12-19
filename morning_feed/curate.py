"""The noise filter: a language model reads each new X post once and decides whether it is worth seeing.

Kept: news, launches, research, technical tips, demos and real analysis about AI.
Hidden: personal life, jokes, vague hype, reactions, complaints, engagement bait and plugs
for the author's own business that carry no news.

It runs on GitHub Models with the workflow's own GITHUB_TOKEN (permission "models: read"),
so there is no key to look after and no bill. Each post is judged once; the verdict is kept
with the post in the archive. When the model can't be reached, nothing is hidden: unjudged
posts stay on the page and are judged by the next update.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable, Iterable, List, Optional

from .dates import iso

ENDPOINT = "https://models.github.ai/inference/chat/completions"
MODEL = "openai/gpt-4.1-mini"
# Change this when the instructions below change, so every post in the archive is judged again.
RULE = "2026-12-19"
BATCH_SIZE = 12          # keeps each request under the free tier's 8,000-token input limit
MAX_REQUESTS_PER_RUN = 30   # GitHub Models' free tier allows about 150 requests a day for this model
PAUSE_SECONDS = 4.5         # and 15 a minute

INSTRUCTIONS = """\
You curate a personal morning feed for someone who follows AI closely for work. They read it to
learn what is new and useful in AI. Their time is short, so only posts that add value get through.

You get a list of X posts, each with a number. For each one decide: keep or hide.

KEEP a post when reading it tells the reader something worth knowing about AI or tech:
- launches, releases and updates of models, products, features or APIs
- research, papers, benchmarks, evaluations, data
- concrete technical tips, how-tos, workflows, prompts, code
- demos that show what a model or tool can do
- real news about AI companies, deals, policy, safety, the industry
- substantive analysis or an opinion with actual reasoning about AI
- news roundups and digests
Official accounts of AI labs and products announcing their own work count as news: keep them.

HIDE a post when it adds nothing for that reader:
- personal life: family, travel, food, health, TV shows, sport, games, hobbies
- jokes, memes, banter, shitposts, sarcasm, one-liners
- vague hype or a bare reaction with no information ("so back", "love this", "huge", "wow", emojis)
- thanks, congratulations, birthdays, anniversaries, nostalgia
- complaints about a company's customer service, bills or personal disputes
- engagement bait: questions or polls to the audience, "reply below", "who else"
- the author promoting their own company, product, course, newsletter, podcast, event or giveaway,
  or talking about how their own business is going, unless the post itself carries real AI news
- hiring posts, follower milestones, behind-the-scenes chatter
- cryptic remarks that only make sense with context the reader doesn't have

A short reaction to a quoted post: keep it only when the quoted post is itself valuable news,
because the reader sees the quoted post in full. When in doubt, keep a post only if it contains
a concrete fact, result or idea.

Answer with JSON only, in this shape:
{"verdicts": [{"n": 1, "keep": true, "why": "model launch"}, {"n": 2, "keep": false, "why": "TV show"}]}
One verdict for every post. "why" is at most six words."""


class CurateError(Exception):
    """The model could not be asked, or its answer could not be read."""


def ask_github_models(messages: List[dict], model: str, token: str, timeout: float = 60.0) -> str:
    body = {"model": model, "messages": messages, "temperature": 0, "response_format": {"type": "json_object"}}
    request = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode("utf-8"), method="POST")
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = str((json.loads(error.read().decode("utf-8")).get("error") or {}).get("message") or "")[:200]
        except Exception:
            pass
        raise CurateError("GitHub Models answered HTTP %d%s" % (error.code, ": " + detail if detail else ""))
    except urllib.error.URLError as error:
        raise CurateError("could not reach GitHub Models (%s)" % error.reason)
    except (OSError, ValueError) as error:
        raise CurateError("could not read GitHub Models' answer (%s)" % (error or type(error).__name__))
    try:
        return payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise CurateError("GitHub Models sent an answer without a message")


def _clip(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _host(url) -> str:
    try:
        host = urllib.parse.urlparse(str(url or "")).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def describe(item: dict, n: int) -> dict:
    """What the model is shown of one post."""
    entry = {"n": n, "author": "@%s (%s)" % (item.get("handle") or "", item.get("name") or ""),
             "text": _clip(item.get("text"), 700)}
    quoted = item.get("quoted")
    if isinstance(quoted, dict) and (quoted.get("text") or quoted.get("handle")):
        entry["quoted"] = "@%s: %s" % (quoted.get("handle") or "", _clip(quoted.get("text"), 300))
    card = item.get("card")
    if isinstance(card, dict) and card.get("title"):
        host = _host(card.get("url"))
        entry["link"] = _clip(card["title"], 150) + (" (%s)" % host if host else "")
    article = item.get("article")
    if isinstance(article, dict) and article.get("title"):
        entry["article"] = _clip(article["title"] + ". " + (article.get("preview") or ""), 400)
    media = item.get("media")
    if isinstance(media, list) and media:
        entry["media"] = "%d attached" % len(media)
    return entry


def _verdicts(answer: str, count: int) -> dict:
    try:
        data = json.loads(answer)
        rows = data["verdicts"] if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise CurateError("the model's answer was not the expected JSON")
    verdicts = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        n, keep = row.get("n"), row.get("keep")
        if isinstance(n, int) and 1 <= n <= count and isinstance(keep, bool):
            verdicts[n] = {"keep": keep, "why": _clip(row.get("why"), 80)}
    return verdicts


def _needs_judging(item: dict) -> bool:
    if item.get("kind") != "post":
        return False
    verdict = item.get("curation")
    return not (isinstance(verdict, dict) and verdict.get("rule") == RULE and isinstance(verdict.get("keep"), bool))


def curate(
    archive: dict,
    now: datetime,
    token: Optional[str],
    ask: Callable = ask_github_models,
    model: str = MODEL,
    batch_size: int = BATCH_SIZE,
    max_requests: int = MAX_REQUESTS_PER_RUN,
    pause: float = PAUSE_SECONDS,
) -> dict:
    """Judge every post in the archive that has no verdict yet. Returns what happened, for the report."""
    waiting = [item for item in archive["items"].values() if _needs_judging(item)]
    waiting.sort(key=lambda item: str(item.get("published") or ""), reverse=True)  # newest first
    status = {"ok": True, "model": model, "judged": 0, "hidden_now": 0, "waiting": len(waiting), "error": None}
    if not waiting:
        return status
    if not token:
        status.update(ok=False, error="no GitHub token, so new posts were not checked")
        return status

    for number, start in enumerate(range(0, len(waiting), batch_size)):
        if number >= max_requests:
            break
        if number and pause:
            time.sleep(pause)
        batch = waiting[start:start + batch_size]
        posts = [describe(item, n) for n, item in enumerate(batch, 1)]
        messages = [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps({"posts": posts}, ensure_ascii=False)},
        ]
        try:
            verdicts = _verdicts(ask(messages, model, token), len(batch))
        except CurateError as error:
            status.update(ok=False, error=str(error))
            break
        except Exception as error:  # never let the filter stop the morning's update
            status.update(ok=False, error="the noise filter failed (%s)" % type(error).__name__)
            break
        for n, item in enumerate(batch, 1):
            if n in verdicts:
                item["curation"] = dict(verdicts[n], rule=RULE, at=iso(now))
                status["judged"] += 1
                status["hidden_now"] += 0 if verdicts[n]["keep"] else 1

    status["waiting"] = sum(1 for item in archive["items"].values() if _needs_judging(item))
    return status


def visible(item: dict) -> bool:
    verdict = item.get("curation")
    return not (isinstance(verdict, dict) and verdict.get("keep") is False)


def shown(items: Iterable[dict]) -> List[dict]:
    return [item for item in items if visible(item)]


def hidden_summary(items: Iterable[dict]) -> List[dict]:
    """The hidden posts, newest first, so a wrong call can be spotted in Details."""
    return [
        {"handle": item.get("handle"), "text": _clip(item.get("text"), 140),
         "why": item["curation"].get("why") or "", "url": item.get("url")}
        for item in items if not visible(item)
    ]
