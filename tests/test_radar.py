import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from morning_feed import radar, talks
from morning_feed.dates import iso
from morning_feed.youtube import YouTubeError

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)


def vid(n):
    return "vid%08d" % n


def video(n, views, days, title="Claude video"):
    return {"id": vid(n), "title": title, "views": views, "published": iso(NOW - timedelta(days=days))}


def card(n, views, days, title, handle=None):
    row = {"videoId": vid(n), "title": {"runs": [{"text": title}]}, "publishedTimeText": {"simpleText": "%d days ago" % days},
           "viewCountText": {"simpleText": "%s views" % format(views, ",")}, "lengthText": {"simpleText": "12:00"}}
    if handle:
        row["ownerText"] = {"runs": [{"text": handle, "navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@" + handle}}}]}
    return {"videoRenderer": row}


def more(token):
    return {"continuationItemRenderer": {"continuationEndpoint": {"continuationCommand": {"token": token}}}}


CHIP = {"chipViewModel": {"text": "Oldest", "tapCommand": {"continuationCommand": {"token": "oldest"}}}}


def html(data):
    return ('<script>{"INNERTUBE_CLIENT_VERSION":"2.1"}</script><script>var ytInitialData = %s;</script>' % json.dumps(data)).encode()


def channel_page(cards, subscribers="4.1K subscribers"):
    return html({"header": {"x": subscribers}, "metadata": {"channelMetadataRenderer": {"title": "Small One"}}, "contents": cards})


HIT = [card(1, 90000, 10, "Claude makes 3D films", "small")] + [card(n, 1000, 10 + n, "Claude video %d" % n) for n in range(2, 12)]


class UsualTest(unittest.TestCase):
    def test_a_video_is_measured_against_its_neighbours_not_itself(self):
        rows = radar.rate([video(0, 5000, 10)] + [video(n, 1000, 10 + n) for n in range(1, 8)], NOW)
        self.assertEqual((rows[0]["usual"], rows[0]["times"]), (1000, 5.0))

    def test_videos_of_the_last_days_do_not_lower_what_is_usual(self):
        rows = radar.rate([video(n, 10, 1) for n in range(6)] + [video(n, 1000, 20) for n in range(6, 13)], NOW)
        self.assertEqual(rows[0]["usual"], 1000)

    def test_old_videos_are_measured_against_the_channel_of_that_time(self):
        rows = radar.rate([video(n, 100000, 10 + n) for n in range(40)] + [video(n, 100, 100 + n) for n in range(40, 80)], NOW)
        self.assertEqual(rows[79]["usual"], 100)

    def test_too_few_videos_give_no_multiple(self):
        self.assertNotIn("times", radar.rate([video(n, 100, 20) for n in range(4)], NOW)[0])


class AllVideosTest(unittest.TestCase):
    def test_follows_every_page(self):
        asked = []

        def post(url, body):
            asked.append(body["continuation"])
            return {"onResponseReceivedActions": [card(3, 5, 30, "Third")] + ([more("b")] if len(asked) == 1 else [card(4, 5, 40, "Fourth")])}
        found = radar.all_videos("x", lambda url: channel_page([card(1, 5, 1, "First"), more("a"), CHIP]), post, NOW)
        self.assertEqual([row["title"] for row in found["videos"]], ["First", "Third", "Fourth"])
        self.assertEqual((asked, found["complete"]), (["a", "b"], True))

    def test_a_failed_page_keeps_what_was_known(self):
        def post(url, body):
            raise YouTubeError("HTTP 500")
        old = [{"handle": "x", "videos": [video(1, 5, 9), video(9, 5, 400)]}]
        found = radar.read_channels([{"handle": "x"}], old, lambda url: channel_page([card(1, 7, 1, "First"), more("a")]), post, NOW, log=lambda text: None)
        self.assertEqual([row["id"] for row in found[0]["videos"]], [vid(1), vid(9)])
        self.assertEqual(found[0]["videos"][0]["published"], iso(NOW - timedelta(days=9)))   # the first rough date stays

    def test_a_channel_that_does_not_load_keeps_its_videos(self):
        def fetch(url):
            raise YouTubeError("HTTP 404")
        old = [{"handle": "x", "videos": [video(1, 5, 9)]}]
        self.assertEqual(radar.read_channels([{"handle": "x"}], old, fetch, None, NOW, log=lambda text: None), old)


class SearchTest(unittest.TestCase):
    def look(self, page, queries=(("claude 3d", "topic"),), state=None, results=None):
        opened = []

        def fetch(url):
            if "results?" in url:
                return html({"contents": results or [card(1, 90000, 10, "Claude makes 3D films", "small"), card(50, 90000, 3, "Claude news", "listed")]})
            opened.append(url)
            return page
        state = {} if state is None else state
        status = radar.search(state, list(queries), {"listed"}, fetch, NOW, log=lambda text: None)
        return state, status, opened

    def test_finds_the_small_channel_with_ten_times_its_usual(self):
        state, status, opened = self.look(channel_page(HIT))
        self.assertEqual([(row["id"], row["times"], row["usual"], row["subscribers"], row["phrases"]) for row in state["breakouts"]],
                         [(vid(1), 90.0, 1000, 4100, ["claude 3d"])])
        self.assertEqual((status["new"], state["searches"]["claude 3d"]), (1, {"runs": 1, "found": 1}))
        self.assertEqual(len(opened), 1)   # a listed channel is not opened

    def test_big_channels_and_smaller_jumps_are_left_out(self):
        self.assertEqual(self.look(channel_page(HIT, "240K subscribers"))[0]["breakouts"], [])
        weak = [card(1, 9000, 10, "Claude makes 3D films", "small")] + HIT[1:]
        self.assertEqual(self.look(channel_page(weak))[0]["breakouts"], [])

    def test_other_subjects_are_left_out(self):
        other = [card(1, 90000, 10, "My cat plays piano", "small")] + HIT[1:]
        self.assertEqual(self.look(channel_page(other))[0]["breakouts"], [])

    def test_a_big_channel_is_not_opened_again_the_next_day(self):
        state, _, _ = self.look(channel_page(HIT, "240K subscribers"))
        self.assertEqual(self.look(channel_page(HIT), state=state)[2], [])

    def test_stops_when_youtube_refuses(self):
        asked = []

        def fetch(url):
            asked.append(url)
            raise YouTubeError("HTTP 429")
        status = radar.search({}, [("q%d" % n, "") for n in range(40)], set(), fetch, NOW, log=lambda text: None)
        self.assertFalse(status["complete"])
        self.assertLess(len(asked), 10)

    def test_now_and_then_an_unreadable_page_does_not_end_the_search(self):
        asked = []

        def fetch(url):
            asked.append(url)
            if len(asked) % 4 == 0:
                raise YouTubeError("the search results could not be read")
            return html({"contents": []})
        status = radar.search({}, [("q%d" % n, "") for n in range(20)], set(), fetch, NOW, log=lambda text: None)
        self.assertEqual((status["searches"], status["complete"]), (20, True))

    def test_reads_results_that_come_as_an_escaped_string(self):
        body = json.dumps({"contents": [card(1, 90000, 10, "It's Claude", "small")]}).replace("\\", "\\\\").replace("'", "\\x27").replace("{", "\\x7b")
        rows = talks.parse_search(("<script>var ytInitialData = '%s';</script>" % body).encode(), NOW)
        self.assertEqual(rows[0]["title"], "It's Claude")

    def test_the_plan_has_topics_names_suggestions_and_lookalikes_once(self):
        patterns = {"patterns": [{"title": "T", "search": ["claude 3d"]}]}
        settings = {"names": ["Codex"], "searches": [{"why": "w", "phrases": ["Claude 3D", "ai ads"]}]}
        lately = [{"title": "I Made A Pixar Film With Claude (Free Prompts)", "found": iso(NOW)}]
        rows = radar.plan(patterns, settings, lately, lambda url: b'["codex",["codex","codex tutorial","codexity 2016","music video"]]', NOW)
        self.assertEqual([phrase for phrase, _ in rows], ["claude 3d", "ai ads", "Codex", "codex tutorial", "Pixar Film Claude"])


class CompareTest(unittest.TestCase):
    """Similar videos by other creators, whatever they got."""
    HIT = {"id": vid(1), "title": "Claude makes 3D films in Blender", "views": 90000, "usual": 1000, "times": 90.0, "published": iso(NOW - timedelta(days=10)), "handle": "small"}

    def look(self, state, results, page, fetch=None):
        opened = []

        def load(url):
            if "results?" in url:
                return html({"contents": results})
            opened.append(url.split("@")[1].split("/")[0])
            return page
        radar.compare(state, [dict(self.HIT)], set(), fetch or load, lambda url, body: {}, NOW, log=lambda text: None)
        return opened

    def test_opens_channels_with_a_similar_video_even_when_hardly_anyone_watched(self):
        state = {}
        opened = self.look(state, [card(20, 90, 30, "How Claude Makes 3D Films in Blender", "flop"), card(21, 900000, 30, "Claude news today", "other")],
                           channel_page([card(20, 90, 30, "How Claude Makes 3D Films in Blender")] + [card(n, 1000, 30 + n, "Claude video %d" % n) for n in range(22, 32)]))
        self.assertIn("flop", opened)
        self.assertNotIn("other", opened)
        rows = radar.videos_of("flop", state["channels"]["flop"])
        self.assertEqual((rows[0]["title"], rows[0]["times"], rows[0]["handle"]), ("How Claude Makes 3D Films in Blender", 0.09, "flop"))
        self.assertEqual(state["channels"]["flop"]["via"], [vid(20)])

    def test_the_same_outlier_is_not_looked_up_again_the_next_day(self):
        state = {}
        self.look(state, [], channel_page(HIT))
        self.assertEqual(self.look(state, [], channel_page(HIT)), [])

    def test_a_refusal_ends_it_and_leaves_the_rest_for_the_next_run(self):
        state = {}

        def refuse(url):
            raise YouTubeError("HTTP 429")
        self.look(state, [], None, refuse)
        self.assertEqual(state["checked"], {})

    def test_older_videos_of_a_channel_stay_when_only_the_first_page_is_read(self):
        state = {"channels": {}}
        radar.remember(state["channels"], "a", {"name": "A", "subscribers": 5, "videos": [video(n, 1000, n) for n in range(10, 30)]}, NOW)
        radar.remember(state["channels"], "a", {"name": "A", "subscribers": 5, "videos": [video(n, 1000, n) for n in range(5, 15)]}, NOW)
        self.assertEqual([row["id"] for row in radar.videos_of("a", state["channels"]["a"])], [vid(n) for n in range(5, 30)])


class OrderTest(unittest.TestCase):
    def test_the_followed_youtubers_outliers_are_compared_first(self):
        mine = [{"handle": "mine", "videos": [dict(video(1, 4000, 20), times=4.0, usual=1000), dict(video(2, 100, 20), times=0.1, usual=1000)]}]
        small = [dict(video(3, 90000, 5), times=90.0, usual=1000, handle="small", found=iso(NOW))]
        self.assertEqual([row["id"] for row in radar.outliers_of({}, mine, small, NOW)], [vid(1), vid(3)])


class JoinTest(unittest.TestCase):
    PATTERNS = {"version": 1, "patterns": [{"id": "p", "title": "AI makes 3D films", "value": "power", "gives": "g", "make": "m", "search": ["s"]}],
                "videos": {vid(1): "p", vid(2): "p", vid(3): "-"}}

    def page(self):
        channel = {"handle": "x", "name": "X", "videos": [dict(video(1, 5000, 20), usual=1000, times=5.0), video(4, 5, 5)]}
        small = [dict(video(n, 90000, 10), usual=1000, times=90.0, handle="s", channel="S", subscribers=4100, found=iso(NOW)) for n in (2, 3)]
        return radar.join(self.PATTERNS, [channel], small, {}, NOW)

    def test_a_topic_carries_its_numbers(self):
        row = self.page()["patterns"][0]
        self.assertEqual([row[key] for key in ("count", "channels", "small", "of", "beat", "best")], [2, 2, 1, 1, 1, 90.0])

    def test_skipped_finds_stay_off_the_page_and_unfiled_videos_stay_on(self):
        self.assertEqual({row["id"] for row in self.page()["videos"]}, {vid(1), vid(2), vid(4)})

    def test_skipped_channels_stay_off_the_page(self):
        patterns = dict(self.PATTERNS, skip_channels={"S": "a company"})
        self.PATTERNS, kept = patterns, self.PATTERNS
        self.addCleanup(setattr, self, "PATTERNS", kept)
        self.assertEqual({row["id"] for row in self.page()["videos"]}, {vid(1), vid(4)})

    def test_pending_lists_small_channels_first(self):
        rows = radar.pending({}, [{"handle": "x", "videos": [video(1, 5, 5)]}], [dict(video(2, 5, 5), handle="s")], NOW)
        self.assertEqual([row["id"] for row in rows], [vid(2), vid(1)])

    def test_a_video_nobody_filed_goes_under_the_first_topic_whose_words_fit(self):
        patterns = {"version": 1, "patterns": [dict(self.PATTERNS["patterns"][0], match=r"\b3d\b"), dict(self.PATTERNS["patterns"][0], id="q", match="film")],
                    "videos": {vid(3): "-"}}
        channel = {"handle": "x", "name": "X", "videos": [dict(video(n, 5000, 20), title=title) for n, title in ((1, "A 3D film"), (2, "A film"), (3, "3D again"), (4, "Cooking"))]}
        rows = {row["id"]: row.get("pattern") for row in radar.join(patterns, [channel], [], {}, NOW)["videos"]}
        self.assertEqual(rows, {vid(1): "p", vid(2): "q", vid(3): None, vid(4): None})

    def test_pending_leaves_out_old_videos_that_did_not_stand_out(self):
        channel = {"handle": "x", "videos": [dict(video(1, 5, 400), times=0.8), dict(video(2, 5, 400), times=2.5), dict(video(3, 5, 10), times=0.4)]}
        self.assertEqual({row["id"] for row in radar.pending({}, [channel], [], NOW)}, {vid(2), vid(3)})

    def test_a_topic_that_wins_on_several_channels_beats_one_big_hit_and_old_wins(self):
        def rows(times, handles, days):
            return [dict(video(n, 1, days), times=times, handle=handle) for n, handle in enumerate(handles)]
        many, one, old = radar._strength(rows(12, "abcd", 10), NOW), radar._strength(rows(900, "a", 10), NOW), radar._strength(rows(12, "abcd", 150), NOW)
        self.assertGreater(many, one)
        self.assertGreater(many, old)
        self.assertEqual(radar._strength(rows(1.5, "abcd", 10), NOW), 0)

    def test_outliers_carry_their_evidence_and_topics_what_people_ask_for(self):
        hit = dict(video(1, 90000, 10, "Claude makes 3D films in Blender"), usual=1000, times=90.0, handle="small", channel="Small", subscribers=10)
        channels = {}
        for n in range(5):
            radar.remember(channels, "o%d" % n, {"name": "Other %d" % n, "subscribers": 5, "videos": [video(100 + n, 400, 20, "Claude makes 3D films in Blender")] + [video(200 + n * 10 + k, 1000, 21, "Something else %d" % k) for k in range(8)]}, NOW)
        asked = [{"id": "c", "video": vid(1), "likes": 70, "text": "t", "at": iso(NOW)}]
        demand = {"version": 1, "asks": [{"id": "a", "ask": "Does it work in Maya?", "topic": "p", "make": "m", "comments": ["c"]}], "skip": []}
        page = radar.join(self.PATTERNS, [], [hit], {}, NOW, {"channels": channels, "asked": asked, "checked": {vid(1): iso(NOW)}}, demand)
        row = page["videos"][0]
        self.assertEqual((row["check"]["others"]["n"], row["check"]["others"]["beat"], row["check"]["verdict"]), (5, 0, "oneoff"))
        self.assertNotIn("rows", row["check"]["others"])   # the examples stay in the working data
        unchecked = radar.join(self.PATTERNS, [], [hit], {}, NOW, {"channels": channels, "asked": asked}, demand)
        self.assertNotIn("check", unchecked["videos"][0])   # nobody looked for similar videos yet
        self.assertEqual((page["asks"][0]["topic"], page["asks"][0]["likes"]), ("p", 70))

    def test_the_page_gets_what_a_topic_is_about_and_a_long_text_is_a_problem(self):
        patterns = json.loads(json.dumps(self.PATTERNS))
        patterns["patterns"][0]["about"] = "What these videos usually show."
        page = radar.join(patterns, [{"handle": "x", "name": "X", "videos": [video(1, 10, 9)]}], [], {}, NOW)
        self.assertEqual(page["patterns"][0]["about"], "What these videos usually show.")
        patterns["patterns"][0]["about"] = "x" * 300
        self.assertTrue(any("about" in line for line in radar.problems(patterns)))
        del patterns["patterns"][0]["about"]
        self.assertTrue(any("about" in line for line in radar.problems(patterns)))

    def test_a_broken_match_is_a_problem(self):
        pattern = dict(self.PATTERNS["patterns"][0], match="(3d")
        self.assertTrue(any("match" in line for line in radar.problems(dict(self.PATTERNS, patterns=[pattern]))))


class FilesTest(unittest.TestCase):
    def test_the_files_in_the_repository_are_ready(self):
        self.assertEqual(radar.problems(radar.load(ROOT / radar.PATTERNS)), [])
        self.assertGreater(len(radar.load(ROOT / radar.SETTINGS)["names"]), 5)


if __name__ == "__main__":
    unittest.main()
