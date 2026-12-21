import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from morning_feed.dates import iso
from morning_feed.store import items_newest_first, load_archive, merge, save_archive

NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)


def article(item_id, published, title="Title"):
    return {"id": item_id, "kind": "article", "section": "articles", "source": "S", "title": title,
            "url": "https://a.example/" + item_id, "summary": "", "published": published}


def post(item_id, published, likes=1):
    return {"id": item_id, "kind": "post", "section": "posts", "handle": "alpha_dev", "name": "Alpha",
            "text": "t", "url": "https://x.com/alpha_dev/status/1", "published": published,
            "metrics": {"likes": likes, "reposts": 0, "replies": 0, "quotes": 0, "views": None}}


def empty():
    return load_archive(Path(tempfile.mkdtemp()) / "missing.json")


class MergeTests(unittest.TestCase):
    def test_backdated_article_from_a_known_source_is_placed_when_it_turned_up(self):
        archive = empty()
        merge(archive, [article("a:1", "2026-12-15T09:00:00Z")], NOW)
        later = NOW + timedelta(hours=12)
        merge(archive, [article("a:1", "2026-12-15T09:00:00Z"), article("a:2", "2026-12-06T09:00:00Z")], later)
        self.assertEqual(archive["items"]["a:2"]["surfaced"], iso(later))
        self.assertNotIn("surfaced", archive["items"]["a:1"])
        self.assertEqual([i["id"] for i in items_newest_first(archive)], ["a:2", "a:1"])
        merge(archive, [article("a:2", "2026-12-06T09:00:00Z")], later + timedelta(hours=1))
        self.assertEqual(archive["items"]["a:2"]["surfaced"], iso(later))

    def test_a_page_source_seen_for_the_first_time_shows_only_what_appears_later(self):
        archive = empty()
        old = dict(article("a:p1", None), source="Page", from_page=True)
        merge(archive, [old], NOW)
        self.assertEqual(archive["items"], {})
        self.assertIn("Page", archive["sources"])
        new = dict(article("a:p2", None), source="Page", from_page=True)
        merge(archive, [old, new], NOW + timedelta(hours=6))
        self.assertEqual(list(archive["items"]), ["a:p2"])
        self.assertNotIn("from_page", archive["items"]["a:p2"])

    def test_a_new_sources_older_articles_keep_their_own_dates(self):
        archive = empty()
        merge(archive, [article("a:1", "2026-12-06T09:00:00Z")], NOW)
        self.assertNotIn("surfaced", archive["items"]["a:1"])

    def test_new_items_are_added_with_first_seen(self):
        archive = empty()
        stats = merge(archive, [article("a:1", "2026-12-15T09:00:00Z")], NOW)
        self.assertEqual(stats, {"added": 1, "updated": 0, "pruned": 0})
        self.assertEqual(archive["items"]["a:1"]["first_seen"], iso(NOW))
        self.assertIn("a:1", archive["seen"])

    def test_refetched_post_updates_counts_and_keeps_first_seen(self):
        archive = empty()
        merge(archive, [post("x:1", "2026-12-15T20:00:00Z", likes=1)], NOW)
        later = NOW + timedelta(hours=24)
        stats = merge(archive, [post("x:1", "2026-12-15T20:00:00Z", likes=99)], later)
        self.assertEqual(stats, {"added": 0, "updated": 1, "pruned": 0})
        self.assertEqual(archive["items"]["x:1"]["metrics"]["likes"], 99)
        self.assertEqual(archive["items"]["x:1"]["first_seen"], iso(NOW))

    def test_items_older_than_keep_days_are_pruned(self):
        archive = empty()
        merge(archive, [article("a:1", "2026-12-15T09:00:00Z")], NOW)
        stats = merge(archive, [], NOW + timedelta(days=15))
        self.assertEqual(stats["pruned"], 1)
        self.assertEqual(archive["items"], {})

    def test_items_that_are_already_too_old_are_never_added(self):
        archive = empty()
        stats = merge(archive, [article("a:old", "2026-11-01T09:00:00Z")], NOW)
        self.assertEqual(stats, {"added": 0, "updated": 0, "pruned": 0})
        self.assertEqual(archive["items"], {})

    def test_keep_days_is_respected(self):
        archive = empty()
        merge(archive, [article("a:1", "2026-12-12T09:00:00Z")], NOW, keep_days=3)
        self.assertEqual(archive["items"], {})

    def test_undated_item_ages_from_first_seen_and_does_not_come_back(self):
        archive = empty()
        merge(archive, [article("a:undated", None)], NOW)
        self.assertIn("a:undated", archive["items"])
        merge(archive, [article("a:undated", None)], NOW + timedelta(days=15))
        self.assertNotIn("a:undated", archive["items"], "aged out")
        stats = merge(archive, [article("a:undated", None)], NOW + timedelta(days=16))
        self.assertEqual(stats["added"], 0)
        self.assertNotIn("a:undated", archive["items"], "must not reappear as new")

    def test_items_without_an_id_are_ignored(self):
        archive = empty()
        stats = merge(archive, [{"title": "no id"}, "junk"], NOW)
        self.assertEqual(stats["added"], 0)


class LoadSaveTests(unittest.TestCase):
    def test_missing_file_loads_empty(self):
        self.assertEqual(empty(), {"version": 1, "items": {}, "seen": {}, "sources": {}})

    def test_corrupt_or_wrong_shaped_file_loads_empty(self):
        folder = Path(tempfile.mkdtemp())
        for name, content in (("a.json", "{not json"), ("b.json", "[1, 2]"), ("c.json", '{"items": []}'), ("d.json", "")):
            path = folder / name
            path.write_text(content, encoding="utf-8")
            self.assertEqual(load_archive(path), {"version": 1, "items": {}, "seen": {}, "sources": {}}, name)

    def test_round_trip(self):
        path = Path(tempfile.mkdtemp()) / "nested" / "archive.json"
        archive = empty()
        merge(archive, [article("a:1", "2026-12-15T09:00:00Z", title="Ünïcode & <tags>")], NOW)
        save_archive(path, archive)
        self.assertEqual(load_archive(path), archive)


class OrderTests(unittest.TestCase):
    def test_newest_first_using_first_seen_when_undated(self):
        archive = empty()
        merge(archive, [
            article("a:old", "2026-12-14T09:00:00Z"),
            article("a:undated", None),
            post("x:new", "2026-12-15T23:00:00Z"),
        ], NOW)
        self.assertEqual([i["id"] for i in items_newest_first(archive)], ["a:undated", "x:new", "a:old"])


if __name__ == "__main__":
    unittest.main()
