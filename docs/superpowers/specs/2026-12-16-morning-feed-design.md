# Morning feed: design

Date: 2026-12-16. Owner: Mahmut (mahmutthedev).

## Revision, 2026-12-16 (evening)

Mahmut saw the first version and rejected the page: cluttered, gloomy, hard to
click. Changed at his request:

- Removed the 45-minute timer, the routine ruler, the Saved list, the notes
  questions and the Markdown export. The page is a feed and nothing else.
- One column of large cards. The whole card opens the article or post.
- Light, warm colours on every device (no dark theme), rounded type, big
  buttons: Everything, Articles, Posts, and one button per account under Posts.
- The latest briefing is a single card at the top of Everything.
- 30 cards at a time with a "Show more" button.
- Articles show a picture when their feed provides one.
- The collection report is one line at the foot with a "Details" toggle.

Second request the same evening, posts only:

- A post is fully readable on the page: complete text, the complete quoted post
  with its own media, photos in a grid with a full-size viewer (arrows, swipe,
  Esc), and video and GIFs playing in place from X's own files.
- A post card is no longer a link. The only way out to X is one button,
  "N comments on X".
- Link previews are shown as a card that opens the linked page.
- Every card has one label for its kind: Video, GIF, Photo, N photos, Article,
  Poll, Quote, Link, Long post, Text. The label is decided by what the author
  attached, in that order. It is worked out when the page is built, not stored.

Where this revision and the text below disagree, the revision wins. The
collection side (sources, accounts, rules, hosting) is unchanged.

## Intent and why

Mahmut wants a morning routine of about 45 minutes: read, pick a few things,
write about them. The writing feeds his AI videos and posts. He needs one page
he can scroll each morning that holds only sources he chose, so that picking is
quick and nothing is pushed at him by an algorithm.

## Goals

- One page, readable on phone and laptop, refreshed every morning before 06:00
  in Kuala Lumpur (UTC+8) without his Mac being awake.
- Three kinds of content, in the order of his routine:
  1. Briefing: the latest issue of one daily AI newsletter (The Rundown AI).
  2. Articles: new posts from Anthropic (News, Engineering, Research), OpenAI,
     Google DeepMind, Hugging Face, Cursor, Simon Willison and Latent Space.
  3. Posts: X posts from accounts he picks, and from nobody else.
- He controls the account list by editing one plain file. Starting list:
  MatthewBerman, AnthropicAI, OpenAI, theo.
- Save items to a shortlist, time the 45 minutes, write notes against five
  questions, export the day's picks and notes as Markdown.
- Scroll back 14 days.

## Non-goals

- No AI ranking, scoring, summaries or recommendations. Newest first, with an
  optional "most liked" sort for posts.
- No accounts, login, database or server. No Next.js/Supabase stack.
- No replies or reposts in the Posts list (original posts and quote posts only).
- No in-page editing of the account list.
- No Mac scheduler in this version (the program still runs locally by hand).

## Anti-goals

- A post from an account that is not on his list ever appearing.
- A broken source (one feed down, the scraper failing) blanking the whole page.
- His Apify token appearing in the repository, the page, or any log.
- Content from the web being able to run script in the page.

## Constraints

- Hosting is GitHub: Actions for the schedule, Pages for the page. On a free
  account that means a public repository and a public page address.
- X posts come through Apify (his choice). X's terms prohibit scraping; no X
  login of his is used.
- Apify actor: `kaitoeasyapi/twitter-x-data-tweet-scraper-pay-per-result-cheapest`.
  It runs over the API on Apify's free plan, takes X search queries in
  `searchTerms`, and bills per post returned. Swappable in `settings.json`.
- The token is supplied only as the `APIFY_TOKEN` environment variable (a
  repository secret on GitHub). Mahmut enters it himself.
- Python standard library only, compatible with Python 3.9 to 3.13, so it runs
  on a GitHub runner or a Mac with no install step.
- Anthropic has no feeds of its own; three community-maintained feeds are used
  and can lag.

## Approaches considered

1. **Hosted on GitHub (chosen).** A scheduled workflow collects, builds one
   static page and publishes it. Works on the phone, runs while the Mac sleeps,
   costs nothing, and the whole pipeline can be tested from outside his Mac.
   Trade-off: public page address.
2. **Mac only.** A launchd job builds a local page. Private, nothing hosted.
   Trade-off: no phone, refreshes only when the Mac is awake. Rejected by
   Mahmut in favour of hosting; the same program still runs locally.
3. **Full web app (Next.js, Supabase, Vercel), as in the earlier plan.** Allows
   accounts, a database and server-side ranking. Rejected: far more to run and
   maintain than a one-person reading page needs, and ranking is a non-goal.

## What he sees

A page headed by today's date and one sentence saying what is new and when it
was collected. Under it, a bar that stays in view with four tabs (Briefing,
Articles, Posts, Saved) and the 45-minute timer. A thin ruler across the top
shows the five phases of the routine (briefing 5, browse 5, read one 15,
posts 8, write 12 minutes) filling as time passes.

- Lists are grouped by day (Today, Yesterday, then dates), newest first.
- An article row shows source, title (the link), a short excerpt and time.
- A post shows avatar, name, handle, time, text with working links, images,
  a quoted post if any, like/repost/reply/view counts, Save and Open on X.
- Posts can be filtered to one account and sorted newest or most liked.
- Saving an item marks its title with a highlighter stroke and adds it to
  Saved. Saved keeps its own copy, so picks outlive the 14-day window.
- Saved also holds the notes: five questions, autosaved per day, with
  "Copy as Markdown" and "Download .md" for the day's picks and notes.
- On a wide screen Saved sits beside the feed so he can write while scrolling.
- Items that arrived since the collection he last looked at carry a "new" dot.
- The foot of the page reports the last collection: which sources loaded,
  which failed and why, posts per account, and any handle that looks wrong.

Saved items, notes, timer state and the "new" marker live in the browser he
uses (localStorage), not in the repository.

## Rules that matter

- A post is kept only if its author's handle is on the list (case-insensitive),
  it is newer than the look-back window, and it is not a reply or repost.
- Each morning's run looks back 36 hours; duplicates are merged and their
  counts refreshed.
- Failure of one source never stops the others. The page is still published.
  The run fails (red) only when nothing at all could be collected.
- With no token, or an empty account list, the page is built without posts and
  says what to do.
- Editing `accounts.txt`, `feeds.json` or `settings.json` on GitHub triggers a
  fresh run, so changes show within a couple of minutes.

## How it is built (my calls)

- One Python package, `morning_feed`, run as `python3 -m morning_feed`.
- Generated output goes to a `gh-pages` branch as a single fresh commit each
  run: `index.html`, `archive.json` (the 14-day store, read back on the next
  run), `report.json`, `.nojekyll`. `main` holds code and the three config
  files.
- The page is one self-contained HTML file: inline CSS and script, system
  fonts, no external requests except post images and avatars from X's CDN.
  Data is embedded as JSON and rendered with DOM text nodes only.
- Scheduled at 21:37 UTC (05:37 in Kuala Lumpur), also on manual trigger and on
  pushes to `main`.

## Left to the builder

Internal structure of modules, exact wording of interface copy, visual styling
within the description above, and test design.
