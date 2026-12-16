# Morning feed Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** A scheduled program that collects a daily AI briefing, lab articles and X posts from a fixed list of accounts, and publishes them as one scrollable page.

**Architecture:** A dependency-free Python package collects from RSS/Atom feeds and one Apify actor, merges into a 14-day JSON archive, and renders a single self-contained HTML page. A GitHub Actions workflow runs it on a schedule and force-pushes the output to `gh-pages`, which GitHub Pages serves; the archive is read back from that branch on the next run.

**Tech Stack:** Python 3.9+ standard library (`urllib`, `xml.etree`, `html.parser`, `json`, `unittest`), vanilla HTML/CSS/JS, GitHub Actions, GitHub Pages, Apify API v2.

**Spec:** `docs/superpowers/specs/2026-12-16-morning-feed-design.md`

## Global Constraints

- Python standard library only; must run on Python 3.9 through 3.13.
- The Apify token is read only from the `APIFY_TOKEN` environment variable and never written to a file, the page, a log line or an exception message.
- A post is kept only if its author handle is in `accounts.txt` (case-insensitive).
- All web content reaches the page as embedded JSON and is rendered as text nodes; links are emitted only for `http:`/`https:` URLs.
- Timestamps are stored as UTC ISO strings ending in `Z`; the browser converts to local time.
- Defaults: `keep_days` 14, `lookback_hours` 36, `max_posts_per_run` 300, `handles_per_query` 10, `max_items_per_feed` 30, feed timeout 20 s.
- Actor: `kaitoeasyapi/twitter-x-data-tweet-scraper-pay-per-result-cheapest`.
- Tests run with `python3 -m unittest discover -s tests`. Fixtures use invented handles and placeholder text only.

## Review Focus

1. One feed is down or blocked (HTTP 403): the others still load, the page is built, the footer names the failure. (Task 2, Task 6)
2. The scraper returns rows that are not from the list (promo or mock rows, other authors): they are dropped and counted. (Task 3)
3. Content containing `</script>`, tags or `javascript:` links: shown as text, never executed or linked. (Task 5)
4. No token, or an empty/typo'd account list: the page builds without posts and says why; bad lines are reported. (Task 1, Task 3, Task 6)
5. Missing or corrupt archive: start from empty instead of failing. (Task 4)
6. An undated feed item still listed after it aged out: it must not reappear as new. (Task 4)

## File Structure

| File | Responsibility |
|------|----------------|
| `accounts.txt` | X handles, one per line |
| `feeds.json` | Article and briefing sources |
| `settings.json` | Optional overrides of defaults |
| `morning_feed/dates.py` | `utc_now`, `iso`, `parse_date` |
| `morning_feed/config.py` | Read and validate the three config files |
| `morning_feed/feeds.py` | Fetch and parse RSS/Atom into article items |
| `morning_feed/xposts.py` | Build queries, run the Apify actor, normalise and filter posts |
| `morning_feed/store.py` | Load, merge, prune and save the archive |
| `morning_feed/site.py` | Embed data into `template.html` |
| `morning_feed/template.html` | The page: markup, CSS, script |
| `morning_feed/__main__.py` | Orchestrate one run, write output and report |
| `.github/workflows/morning.yml` | Schedule, restore archive, run, publish |
| `tests/` | One test module per source module, plus fixtures |

## Item shapes

Article: `{"id": "a:<16 hex>", "kind": "article", "section": "briefing"|"articles", "source": str, "title": str, "url": str, "summary": str, "published": iso|None, "first_seen": iso}`

Post: `{"id": "x:<tweet id>", "kind": "post", "section": "posts", "handle": str, "name": str, "avatar": str|None, "verified": bool, "text": str, "url": str, "published": iso, "first_seen": iso, "metrics": {"likes","reposts","replies","quotes","views"}, "media": [{"type","url"}], "links": [{"short","url","display"}], "quoted": {"handle","name","text","url"}|None}`

---

### Task 1: Dates and config

**Files:** Create `morning_feed/__init__.py`, `morning_feed/dates.py`, `morning_feed/config.py`, `accounts.txt`, `feeds.json`, `settings.json`. Test: `tests/test_dates.py`, `tests/test_config.py`.

**Interfaces (produces):**
- `dates.utc_now() -> datetime`, `dates.iso(dt) -> str`, `dates.parse_date(value: str) -> datetime | None` (aware, UTC).
- `config.parse_accounts(text) -> tuple[list[str], list[str]]` (handles, rejected lines).
- `config.load_config(root: Path) -> Config` with fields `root, accounts, rejected_accounts, feeds, settings`; raises `ConfigError`.
- `config.DEFAULT_SETTINGS`.

- [x] Tests: RFC 822, ISO with `Z`, ISO with offset and fractional seconds, date-only, tweet format `Thu Oct 17 09:30:41 +0000 2024`, garbage returns `None`.
- [x] Tests: `parse_accounts` accepts `theo`, `@theo`, `https://x.com/theo`, strips `# comments` and blanks, de-duplicates case-insensitively keeping first spelling, returns invalid lines (`theo.v3`, 16+ chars) as rejected.
- [x] Tests: `load_config` merges `settings.json` over defaults (nested `x`), works with `settings.json` absent, raises `ConfigError` for a feed without an http(s) URL or with an unknown section.
- [x] Implement, run, commit.

### Task 2: Feeds

**Files:** Create `morning_feed/feeds.py`. Test: `tests/test_feeds.py`, fixtures `tests/fixtures/rss.xml`, `tests/fixtures/atom.xml`.

**Interfaces:** consumes `dates`. Produces `strip_html(str) -> str`, `parse_feed(data: bytes, feed: dict, now) -> list[dict]`, `fetch_url(url, timeout=20.0) -> bytes`, `collect_feeds(feeds, now, max_items=30, timeout=20.0, fetch=fetch_url) -> tuple[list[dict], list[dict]]` (items, statuses `{"name","section","ok","items","error"}`), `FeedError`.

- [x] Tests: RSS item maps to the article shape; Atom entry uses `link[@rel=alternate]/@href` and `published` or `updated`; `content:encoded` used when `description` is absent; summary is tag-free, entity-decoded, at most 280 characters, ends on a word; relative links resolve against the feed URL; non-http links drop the item; ids are stable across runs and differ between feeds; item without a date has `published` `None`.
- [x] Tests: a document containing `<!ENTITY` raises `FeedError`; malformed XML raises `FeedError`.
- [x] Tests: `collect_feeds` with a fetch that raises for one feed returns the other feed's items and one failed status carrying the error text; `max_items` keeps the newest.
- [x] Implement, run, commit.

### Task 3: X posts

**Files:** Create `morning_feed/xposts.py`. Test: `tests/test_xposts.py`, fixture `tests/fixtures/apify_items.json`.

**Interfaces:** consumes `dates`. Produces `build_queries(handles, since, include_replies=False, include_reposts=False, per_query=10, precise=True) -> list[str]`, `normalise_post(raw: dict) -> dict | None`, `run_actor(actor, actor_input, token, max_items, timeout=300.0, http=http_json) -> list[dict]`, `collect_posts(handles, settings, now, token, run=run_actor) -> tuple[list[dict], dict]`, `ApifyError`.

Query format: `(from:a OR from:b) since:2026-12-15_09:30:00_UTC -filter:replies`; with `precise=False` the date is `since:2026-12-15`; `include:nativeretweets` is appended only when reposts are included. If the precise query returns nothing, retry once with `precise=False`.

API calls (base `https://api.apify.com/v2`, header `Authorization: Bearer <token>`): `POST /acts/{user~actor}/runs?maxItems=N` with the input JSON; `GET /actor-runs/{id}?waitForFinish=30` until status is `SUCCEEDED`, `FAILED`, `ABORTED` or `TIMED-OUT`; `GET /datasets/{defaultDatasetId}/items?format=json&clean=true&limit=N`.

- [x] Tests: `build_queries` batches by `per_query`, formats both date styles, adds the reply filter only when replies are excluded.
- [x] Tests: `normalise_post` maps the actor's shape (`id`, `url`, `text`, `createdAt`, `author.userName/name/profilePicture`, counts, `extendedEntities.media`, `entities.urls`, `quoted_tweet`), tolerates alternative keys (`fullText`, `author.screen_name`, `favorite_count`), unescapes entities, removes the trailing media `t.co` link, returns `None` for rows without id, text, author or date and for `type` other than `tweet`.
- [x] Tests: `collect_posts` drops and counts authors not on the list, replies, reposts and posts older than `since`; counts `per_account`; without a token returns `configured: False` and never calls `run`; with no handles likewise; a `run` that raises gives `ok: False` with the message; the token never appears in the status.
- [x] Tests: `run_actor` with a fake `http` follows start, poll, items; raises `ApifyError` on a `FAILED` run and on timeout.
- [x] Implement, run, commit.

### Task 4: Archive

**Files:** Create `morning_feed/store.py`. Test: `tests/test_store.py`.

**Interfaces:** `load_archive(path) -> dict` (`{"version": 1, "items": {}, "seen": {}}`), `merge(archive, items, now, keep_days=14) -> dict` (`{"added","updated","pruned"}`), `save_archive(path, archive)`, `items_newest_first(archive) -> list[dict]`.

- [x] Tests: new items are added with `first_seen = now`; a re-fetched post updates metrics and keeps `first_seen`; items older than `keep_days` (by `published`, else `first_seen`) are pruned and never added; an undated item whose id is in `seen` is not re-added; missing file and corrupt JSON both load as empty; save then load round-trips; ordering is newest first.
- [x] Implement, run, commit.

### Task 5: Page

**Files:** Create `morning_feed/site.py`, `morning_feed/template.html`. Test: `tests/test_site.py`.

**Interfaces:** `embed_json(data) -> str`, `render_page(page_data: dict) -> str` where `page_data = {"title", "generated_at", "items", "report", "accounts"}`.

- [x] Tests: `embed_json` output contains no `<`, `>` or `&` and parses back to the same data; `render_page` output contains exactly one data block, round-trips items containing `</script><script>alert(1)</script>`, and leaves no `__FEED_DATA__` placeholder.
- [x] Implement the template per the spec's "What he sees"; check it by running the script against a generated page in headless Chrome at 390 px and 1280 px.
- [x] Commit.

### Task 6: Run command

**Files:** Create `morning_feed/__main__.py`. Test: `tests/test_run.py`.

**Interfaces:** `run(root, data_dir, out_dir, now=None, env=os.environ, fetch=feeds.fetch_url, run_actor=xposts.run_actor) -> int`, `main(argv=None) -> int`. Writes `data_dir/archive.json`, `out_dir/index.html`, `out_dir/archive.json`, `out_dir/report.json`, `out_dir/.nojekyll`.

- [x] Tests (temp dirs, fake fetch and fake actor): a normal run writes all five files, returns 0 and the report lists every feed and per-account counts; one failing feed still returns 0 and is named in the report; no token returns 0 with `x.configured` false; every source failing returns 1 but still writes the page; a second run with the same data adds nothing.
- [x] Implement, run, commit.

### Task 7: Workflow and README

**Files:** Create `.github/workflows/morning.yml`, `README.md`, `.gitignore`.

- [x] Workflow: triggers `schedule: "37 21 * * *"`, `workflow_dispatch`, `push` to `main` (ignoring `**.md` and `docs/**`); `permissions: contents: write`; concurrency group `morning-feed`; steps: checkout, tests (skipped on schedule), restore `archive.json` from `gh-pages` if present, run with `APIFY_TOKEN` from secrets, force-push `site/` as a single commit to `gh-pages`.
- [x] README: where the page is, how to change accounts and sources, how to refresh by hand, what it costs, how to run locally, where to look when something is missing.
- [x] Commit.

### Task 8: Live check

- [x] Run locally against the feeds reachable from the build machine; open the page in headless Chrome; fix what is wrong.
- [x] Push; confirm the workflow run; read `report.json` from `gh-pages`; fix any feed URL that fails from GitHub's runners; confirm the page loads at the Pages address.
- [x] Live check of X posts against the real scraper: 23 posts from all four accounts on 2026-12-16, after pointing the job at the `APIFY_TOKEN` environment.
