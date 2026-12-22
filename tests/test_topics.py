import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from morning_feed import newpage, topics
from morning_feed.__main__ import refilter
from tests.test_run import go, make_root

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"


def video(ref, title="A title", published="2026-12-10T00:00:00Z", **extra):
    return dict({"id": ref, "title": title, "published": published, "views": 100, "outlier": 1.5}, **extra)


def channels():
    return [{"handle": "one", "name": "One", "videos": [video(A, "Claude edits video"), video(B, "17 GitHub repos")]},
            {"handle": "two", "name": "Two", "videos": [video(C, "Something else")]}]


def entry(**extra):
    return dict({"title": "Old title", "channel": "one", "published": "2026-12-10T01:02:03Z", "length": 600, "views": 5, "score": 0.1,
                 "topics": ["edit"], "format": "Tutorial", "life": "evergreen", "look": "Screen", "summary": "A summary.",
                 "points": [[0, "Start"], [90, "Then"]]}, **extra)


def make(**videos):
    return {"version": 1, "written_at": "2026-12-22T05:00:00Z", "videos": videos, "groups": []}


class CheckTest(unittest.TestCase):
    def page(self, data):
        return topics.check(data, channels(), NOW)

    def by_id(self, data):
        return {row["id"]: row for row in self.page(data)["videos"]}

    def test_live_numbers_win_over_saved_ones(self):
        row = self.by_id(make(**{A: entry()}))[A]
        self.assertEqual((row["title"], row["views"], row["score"]), ("Claude edits video", 100, 1.5))
        self.assertEqual(row["published"], "2026-12-10T00:00:00Z")
        self.assertEqual(row["points"], [[0, "Start"], [90, "Then"]])
        self.assertFalse(row.get("guessed"))

    def test_a_rough_date_gives_way_to_the_exact_one(self):
        rows = channels()
        rows[0]["videos"][0]["approx"] = True
        row = [r for r in topics.check(make(**{A: entry()}), rows, NOW)["videos"] if r["id"] == A][0]
        self.assertEqual(row["published"], "2026-12-10T01:02:03Z")
        self.assertFalse(row.get("approx"))

    def test_new_videos_are_sorted_by_their_title(self):
        rows = self.by_id(make())
        self.assertTrue(rows[B]["guessed"])
        self.assertEqual(rows[B]["topics"], ["repos"])
        self.assertIn("edit", rows[A]["topics"])
        self.assertEqual(rows[C]["topics"], [])
        self.assertNotIn("summary", rows[C])

    def test_videos_that_left_the_channel_list_stay_for_a_while(self):
        old, older = "ddddddddddd", "eeeeeeeeeee"
        rows = self.by_id(make(**{old: entry(), older: entry(published="2026-01-01T00:00:00Z"), "fffffffffff": entry(channel="gone")}))
        self.assertEqual(rows[old]["views"], 5)
        self.assertNotIn(older, rows)
        self.assertNotIn("fffffffffff", rows)

    def test_broken_entries_never_reach_the_page(self):
        rows = self.by_id(make(**{A: entry(topics=["nope"], life="soon", points=[["x", "y"], [5, ""], [9999, "too late"]]), "bad id": entry(), C: 7}))
        self.assertTrue(rows[A]["guessed"])
        self.assertNotIn("bad id", rows)
        self.assertTrue(rows[C]["guessed"])
        rows = self.by_id(make(**{A: entry(points=[["x", "y"], [5, ""], [9999, "too late"], [7, "ok"]])}))
        self.assertEqual(rows[A]["points"], [[7, "ok"]])

    def test_groups_need_two_channels(self):
        data = make(**{A: entry(), B: entry(), C: entry(channel="two")})
        group = {"id": "g", "title": "T", "life": "now", "text": "Text", "try": "Try"}
        data["groups"] = [dict(group, videos=[A, C, "zzzzzzzzzzz"]), dict(group, id="h", videos=[A, B]), "x"]
        groups = self.page(data)["groups"]
        self.assertEqual([g["id"] for g in groups], ["g"])
        self.assertEqual(groups[0]["videos"], [A, C])

    def test_a_missing_or_broken_file_still_sorts_by_title(self):
        for data in (None, [], {"version": 2}, {"version": 1, "videos": [], "groups": {}}):
            page = self.page(data)
            self.assertEqual(len(page["videos"]), 3)
            self.assertEqual(page["groups"], [])
        self.assertIsNone(topics.check(None, [], NOW))


class WriterTest(unittest.TestCase):
    def test_pending_lists_only_unsorted_videos(self):
        self.assertEqual([row["id"] for row in topics.pending(make(**{A: entry()}), channels())], [B, C])

    def test_add_merges_and_refreshes_numbers(self):
        data = make(**{A: entry()})
        new = {k: v for k, v in entry(topics=["repos"]).items() if k not in ("title", "channel", "published", "views", "score")}
        out = topics.add(data, {"videos": {B: new}}, channels(), NOW)
        self.assertEqual(out["videos"][A]["views"], 100)
        self.assertEqual(out["videos"][B]["title"], "17 GitHub repos")
        self.assertEqual(out["videos"][B]["channel"], "one")
        self.assertEqual(out["written_at"], "2026-12-22T06:00:00Z")
        self.assertEqual(topics.problems(out, channels()), [])

    def test_add_keeps_groups_unless_new_ones_are_given(self):
        data = dict(make(), groups=[{"id": "g"}])
        self.assertEqual(topics.add(data, {"videos": {}}, channels(), NOW)["groups"], [{"id": "g"}])
        self.assertEqual(topics.add(data, {"groups": []}, channels(), NOW)["groups"], [])

    def test_problems_name_what_the_page_would_drop(self):
        data = make(**{A: entry(topics=["nope"]), B: entry(points=[[700, "late"]]), C: entry(channel="two", summary="A dash \u2014 here")})
        data["groups"] = [{"id": "g", "title": "T", "life": "now", "text": "x", "videos": [A, "zzzzzzzzzzz"]}]
        found = " ".join(topics.problems(data, channels()))
        for word in (A, B, C, "nope", "dash", "zzzzzzzzzzz"):
            self.assertIn(word, found)


class PageTest(unittest.TestCase):
    def test_both_kinds_of_build_carry_the_topics(self):
        root = make_root()
        (root / topics.FILE).write_text(json.dumps(make(**{A: entry(summary="Sorted by hand.")})), encoding="utf-8")
        with mock.patch("morning_feed.__main__.youtube.collect_videos", return_value=(channels(), {"configured": True, "ok": True, "per_channel": {}})):
            go(root)
        self.assertIn("Sorted by hand.", (root / "site" / "index.html").read_text(encoding="utf-8"))
        (root / "site" / "index.html").unlink()
        refilter(root, root / "data", root / "site", env={}, log=lambda *_: None)
        self.assertIn("Sorted by hand.", (root / "site" / "index.html").read_text(encoding="utf-8"))

    def test_the_address_of_the_topics_view_stays_on_the_feed_page(self):
        self.assertIn("topics", newpage.HEAD)

    def test_the_file_in_the_repository_is_sound(self):
        path = Path(__file__).parent.parent / topics.FILE
        self.assertEqual(topics.problems(topics.load(path), []), [])

    def test_pushing_the_file_only_rebuilds(self):
        flows = Path(__file__).parent.parent / ".github" / "workflows"
        for name in ("morning.yml", "filter.yml"):
            self.assertIn(topics.FILE, (flows / name).read_text())


if __name__ == "__main__":
    unittest.main()
