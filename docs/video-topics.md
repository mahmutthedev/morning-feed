# The Topics view: rules for video_topics.json

The Topics view inside Videos is made from `video_topics.json`. Claude writes it after reading each video's transcript. Views, scores, titles and channels are filled in from the last update, so never type them.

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
