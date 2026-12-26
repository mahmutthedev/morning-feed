import unittest
from datetime import datetime, timezone

from morning_feed import comments
from morning_feed.youtube import YouTubeError

NOW = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)


def one(ref, text, likes, replies="2"):
    return {"payload": {"commentEntityPayload": {"properties": {"commentId": ref, "content": {"content": text}}, "toolbar": {"likeCountNotliked": likes, "replyCount": replies},
                                                 "author": {"displayName": "@somebody"}}}}


def token(name):
    return {"continuationItemRenderer": {"continuationEndpoint": {"continuationCommand": {"token": name}}}}


FIRST = {"contents": {"x": [{"itemSectionRenderer": {"sectionIdentifier": "related", "contents": [token("wrong")]}},
                            {"itemSectionRenderer": {"sectionIdentifier": "comment-item-section", "contents": [token("c1")]}}]}}


class ReadTest(unittest.TestCase):
    def test_reads_page_after_page_with_likes(self):
        pages = {"c1": {"m": [one("A", "Does this work on DaVinci Resolve?", "1.2K")], "t": [token("c2")]}, "c2": {"m": [one("B", "nice", " ")]}}
        rows = comments.read("vid", lambda url, body: pages[body["continuation"]] if "continuation" in body else FIRST, {}, 5)
        self.assertEqual([(row["id"], row["likes"]) for row in rows], [("A", 1200), ("B", 0)])
        self.assertNotIn("somebody", str(rows))

    def test_closed_comments_are_no_error(self):
        self.assertEqual(comments.read("vid", lambda url, body: {"contents": {}}, {}, 5), [])


class AskTest(unittest.TestCase):
    def test_keeps_what_people_ask_for(self):
        for text in ("Does this work on DaVinci Resolve?", "Please make a tutorial for beginners", "Can you do this with a free tool", "I wish there was a version for Android", "What about CapCut?"):
            self.assertTrue(comments.asks(text), text)

    def test_leaves_out_praise_jokes_and_adverts(self):
        for text in ("Amazing video!", "Who else is watching this at 3am?", "First?", "Check my channel https://x.y how to earn?", "Bro really said that, right?"):
            self.assertFalse(comments.asks(text), text)


class CollectTest(unittest.TestCase):
    def test_reads_new_videos_first_and_not_again_the_next_day(self):
        asked = []

        def post(url, body):
            if "videoId" in body:
                asked.append(body["videoId"])
                return FIRST
            return {"m": [one("c" + asked[-1], "Does this work on a phone?", "40"), one("d" + asked[-1], "Does this work on a phone?", "1")]}
        state = {}
        videos = [{"id": "a", "title": "A", "views": 5000}, {"id": "b", "title": "B", "views": 5000}]
        comments.collect(state, videos, post, {}, NOW, log=lambda text: None)
        comments.collect(state, videos + [{"id": "c", "title": "C", "views": 5000}], post, {}, NOW, log=lambda text: None)
        self.assertEqual(asked, ["a", "b", "c"])
        self.assertEqual({row["id"] for row in state["asked"]}, {"ca", "cb", "cc"})   # the ones hardly anybody liked are left out

    def test_stops_when_youtube_refuses(self):
        asked = []

        def post(url, body):
            asked.append(1)
            raise YouTubeError("HTTP 429")
        comments.collect({}, [{"id": str(n), "title": "", "views": 9} for n in range(50)], post, {}, NOW, log=lambda text: None)
        self.assertLess(len(asked), 10)


class DemandTest(unittest.TestCase):
    ASKED = [{"id": "c1", "video": "a", "likes": 300, "text": "x"}, {"id": "c2", "video": "b", "likes": 20, "text": "y"}, {"id": "c3", "video": "a", "likes": 9, "text": "z"}]

    def test_the_same_ask_under_several_videos_adds_up(self):
        demand = {"version": 1, "asks": [{"id": "davinci", "ask": "Does it work in DaVinci Resolve?", "topic": "edits", "make": "m", "comments": ["c1", "c2", "gone"]}], "skip": ["c3"]}
        made = [{"id": "v", "title": "Claude in DaVinci Resolve", "times": 8.0}]
        demand["asks"][0]["match"] = "davinci"
        out = comments.demand(demand, self.ASKED, made)
        self.assertEqual((out[0]["likes"], out[0]["videos"], out[0]["comment"], out[0]["made"]), (320, ["a", "b"], ["a", "c1"], ["v"]))
        self.assertEqual(comments.waiting(demand, self.ASKED), [])

    def test_a_dash_or_a_long_ask_is_a_problem(self):
        self.assertTrue(comments.problems({"version": 1, "asks": [{"id": "a", "ask": "x \u2014 y", "topic": "edits", "make": "m", "comments": ["c"]}], "skip": []}, {"edits"}))
        self.assertTrue(comments.problems({"version": 1, "asks": [{"id": "a", "ask": "x", "topic": "nope", "make": "m", "comments": ["c"]}], "skip": []}, {"edits"}))
