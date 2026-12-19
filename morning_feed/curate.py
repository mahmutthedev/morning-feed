"""The noise filter: Claude reads each new X post once and decides whether it is worth seeing.

Kept: news, launches, research, technical tips, demos and real analysis about AI.
Hidden: personal life, jokes, vague hype, reactions, complaints, engagement bait and plugs
for the author's own business that carry no news.

It needs the repository secret ANTHROPIC_API_KEY and the `anthropic` package (the workflow
installs it). Each post is judged once; the verdict is kept with the post in the archive.
When Claude can't be reached, nothing is hidden: unjudged posts stay on the page and are
judged by the next update.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from datetime import datetime
from typing import Callable, Iterable, List, Optional

from .dates import iso

MODEL = "claude-opus-5-5"   # settings.json "filter": {"model": ...} overrides it
# Change this when the instructions below change, so every post in the archive is judged again.
RULE = "2026-12-19"
BATCH_SIZE = 25
MAX_REQUESTS_PER_RUN = 20
PAUSE_SECONDS = 1.0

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

Give one verdict for every post. "why" is at most six words, such as "model launch" or "TV show"."""


class CurateError(Exception):
    """Claude could not be asked, or its answer could not be read. The filter stops for this update."""


class CurateSkip(Exception):
    """Claude declined this batch. Its posts stay unjudged and the filter goes on with the next batch."""


VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"n": {"type": "integer"}, "keep": {"type": "boolean"}, "why": {"type": "string"}},
                "required": ["n", "keep", "why"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["verdicts"],
    "additionalProperties": False,
}


def ask_claude(messages: List[dict], model: str, token: str) -> str:
    """One request to Claude. messages[0] is the instructions, messages[-1] the posts."""
    try:
        import anthropic
    except ImportError:
        raise CurateError("the anthropic package is not installed")
    client = anthropic.Anthropic(api_key=token, timeout=120.0)
    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=messages[0]["content"],
            messages=[{"role": "user", "content": messages[-1]["content"]}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": VERDICT_SCHEMA}},
            # If a post trips a safety check, the request is answered by a fallback model instead of failing.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError:
        raise CurateError("Claude did not accept the API key (check the ANTHROPIC_API_KEY secret)")
    except anthropic.PermissionDeniedError as error:
        raise CurateError("Claude refused the key (HTTP 403, %s)" % getattr(error, "type", "permission_error"))
    except anthropic.RateLimitError:
        raise CurateError("Claude's rate limit was reached; the rest is checked next update")
    except anthropic.APIStatusError as error:
        kind = getattr(error, "type", None) or ""
        if error.status_code == 402 or kind == "billing_error":
            raise CurateError("the Claude account is out of credit")
        raise CurateError("Claude answered HTTP %d%s" % (error.status_code, " (%s)" % kind if kind else ""))
    except anthropic.APIConnectionError:
        raise CurateError("could not reach Claude")
    if response.stop_reason == "refusal":
        raise CurateSkip()
    text = "".join(block.text for block in response.content if block.type == "text")
    if response.stop_reason == "max_tokens" or not text:
        raise CurateSkip()
    return text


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
    ask: Callable = ask_claude,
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
        status.update(ok=False, error="no ANTHROPIC_API_KEY secret yet, so new posts were not checked")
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
        except CurateSkip:
            status["skipped"] = status.get("skipped", 0) + len(batch)
            continue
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
