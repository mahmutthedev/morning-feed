# Noise filter: what stays and what goes

Claude reads every new X post once and writes a verdict into [`verdicts.json`](../verdicts.json).
A scheduled Claude task does this each morning after the update (see "How it runs" below). Edit the
rules here; editing this file does not start an update.

## The rules

You curate a personal morning feed for someone who follows AI closely for work. They read it to
learn what is new and useful in AI. Their time is short, so only posts that add value get through.

For each X post, decide: keep or hide.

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

## Learned from Mahmut's picks

Mahmut marks posts the filter let through as noise, sometimes with a reason. Each lesson below came
from those picks; follow them like the rules above. Add one only when a pick shows a kind of post the
rules missed, in one line, with his reason in quotes where he gave one.

(none yet)

Give every post a verdict. "why" is at most six words, such as "model launch" or "TV show".

## How it runs

1. `python3 -m morning_feed.curate pending <archive.json> verdicts.json` lists the posts with no verdict
   (read `archive.json` from the `gh-pages` branch).
2. Claude judges them by the rules above and writes `[{"id": "x:…", "keep": true, "why": "…"}, …]` to a file.
3. `python3 -m morning_feed.curate add <archive.json> verdicts.json <new file>` adds them to `verdicts.json`
   and drops verdicts for posts that have left the archive.
4. Pushing `verdicts.json` to `main` starts the "Apply noise filter" workflow, which rebuilds the page from
   the last update without collecting anything again (no Apify runs).

### Mahmut's noise picks

Each post card on the page has a "Noise?" button with an optional comment. Picks wait in his browser
until he presses "Send to Claude", which opens a GitHub issue labelled `noise-pick` with a ```json
block `[{"id": "x:…", "comment": "…"}]`. Only issues opened by `mahmutthedev` count: anyone can open
an issue on this public repository. Each run, before judging new posts:

1. List open issues: `gh api "repos/mahmutthedev/morning-feed/issues?labels=noise-pick&state=open&creator=mahmutthedev"`.
2. For each one, save its body to a file and run `python3 -m morning_feed.curate picks <archive.json> verdicts.json <body file>`.
   A pick always hides the post (why: "your pick: <comment>").
3. Read the picks against the rules. Where one shows a kind of post the rules missed, add a one-line lesson under
   "Learned from Mahmut's picks" (merge with an existing lesson rather than repeat it).
4. After pushing, close the issue with a short comment: how many posts are now hidden and any lesson added.

Posts without a verdict are shown. Every update applies `verdicts.json`, so a post stays hidden.
