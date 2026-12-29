# Morning feed

One page, rebuilt every morning: the day's AI briefing, new articles from the labs, and X posts from accounts you pick and nobody else.

**The page:** https://mahmutthedev.github.io/morning-feed/

The latest briefing sits at the top. Three buttons switch between Everything, Articles and Posts, and under Posts you can pick one account. Set apart from those, Videos is one list of the latest 20 uploads from each YouTube channel in `youtube.json`, newest first, or one channel at a time. Each video shows its views, its outlier score (its views over the median of the channel's last 20, so 3× means three times the channel's usual), the channel's photo and subscriber count, and how long ago it went up, which the page keeps counting by itself.

Inside Videos, Latest is that list and Opportunities says which videos are worth making now: topics that can be made again, each with what it gives the viewer, the videos on it, and how far each one beat its channel's usual views ("14× their usual"). It covers every video of the channels in `youtube.json` and, found by a daily search, small channels with a video at 10 times their usual or more. Each outlier says whether similar videos worked too, for other creators and for the same one, with the flops counted. Well-liked comments that ask for something the video left out are listed as demand ([`demand.json`](demand.json)). YouTubers can be added right there. The numbers come from [`morning_feed/radar.py`](morning_feed/radar.py) in its own workflow, the topics from [`patterns.json`](patterns.json), the search phrases from [`radar.json`](radar.json), and the summaries from [`video_topics.json`](video_topics.json), written by Claude after reading transcripts, which are not published. The rules are in [`docs/video-topics.md`](docs/video-topics.md).

- An article card is one big link: tap it to open the article.
- A post is read in full on the page: the whole text, the quoted post, photos (tap one to see it full size and swipe through the set) and video, which plays in place. The one button that leaves for X is "comments on X".
- Every card carries a label saying where it comes from: Post (X), Article (a site's blog) or Briefing (the daily newsletter).

## Change who is in the feed

Edit [`accounts.txt`](accounts.txt) on GitHub: one X handle per line. Saving the file rebuilds the page within a couple of minutes. A line that is not a valid handle is skipped and named at the foot of the page.

## Change the YouTube channels

Edit [`youtube.json`](youtube.json): one entry per channel, with its `handle` (the part after `@` in the channel's address) and, optionally, its `channel_id` (starts with `UC`). No API key is needed: each update reads the channel's Videos tab, which leaves out Shorts and gives rounded view counts and rough ages. The channel's public feed adds exact upload times and view counts for its newest entries, and a video's own page is tried for any upload time still missing (YouTube usually answers GitHub's servers there with a bot check, and the update then stops trying). Exact times are kept from then on, so once a video has passed through the feed its time stays exact; older ones show a rough "about 3 weeks ago". When the Videos tab can't be read, the feed's list is used (it needs the `channel_id`), and when both fail the list from the last update stays. `youtube.videos_per_channel` in `settings.json` changes the 20.

## Interviews, talks and who people are

[`talks.json`](talks.json) lists channels that interview AI people or belong to a lab, in the same shape as `youtube.json`. The optional `"match"` is a regular expression: only videos whose title fits it (or names a known person) are shown. They appear under Videos → Interviews, and the week's best on Today. They never count towards the followed channels' scores or topics.

[`discover.json`](discover.json) lists YouTube searches by topic. Each update runs them for this week, and Today shows the most watched videos from channels that are in none of the lists. People in [`people.json`](people.json) with a `why` and a recent `added` day appear on Today under "People to know". Every morning Claude looks for new people, sites and channels (`docs/daily-brief.md`, "Discovery").

[`people.json`](people.json) says who each person, company and channel is. `who` is the label shown under the name, `also` holds other words that mean the person in a title, and `source` and `checked` say where and when the role was read (an entry without them is ignored). `"watch": true` searches YouTube for that person in every update and keeps this week's videos that name them, are at least 5 minutes long, have 20,000 views and come from a verified channel. Saving this file only rebuilds the page.

## Change the article sources

Edit [`feeds.json`](feeds.json). Each entry has a `name`, the `url` of an RSS or Atom feed, and a `section`: `briefing` for the daily newsletter, `articles` for everything else.

Two optional keys:

- `"match"`: a regular expression (case ignored). Only entries whose title or summary fits it are kept. Used to take just the AI stories from broad sources such as Techmeme and Hacker News.
- `"digest": true`: folds a busy feed into one article per day ("9 updates, 21 Dec: …"), so a changelog does not crowd out the articles.
- `"devlog": true`: the newest entries also show on the New page's Today, under "From Claude's dev log".
- `"type": "page"` with `"links"`: for a site that has no feed. The page at `url` is read and every link on it that starts with `links` becomes an article. A link whose text holds a date ("Dec 21, 2026") gets that date; one without is dated by when it first appeared, and undated links on the page the first time it is read count as old and are not shown.

## Refresh it now

The "Update now" button at the top of the page, or Repository → Actions → Morning feed → Run workflow. An update takes about two minutes, and an open page reloads by itself when the new one is published. It also runs by itself overnight: GitHub starts it every hour from 18:17 to 23:17 UTC (02:17 to 07:17 in Kuala Lumpur), and a scheduled start does nothing when the page is less than 2 hours old. GitHub often starts scheduled jobs hours late, which is why there is more than one. When Apify's free queue holds scraper runs back, an update keeps trying for about 30 minutes, publishes the page early with a progress bar showing how many accounts are in, and then starts a follow-up update for any accounts still missing (at most 4 updates in a row). The times are the `cron` line in [`.github/workflows/morning.yml`](.github/workflows/morning.yml) (in UTC).

## The tabs

Four tabs at the top: Today, What to make, Posts and Videos. The page opens on Today. Posts and Videos are the page described above (`index.html`), and its full list of articles is linked at the end of Today. Today and What to make are the New page (`new.html`): Today groups the news into stories, as many as there are, each with its date and with sources that open in place (posts in full, articles as a short summary Claude writes), and What to make lists video ideas, writing ideas and what is working on the YouTube channels you follow. The words come from [`brief.json`](brief.json), written each morning by the same scheduled Claude task as the noise filter; the rules are in [`docs/daily-brief.md`](docs/daily-brief.md). There, a video's score compares its views with the channel's other videos that are 7 to 60 days old, so it differs from the outlier score on the original page. Pictures for articles come from the preview picture each article page names, looked up during an update and remembered in `previews.json`. To go back to the single page with Everything, Articles, Posts and Videos, set `"new_page"` to `false` in `settings.json`.

## The noise filter

X posts that add no value (personal posts, jokes, vague hype, reactions, complaints, engagement bait, plugs for the author's own business) are hidden. Claude judges each new post once, in a scheduled Claude task that runs each morning after the update, and writes its verdicts into [`verdicts.json`](verdicts.json). Pushing that file rebuilds the page without collecting again (workflow "Apply noise filter"). The rules and the steps are in [`docs/noise-filter.md`](docs/noise-filter.md). Hidden posts, with the reason, are listed under Details at the bottom of the page and in `report.json` (`filter.hidden`). A post without a verdict is shown, and to bring a hidden post back, set its `keep` to `true` in `verdicts.json`.

## The Apify token

X posts are fetched through [Apify](https://apify.com). The token is stored as a secret inside the repository environment named `APIFY_TOKEN` (Settings → Environments → APIFY_TOKEN), and the workflow's job names that environment so it can read it.

To replace the token, open that environment and update its secret. A repository secret named `APIFY_TOKEN` (Settings → Secrets and variables → Actions → Secrets tab) works as well. Never put the token in a file in this repository, and never save it as a variable: variables are printed in the run logs, which are public.

## What it costs

- GitHub Actions and Pages are free for a public repository.
- The noise filter runs as a Claude task on the owner's Claude plan: no API key and no extra bill.
- Apify bills per post returned by the scraper, around $0.14 per 1,000 on the free plan when this was set up. Four accounts come to a few cents a month, inside the free plan's monthly credit. `max_posts_per_run` caps what a single run can return.

## Settings

Optional overrides in [`settings.json`](settings.json):

| Setting | Default | What it does |
|---|---|---|
| `keep_days` | 14 | How far back the page goes |
| `x.lookback_hours` | 36 (set to 48 here) | How far back each run asks for posts |
| `x.max_posts_per_run` | 900 | Most posts one morning's collection may return (and bill), shared across the scraper runs |
| `x.handles_per_query` | 2 | Accounts per scraper run. On Apify's free plan this scraper returns at most 50 posts per run, so accounts are collected in small groups |
| `x.parallel_runs` | 1 | Scraper runs in flight at once. Keep it at 1 on the free plan: runs made at the same time came back incomplete |
| `x.include_replies` | false | Include replies, which also brings in the rest of a thread |
| `x.include_reposts` | false | Include reposts |
| `x.actor` | `clearcaption/x-tweet-scraper-complete` | The Apify scraper (the earlier kaitoeasyapi one was discontinued on 19 Dec 2026). Any actor that takes `searchTerms` and `maxItems` should work |
| `x.sources` | xquik, then clearcaption, then Scweet | Scrapers asked one after the other. Each is asked only for the accounts the ones before it could not check. Per scraper: `actor`, `budget_minutes`, and any `x` setting to override. When the `X_BEARER_TOKEN` secret exists, X's own API is asked last. |
| `feeds.max_items_per_feed` | 30 | Newest entries read from each feed |

The free plan also has an hourly fair-use limit on this scraper. A morning update makes 12 scraper runs; on 16 Dec about 50 runs in 25 minutes went through before the limit cut in. Over the limit, Apify holds runs back for about an hour. The update then stops starting more runs, the page says which accounts were not checked ("1 thing to check" at the bottom, or a notice at the top of Posts when none were), and the next update picks up what was missed. Every push to `main` that changes code runs a full update, so several pushes within an hour can reach the limit.

## When something is missing

1. Open "Details" at the foot of the page. It lists every source, what failed and why, and how many posts each account returned.
2. A red run under Actions means nothing at all could be collected. GitHub emails you when that happens.
3. To see exactly what the scraper sends, add `MF_DUMP_RAW: "1"` under the run step's `env` in the workflow for one run. It publishes `raw_sample.json` next to the page. Take it out again afterwards.
4. X scrapers on Apify break from time to time. If posts stop arriving and the page says the run failed, pick another actor on the Apify Store and put its name in `x.actor`.

Good to know:

- Anthropic publishes no feeds of its own. The three Anthropic sources, and Cursor, are community-maintained feeds and can lag.
- "New" marks what arrived since the update you last looked at. That memory lives in the browser you use.
- X's terms prohibit scraping. This setup uses Apify and no X login.
- If GitHub ever pauses the daily schedule, it emails you, and "Enable workflow" under Actions turns it back on.

## Run it on your own machine

Needs Python 3.9 or newer and nothing else.

```sh
git clone https://github.com/mahmutthedev/morning-feed && cd morning-feed
export APIFY_TOKEN="$(pbpaste)"     # with the token on the clipboard; skip this line to build without posts
python3 -m morning_feed
open site/index.html
```

Tests: `python3 -m unittest discover -s tests`

## How it is put together

| Part | Job |
|---|---|
| `morning_feed/feeds.py` | Fetch RSS and Atom feeds |
| `morning_feed/xposts.py` | Run the Apify scraper, keep only posts from listed accounts |
| `morning_feed/topics.py` | The summaries and groups from `video_topics.json` |
| `morning_feed/radar.py` | Every video of the listed channels against their usual views, and the daily search for small channels |
| `morning_feed/evidence.py` | Whether an outlier can be repeated: what similar videos got, misses included |
| `morning_feed/comments.py` | What people ask for in well-liked comments |
| `morning_feed/add_channels.py` | Adds YouTubers sent from the page |
| `morning_feed/youtube.py` | Latest videos from the channels in `youtube.json` |
| `morning_feed/discover.py` | Popular videos from unlisted channels, and names and sites that keep coming up |
| `morning_feed/talks.py` | Interviews and talks, from `talks.json` and a search for each watched person |
| `morning_feed/people.py` | Who people are, from `people.json` |
| `morning_feed/curate.py` | The noise filter: applies `verdicts.json`, lists posts that need a verdict |
| `morning_feed/repos.py` | The Repos tab: finds AI repositories, counts their stars, spots the ones blowing up |
| `morning_feed/features.py` | The Features tab: everything Anthropic, OpenAI and Grok publish in their changelogs |
| `morning_feed/store.py` | The 14-day archive |
| `morning_feed/site.py`, `template.html` | Build the page |
| `morning_feed/__main__.py` | One run, start to finish |
| `.github/workflows/morning.yml` | Schedule and publishing |
| `.github/workflows/filter.yml` | Rebuild the page when `verdicts.json` changes |
| `.github/workflows/repos.yml` | Checks the stars through the day, apart from the morning update |
| `.github/workflows/features.yml` | Reads the changelogs through the day, apart from the morning update |

The Repos tab reads `repos.json` from the branch `repo-data` when the page is opened, so it is newer than the rest of the page. "Blowing up" means at least 100 stars a day and 4 times the usual day (the median of the past four weeks), or a repository under 14 days old with at least 150 stars a day; the rules are the constants at the top of `morning_feed/repos.py`. What each repository is about is in `repo_notes.json` (see [`docs/repo-notes.md`](docs/repo-notes.md)). Star days follow Pacific time, as GitHub counts them.

The Features tab works the same way, with `features.json` on the branch `feature-data`. Where it reads and how to add a launch by hand is in [`docs/features.md`](docs/features.md).

Built output is pushed to the `gh-pages` branch as a single fresh commit each run: `index.html`, `archive.json` and `youtube.json` (both read back on the next run) and `report.json`. Design notes are in [`docs/superpowers/specs`](docs/superpowers/specs).
