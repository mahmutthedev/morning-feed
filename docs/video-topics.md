# The Opportunities view: rules for patterns.json, radar.json and video_topics.json

Opportunities, inside Videos (`index.html#topics`), answers one question: which video is worth making now? Two levels:

1. **Value**: what a video fundamentally gives the viewer. A fixed list, `VALUES` in `morning_feed/radar.py`: transformation, opportunity, new power, shortcut, blueprint, insider access, clarity, verdict, warning, staying current, fun, proof.
2. **Topic**: a title anybody can make again, with the changing part in brackets, such as "[AI model] makes insane 3D animations and motion graphics". These are the `patterns` in `patterns.json`.

`morning_feed/radar.py` does the counting, once a day, in its own workflow (`radar.yml`, no X posts, no page build). It reads every video of the channels in `youtube.json`, and searches YouTube for small channels (under 100,000 subscribers) with a recent video at 10 times their usual views or more. "Usual" is the median of the 30 uploads nearest in time, without the video itself and without videos under a week old. Results go to the branch `video-data`, which the page reads when it is opened.

## Every day: file the new videos

    git fetch origin video-data && git show FETCH_HEAD:state.json > /tmp/radar/state.json
    python3 -m morning_feed.radar pending /tmp/radar     # not filed yet, with "guess": the topic whose words fit the title
    python3 -m morning_feed.radar check /tmp/radar       # must say "ready" before committing

In `patterns.json`, `videos` says which topic each video belongs to (`"-"` = none worth repeating). Judge by what makes somebody click, not by which tool is named. Go through all small channel finds. When several finds fit no topic, or one topic hides two different ideas, make a new topic:

- `title`: how a creator would say it, at most 80 characters, changing parts in `[brackets]`.
- `value`: one id from `VALUES`. `gives`: what the viewer walks away with, one sentence, at most 160 characters.
- `make`: one concrete way to make it that isn't a copy, at most 220 characters.
- `match`: a regular expression for titles nobody filed yet. The first topic that fits wins, so narrow ones come first.
- `search`: one to four phrases people would type to find such a video. The daily search uses them.

`skip_channels` holds channels that don't count (companies, other subjects), with the reason. Plain words, no dashes as punctuation, nothing private: the file is public. Pushing only `patterns.json` just sorts again; it takes a minute.

## Every day: keep the search sharp

The search uses, in this order: the `search` phrases of all topics, the phrases in `radar.json`, the `names` there plus what people type after them, and the titles of the finds of the last 14 days. `searches` in `state.json` counts what each phrase brought in. Take out a phrase in `radar.json` that found nothing in 10 runs. Add the name of a tool or model on the day it comes out, and phrases for a style that shows up in several finds. Check `status`: when `complete` is false or `searches` is far below `planned`, look at the run's log.

## Adding a YouTuber

The box on the page opens a GitHub issue "Add YouTuber: …". `add-youtuber.yml` accepts it only from the repository's owner, checks the channel, adds it to `youtube.json`, reads its videos and answers. Editing `youtube.json` by hand works as well.

# What is in a video: rules for video_topics.json

The summaries, the timed moments and "The same video by several of your YouTubers" come from `video_topics.json`. Claude writes it after reading each video's transcript. Views, titles and channels are filled in from the last update, so never type them.

The file is public. It holds our own words only: no transcript text, no copied sentences, nothing private.

## Each video

- `topics`: one to three ids from `TOPICS` in `morning_feed/topics.py`, the main one first.
- `format`: one of `FORMATS` in the same file.
- `life`: `now` (tied to a launch or that week's news), `season` (useful until the tools change) or `evergreen`.
- `look`: what is on screen, in a few words.
- `summary`: one or two short sentences, at most 260 characters. Say what the viewer gets, and say so when a sponsor supplied the material or a claim is only a guess.
- `points`: up to eight `[second, text]` moments worth jumping to, normally three or four. The second must be where that part starts in the transcript.
- `length` in seconds and `published` (exact upload time) when they are known.

Plain words, full sentences, no dashes as punctuation. Refer to creators by name or as "they".

## Groups

A group is one idea that at least two channels made a video about. Join an existing group before starting a new one. `text` says how each channel did it differently (at most 420 characters). `try` is one angle still worth making (at most 260). Leave numbers out: the page works out scores and dates. Drop a group when its news is long over.

## Updating

    python3 -m morning_feed.topics pending youtube.json          # what still has to be read
    python3 -m morning_feed.topics add youtube.json new.json     # {"videos": {id: {…}}, "groups": [the full list]}
    python3 -m morning_feed.topics check youtube.json            # must say "ready"

`youtube.json` here is the published one from the `gh-pages` branch. Leave `groups` out of `new.json` to keep the groups as they are. If a transcript can't be read, leave the video out: the page then places it by its title and says so.
Pushing only `video_topics.json` rebuilds the page and collects nothing.
