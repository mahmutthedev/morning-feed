import unittest
from datetime import datetime, timedelta, timezone

from morning_feed import evidence
from morning_feed.dates import iso

NOW = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)


def row(ref, title, times, handle, days=20):
    return {"id": ref, "title": title, "times": times, "views": int(times * 1000), "usual": 1000, "handle": handle, "published": iso(NOW - timedelta(days=days))}


NOISE = [row("n%d" % n, "%s number %d" % (word, n), 1.0, "noise%d" % n) for n, word in enumerate(["cooking pasta", "garden tools", "claude news", "ai jobs", "free course"] * 8)]


class ClosenessTest(unittest.TestCase):
    def setUp(self):
        self.titles = evidence.Titles([one["title"] for one in NOISE] + ["Kling 4.5 Is INSANE: Best AI Anime Fights", "How to Make Anime Fights With Kling 4.5 (Free)", "Claude News Today"])

    def test_the_same_idea_in_other_words_is_close(self):
        self.assertGreater(self.titles.closeness("Kling 4.5 Is INSANE: Best AI Anime Fights", "How to Make Anime Fights With Kling 4.5 (Free)"), evidence.CLOSE)

    def test_sharing_only_common_words_is_not(self):
        self.assertLess(self.titles.closeness("Claude Is INSANE for AI Anime", "Claude Is INSANE for Free AI News"), evidence.CLOSE)


class CheckTest(unittest.TestCase):
    HIT = row("hit", "Kling 4.5 Anime Fights Are Insane", 40, "maker")

    def check(self, others=(), own=()):
        channels = {}
        for one in [self.HIT] + list(others) + list(own) + NOISE:
            channels.setdefault(one["handle"], []).append(one)
        return evidence.check([self.HIT], channels, lambda ref, title: None, set(), NOW)["hit"]

    def test_counts_the_misses_of_others_too(self):
        out = self.check([row("o%d" % n, "Kling 4.5 Anime Fights part %d" % n, times, "o%d" % n) for n, times in enumerate((12, 4, 3, 0.5, 0.3))])
        self.assertEqual((out["others"]["n"], out["others"]["beat"], out["others"]["big"]), (5, 3, 3))
        self.assertEqual(out["verdict"], "others")

    def test_the_creators_own_earlier_videos_are_counted_apart(self):
        out = self.check(own=[row("m%d" % n, "Anime Fights With Kling 4.5 number %d" % n, times, "maker", 40 + n) for n, times in enumerate((3, 2, 1.8))])
        self.assertEqual((out["own"]["n"], out["own"]["beat"], out["others"]["n"]), (3, 3, 0))
        self.assertEqual(out["verdict"], "own")

    def test_later_videos_of_the_creator_are_not_called_earlier(self):
        out = self.check(own=[row("m1", "Anime Fights With Kling 4.5", 3, "maker", 40), row("m2", "Anime Fights With Kling 4.5 again", 3, "maker", 10)])
        self.assertEqual((out["own"]["n"], out["own"]["before"]), (2, 1))

    def test_one_channel_counts_once_among_the_others(self):
        out = self.check([row("o%d" % n, "Kling 4.5 Anime Fights part %d" % n, 9, "same") for n in range(5)])
        self.assertEqual(out["others"]["channels"], 1)
        self.assertEqual(out["verdict"], "early")

    def test_a_hit_that_nobody_could_repeat_is_a_one_off(self):
        out = self.check([row("o%d" % n, "Kling 4.5 Anime Fights part %d" % n, 0.4, "o%d" % n) for n in range(6)])
        self.assertEqual(out["verdict"], "oneoff")

    def test_one_creator_with_a_similar_hit_does_not_make_it_work_for_others(self):
        out = self.check([row("o%d" % n, "Kling 4.5 Anime Fights part %d" % n, 9 if n in (0, 1) else 0.8, "o%d" % n) for n in range(5)])
        self.assertNotEqual(out["verdict"], "others")   # two channels out of five is not yet a pattern

    def test_little_to_compare_with_is_said(self):
        self.assertEqual(self.check()["verdict"], "early")

    def test_the_newest_misses_are_left_out_because_they_still_collect_views(self):
        self.assertEqual(self.check([row("o1", "Kling 4.5 Anime Fights", 0.1, "o1", 1)])["others"]["n"], 0)


class RateTest(unittest.TestCase):
    def test_a_topic_is_compared_with_an_ordinary_video_and_leaves_out_what_the_search_picked(self):
        channels = {"c%d" % n: [row("a%d" % n, "anime", 5 if n < 6 else 0.5, "c%d" % n), row("b%d" % n, "other", 5 if n == 0 else 0.8, "c%d" % n),
                                row("p%d" % n, "anime picked", 90, "c%d" % n)] for n in range(12)}
        out = evidence.rates(channels, lambda ref, title: "anime" if "anime" in title else None, {"p%d" % n for n in range(12)}, NOW)
        self.assertEqual((out["topics"]["anime"]["n"], out["topics"]["anime"]["big"]), (12, 6))
        self.assertEqual(out["all"]["n"], 24)
