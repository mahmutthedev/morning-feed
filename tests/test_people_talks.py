import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from morning_feed import brief, discover, newpage, people, talks
from morning_feed.config import ConfigError, load_config, parse_channels
from morning_feed.youtube import YouTubeError
from tests.test_newpage import make_brief

NOW = datetime(2026, 12, 25, 6, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parent.parent
BORIS = {"name": "Boris Cherny", "who": "Created Claude Code", "x": ["bcherny"], "youtube": [], "also": ["Claude Code's creator"], "watch": True}


def result(ref="vtI-k9Zt_LI", title="Boris Cherny on agents", ago="1d ago", views="172,849 views", length="14:20", verified=True, owner="A Show"):
    return {"videoRenderer": {
        "videoId": ref, "title": {"runs": [{"text": title}]}, "publishedTimeText": {"simpleText": ago},
        "lengthText": {"simpleText": length}, "viewCountText": {"simpleText": views},
        "ownerText": {"runs": [{"text": owner, "navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@ashow"}}}]},
        "ownerBadges": [{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_VERIFIED"}}] if verified else []}}


def page(*rows):
    return ("<script>var ytInitialData = %s;</script>" % json.dumps({"contents": list(rows)})).encode()


def row(ref, title="A talk", days=1, views=100, channel="Show", **extra):
    return dict({"id": ref, "title": title, "channel": channel, "handle": channel.lower(), "views": views, "people": [],
                 "published": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"), "url": "https://www.youtube.com/watch?v=" + ref}, **extra)


class PeopleTests(unittest.TestCase):
    def test_the_real_file_is_ready_and_labels_every_account_and_channel(self):
        data = json.loads((ROOT / "people.json").read_text(encoding="utf-8"))
        self.assertEqual(people.problems(data), [])
        labels, config = people.labels(people.load(ROOT / "people.json")), load_config(ROOT)
        self.assertEqual([h for h in config.accounts if h.lower() not in labels["x"]], [])
        self.assertEqual([c["handle"] for c in config.channels if c["handle"].lower() not in labels["youtube"]], [])
        self.assertTrue(config.talks)

    def test_a_label_without_a_source_or_day_is_not_used(self):
        self.assertTrue(people.problems([dict(BORIS, checked="2026-12-25")]))
        self.assertTrue(people.problems([dict(BORIS, source="https://a.example/")]))

    def test_missing_or_broken_file_means_no_labels(self):
        self.assertEqual(people.load(ROOT / "nothing.json"), [])

    def test_names_are_whole_words_and_other_words_for_a_person_count(self):
        found = people.mentioned("Claude Code\u2019s Creator Just Revealed How He ACTUALLY Uses It", [BORIS])
        self.assertEqual([one["name"] for one in found], ["Boris Cherny"])
        self.assertEqual(people.mentioned("Boris Chernyshev", [BORIS]), [])

    def test_gossip_is_no_interview(self):
        self.assertTrue(talks.GOSSIP.search("Inside the CEO's $30M Doomsday Bunker"))
        self.assertFalse(talks.GOSSIP.search("Claude Code's Creator Just Revealed How He ACTUALLY Uses It"))

    def test_companies_are_not_explained_and_guests_missing_from_the_title_are(self):
        self.assertEqual(people.mentioned("Boris Cherny", [dict(BORIS, org=True)]), [])
        guest = dict(BORIS, videos=["Ghu6Od2nCuA"])
        self.assertEqual(people.mentioned("Podcast #507", [guest], video="Ghu6Od2nCuA")[0]["name"], "Boris Cherny")
        self.assertEqual(people.mentioned("Boris Cherny", [dict(BORIS, youtube=["boris"])], channel="Boris"), [])


class SearchTests(unittest.TestCase):
    def search(self, *rows, previous=None):
        return talks.search_people([BORIS], lambda url, timeout: page(*rows), NOW, previous)

    def test_a_guest_appearance_is_found_with_its_channel_and_rough_day(self):
        found, status = self.search(result())
        self.assertEqual((found[0]["channel"], found[0]["handle"], found[0]["views"], found[0]["length"]), ("A Show", "ashow", 172849, 860))
        self.assertEqual(found[0]["published"], "2026-12-24T06:00:00Z")
        self.assertEqual(status, {"searched": 1, "found": 1, "errors": []})

    def test_copies_clips_shorts_and_other_people_are_left_out(self):
        found, _ = self.search(result(verified=False), result(owner="Lex Clips"), result(length="0:58"), result(views="39 views"),
                               result(title="Somebody else"), result(ago=""))
        self.assertEqual(found, [])

    def test_earlier_finds_stay_two_weeks_and_keep_their_first_date(self):
        old = row("vtI-k9Zt_LI", days=3)
        found, _ = self.search(result(), previous=[old, row("aaaaaaaaaaa", days=20)])
        self.assertEqual([(v["id"], v["published"]) for v in found], [("vtI-k9Zt_LI", old["published"])])

    def test_it_stops_asking_when_youtube_refuses(self):
        asked = []

        def refuse(url, timeout):
            asked.append(url)
            raise YouTubeError("HTTP 429")

        crowd = [dict(BORIS, name="Person %d" % n) for n in range(8)]
        found, status = talks.search_people(crowd, refuse, NOW, [row("aaaaaaaaaaa")])
        self.assertEqual((len(asked), len(status["errors"]), len(found)), (3, 3, 1))


class ShownTests(unittest.TestCase):
    def test_match_keeps_ai_videos_and_known_people_and_followed_videos_are_not_repeated(self):
        channel = {"handle": "Show", "name": "The Show", "videos": [
            row("aaaaaaaaaaa", "How AI agents work"), row("bbbbbbbbbbb", "Ancient Rome"), row("ccccccccccc", "Boris Cherny at home"),
            row("ddddddddddd", "AI, already in the followed list"), row("eeeeeeeeeee", "Old AI talk", days=30)]}
        out = talks.shown([channel], [row("ddddddddddd", "AI")], [{"handle": "show", "match": r"\bAI\b"}], [BORIS], {"ddddddddddd"}, NOW)
        self.assertEqual(sorted(v["id"] for v in out), ["aaaaaaaaaaa", "ccccccccccc"])
        self.assertEqual([p["name"] for v in out for p in v["people"]], ["Boris Cherny"])

    def test_best_puts_known_people_first_and_spreads_channels(self):
        rows = [row("a", views=900), row("b", views=800), row("c", views=700), row("d", views=10, channel="Other", people=[{"name": "x"}]),
                row("e", views=9999, days=9)]
        self.assertEqual([v["id"] for v in talks.best(rows, NOW)], ["d", "a", "b"])

    def test_match_must_be_a_regular_expression(self):
        self.assertEqual(parse_channels([{"handle": "show", "match": "AI"}])[0]["match"], "AI")
        with self.assertRaises(ConfigError):
            parse_channels([{"handle": "show", "match": "("}], "talks.json")


class DiscoverTests(unittest.TestCase):
    def test_a_topic_search_keeps_what_many_people_watch_whoever_made_it(self):
        rows = [result("aaaaaaaaaaa", "Claude 3D Builds explained", verified=False), result("bbbbbbbbbbb", "Few views", views="900 views"),
                result("ccccccccccc", "क्लॉड कोड सीखें हिंदी में"), result("ddddddddddd", "Too short", length="0:59"),
                result("eeeeeeeeeee", "Same talk", owner="Lex Clips")]
        found, status = discover.search_topics(["Claude"], lambda url, timeout: page(*rows), NOW)
        self.assertEqual([video["id"] for video in found], ["aaaaaaaaaaa"])
        self.assertEqual(status, {"searched": 1, "found": 1, "errors": []})

    def test_a_refusal_keeps_the_last_finds_and_stops_asking(self):
        calls = []

        def refuse(url, timeout):
            calls.append(url)
            raise YouTubeError("HTTP 429")
        found, status = discover.search_topics(list("abcdef"), refuse, NOW, [row("aaaaaaaaaaa"), row("bbbbbbbbbbb", days=30)])
        self.assertEqual(([video["id"] for video in found], len(calls), len(status["errors"])), (["aaaaaaaaaaa"], 3, 3))

    def test_popular_leaves_out_channels_he_has_and_takes_one_per_channel(self):
        rows = [row("aaaaaaaaaaa", views=5), row("bbbbbbbbbbb", views=9), row("ccccccccccc", channel="Mine", views=99), row("ddddddddddd", channel="Other", views=50)]
        found = discover.popular(rows, [BORIS], {"ddddddddddd"}, {"mine"}, NOW)
        self.assertEqual([video["id"] for video in found], ["bbbbbbbbbbb"])

    def test_popular_takes_turns_between_the_searches(self):
        rows = [row("aaaaaaaaaaa", channel="A", views=9, search="news"), row("bbbbbbbbbbb", channel="B", views=8, search="news"), row("ccccccccccc", channel="C", views=1, search="editing")]
        self.assertEqual([video["id"][0] for video in discover.popular(rows, [], set(), set(), NOW)], ["a", "c", "b"])

    def test_candidates_are_names_two_accounts_mention_and_sites_nobody_follows(self):
        archive = {"items": {"1": {"kind": "post", "handle": "sama", "text": "with @newperson and @bcherny"},
                             "2": {"kind": "post", "handle": "gdb", "text": "thanks", "quoted": {"handle": "NewPerson", "text": ""}},
                             "3": {"kind": "article", "title": "A", "url": "https://www.new.site/a"}, "4": {"kind": "article", "title": "B", "url": "https://new.site/b"}}}
        found = discover.candidates(archive, {"popular": [row("aaaaaaaaaaa")]}, [BORIS], ["sama", "gdb"], {"old.site"}, set())
        self.assertEqual(found["x"], ["@newperson, named by gdb, sama"])
        self.assertTrue(found["sites"][0].startswith("new.site: 2 articles"))
        self.assertEqual(len(found["youtube"]), 1)

    def test_new_people_leave_today_after_three_days(self):
        rows = [dict(BORIS, why="W.", link="https://a.b", added=day) for day in ("2026-12-25", "2026-12-20")]
        self.assertEqual(len(people.newest(rows, NOW)), 1)

    def test_the_real_searches_load(self):
        self.assertGreater(len(discover.load(ROOT / discover.FILE)), 5)


class BriefTests(unittest.TestCase):
    FIND = {"title": "Boris Cherny's 12 habits", "url": "https://x.com/bcherny/status/1", "from": "X", "why": "Why.", "came_out": "2026-12-10"}

    def test_a_video_can_be_the_source_of_a_story(self):
        data = make_brief(["v:vtI-k9Zt_LI"])
        self.assertEqual(brief.check(data, set(), {"vtI-k9Zt_LI"})["stories"][0]["sources"][0]["id"], "v:vtI-k9Zt_LI")
        self.assertIsNone(brief.check(data, set(), set()))

    def test_finds_need_an_https_link_a_day_and_must_be_new(self):
        items = {"a:1": {"title": "t", "url": "https://known.example/a"}}
        good = make_brief(["a:1"], finds=[self.FIND])
        self.assertEqual(len(brief.check(good, set(items), set())["finds"]), 1)
        self.assertEqual(brief.problems(good, items, {}), [])
        for change in ({"url": "javascript:alert(1)"}, {"url": "https://known.example/a/"}, {"came_out": None}, {"why": ""}):
            self.assertTrue(brief.problems(make_brief(["a:1"], finds=[dict(self.FIND, **change)]), items, {}), change)

    def test_today_gets_new_uploads_talks_and_who_people_are(self):
        followed = {"handle": "nateherk", "name": "Nate Herk", "videos": [row("vtI-k9Zt_LI", "Claude Code's Creator Just Revealed", days=1), row("aaaaaaaaaaa", days=5)]}
        post = {"id": "x:1", "kind": "post", "handle": "bcherny", "name": "Boris Cherny", "text": "hi", "published": "2026-12-24T00:00:00Z"}
        data = newpage.build_data({"generated_at": "2026-12-25T06:00:00Z", "items": [post], "videos": [followed], "talks": [row("bbbbbbbbbbb")],
                                   "known_people": [BORIS], "people": people.labels([BORIS])},
                                  make_brief(["x:1"], stories=[{"id": "s", "headline": "Boris Cherny shares 12 habits", "what": "W.", "why": "", "sources": [{"id": "x:1"}, {"id": "v:bbbbbbbbbbb"}]}]))
        self.assertEqual([v["id"] for v in data["fresh"]], ["vtI-k9Zt_LI"])
        self.assertEqual(data["fresh"][0]["people"][0]["who"], "Created Claude Code")
        self.assertEqual([v["id"] for v in data["talks"]], ["bbbbbbbbbbb"])
        self.assertEqual(data["cited"]["x:1"]["who"], "Created Claude Code")
        self.assertEqual(data["cited"]["v:bbbbbbbbbbb"]["kind"], "video")
        self.assertEqual(data["brief"]["stories"][0]["people"][0]["name"], "Boris Cherny")
