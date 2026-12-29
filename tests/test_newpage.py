import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from morning_feed import brief, newpage
from morning_feed.__main__ import refilter
from morning_feed.site import render_page
from tests.test_run import go, make_root

NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
HOSTILE = "</script><script>alert(1)</script>"
MARKED = re.compile(r"<!--new-tab-->.*?<!--/new-tab-->", re.S)


def make_brief(ids, **overrides):
    source = [{"id": ids[0], "note": "The announcement"}]
    data = {
        "version": 1, "written_at": "2026-12-16T05:50:00Z", "covers_until": "2026-12-16T05:00:00Z",
        "stories": [{"id": "s", "headline": "A headline", "what": "What happened.", "why": "Why.", "caveat": "", "sources": source}],
        "also": [{"line": "A line", "sources": source}],
        "videos": [{"title": "A video", "angle": "An angle", "why_now": "", "risk": "", "words": ["Opus"], "sources": source}],
        "writing": [{"claim": "A claim", "angle": "An angle", "format": "Essay", "sources": source}],
    }
    data.update(overrides)
    return data


def item_ids(root):
    return sorted(json.loads((root / "site" / "archive.json").read_text())["items"])


def embedded(page):
    start = page.index('type="application/json">') + len('type="application/json">')
    return json.loads(page[start:page.index("</script>", start)])


def video(ident, days, views, title="A title"):
    return {"id": ident, "title": title, "url": "https://www.youtube.com/watch?v=" + ident, "thumb": "https://i.ytimg.com/x.jpg",
            "published": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"), "views": views}


def channel(handle, videos, **extra):
    return dict({"handle": handle, "name": handle.title(), "videos": videos}, **extra)


class OriginalPageTests(unittest.TestCase):
    def built(self, root):
        return (root / "site" / "index.html").read_text(encoding="utf-8")

    def test_original_is_the_same_once_the_switch_is_taken_out(self):
        root = make_root()
        seen = {}

        def keep(data):
            seen["page"] = render_page(data)
            return seen["page"]

        with mock.patch("morning_feed.__main__.render_page", side_effect=keep):
            go(root)
        page = self.built(root)
        self.assertNotEqual(page, seen["page"])
        self.assertEqual(MARKED.sub("", page), seen["page"])
        self.assertTrue((root / "site" / "new.html").exists())

    def test_setting_turns_it_off_completely(self):
        root = make_root()
        go(root)
        (root / "settings.json").write_text(json.dumps({"new_page": False}))
        go(root)
        self.assertNotIn("new-tab", self.built(root))
        self.assertNotIn("new.html", self.built(root))
        self.assertFalse((root / "site" / "new.html").exists())

    def test_a_failure_leaves_the_original_untouched(self):
        for broken in ("build_data", "render_new_page", "add_switch"):
            root = make_root()
            with mock.patch.object(newpage, broken, side_effect=RuntimeError("boom")):
                code, report = go(root)
            self.assertEqual(code, 0)
            self.assertNotIn("new-tab", self.built(root))
            self.assertFalse((root / "site" / "new.html").exists())

    def test_missing_or_broken_brief_still_builds_both_pages(self):
        for text in (None, "{not json", "[]", '{"version": 9}', '{"version":1,"written_at":3,"stories":"x"}'):
            root = make_root()
            if text is not None:
                (root / "brief.json").write_text(text)
            code, _ = go(root)
            self.assertEqual(code, 0)
            data = embedded((root / "site" / "new.html").read_text(encoding="utf-8"))
            self.assertIsNone(data["brief"])
            self.assertTrue(data["latest"])

    def test_refilter_writes_the_new_page_too(self):
        root = make_root()
        go(root)
        (root / "brief.json").write_text(json.dumps(make_brief(item_ids(root))))
        last = root / "last"
        last.mkdir()
        for name, target in (("archive.json", "archive.json"), ("youtube.json", "youtube.json"), ("report.json", "last_report.json")):
            (last / target).write_text((root / "site" / name).read_text())
        self.assertEqual(refilter(root, last, root / "out", env={}, log=lambda *a: None), 0)
        data = embedded((root / "out" / "new.html").read_text(encoding="utf-8"))
        self.assertEqual(data["brief"]["stories"][0]["headline"], "A headline")
        self.assertIn('href="new.html#today"', (root / "out" / "index.html").read_text(encoding="utf-8"))


class BriefTests(unittest.TestCase):
    def test_only_sources_in_the_feed_survive(self):
        data = make_brief(["a:1"])
        data["stories"].append(dict(data["stories"][0], sources=[{"id": "a:gone", "note": ""}]))
        data["videos"][0]["like"] = "v:gone"
        checked = brief.check(data, {"a:1"}, {"known"})
        self.assertEqual(len(checked["stories"]), 1)
        self.assertIsNone(checked["videos"][0]["like"])
        self.assertIsNone(brief.check(make_brief(["a:gone"]), {"a:1"}, set()))

    def test_links_in_the_brief_are_ignored_and_text_is_inert(self):
        root = make_root()
        go(root)
        data = make_brief(item_ids(root))
        data["stories"][0].update(headline=HOSTILE, url="https://evil.example/")
        (root / "brief.json").write_text(json.dumps(data))
        go(root)
        page = (root / "site" / "new.html").read_text(encoding="utf-8")
        self.assertNotIn("evil.example", page)
        self.assertNotIn(HOSTILE, page)
        self.assertEqual(embedded(page)["brief"]["stories"][0]["headline"], HOSTILE)

    def test_limits(self):
        data = make_brief(["a:1"])
        data["stories"] = data["stories"] * 40
        data["stories"][0] = dict(data["stories"][0], what="word " * 500)
        checked = brief.check(data, {"a:1"}, set())
        self.assertEqual(len(checked["stories"]), brief.LIMITS["stories"])
        self.assertGreaterEqual(brief.LIMITS["stories"], 20)   # as many stories as there are, not a fixed five
        self.assertLessEqual(len(checked["stories"][0]["what"]), 420)

    def test_writer_is_told_about_unsupported_numbers_and_quotations(self):
        items = {"a:1": {"title": "Model 5.6 costs 10% less", "summary": "It is “very good”"}}
        good = make_brief(["a:1"])
        good["stories"][0]["what"] = 'Model 5.6 costs 10% less and is "very good".'
        self.assertEqual(brief.problems(good, items, {}), [])
        bad = make_brief(["a:1"])
        bad["stories"][0]["what"] = 'It costs 45% less and is "the best ever".'
        found = " ".join(brief.problems(bad, items, {}))
        self.assertIn("45", found)
        self.assertIn("the best ever", found)

    def test_a_story_can_say_when_it_came_out_and_when_it_happened(self):
        data = make_brief(["a:1"])
        data["stories"][0].update(came_out="2026-12-15", happened="between the 1st and the 3rd")
        data["also"][0]["came_out"] = "2026-12-14T19:36:00Z"
        checked = brief.check(data, {"a:1"}, set())
        self.assertEqual(checked["stories"][0]["came_out"], "2026-12-15T00:00:00Z")
        self.assertEqual(checked["stories"][0]["happened"], "between the 1st and the 3rd")
        self.assertEqual(checked["also"][0]["came_out"], "2026-12-14T19:36:00Z")
        for wrong in ("last week", "2027-01-01"):
            data["stories"][0]["came_out"] = wrong
            self.assertIn("came_out", " ".join(brief.problems(data, {"a:1": {"title": "1st 3rd"}}, {})))

    def test_reads_belong_to_articles_in_the_brief_and_count_as_evidence(self):
        data = make_brief(["a:1"], reads={"a:1": "It sold 4,321 copies. " + "word " * 400, "a:2": "Not cited", "x:1": "A post"})
        checked = brief.check(data, {"a:1", "a:2", "x:1"}, set())
        self.assertEqual(list(checked["reads"]), ["a:1"])
        self.assertLessEqual(len(checked["reads"]["a:1"]), brief.READ_LIMIT)
        data["stories"][0]["what"] = "It sold 4,321 copies."
        items = {"a:1": {"title": "A game"}}
        found = " ".join(brief.problems(data, items, {}))
        self.assertNotIn("4,321", found)
        self.assertIn("longer than", found)
        self.assertIn("a:2 is not an article", found)
        self.assertEqual(brief.unread(make_brief(["a:1"]), items), ["a:1"])


class SourceTests(unittest.TestCase):
    def test_a_post_can_be_read_in_full_with_its_pictures(self):
        text = "First line\n\n" + "long " * 400
        row = newpage.slim({"id": "x:1", "kind": "post", "name": "Someone", "handle": "some1", "text": text, "published": "2026-12-16T05:00:00Z",
                            "url": "https://x.com/1", "media": [{"type": "photo", "url": "https://pbs.twimg.com/media/a.jpg", "video": None}, {"type": "video"}],
                            "quoted": {"handle": "other", "text": "Quoted words", "media": []}, "metrics": {"likes": 3}})
        self.assertEqual(row["text"], text)
        self.assertEqual(row["media"], [{"type": "photo", "url": "https://pbs.twimg.com/media/a.jpg"}])
        self.assertEqual(row["quoted"]["text"], "Quoted words")
        self.assertEqual(row["date"], "2026-12-16T05:00:00Z")
        self.assertNotIn("metrics", row)

    def test_an_article_shows_its_summary_and_its_own_page(self):
        item = {"id": "a:1", "kind": "article", "source": "Techmeme", "title": "T", "summary": "From the feed", "url": "https://www.techmeme.com/1",
                "original": "https://news.example/story", "image": "https://small.example/i.jpg", "published": None}
        plain = newpage.slim(item)
        self.assertEqual((plain["text"], plain["read"], plain["url"], plain["image"]),
                         ("From the feed", False, "https://news.example/story", "https://small.example/i.jpg"))
        read = newpage.slim(item, "Own words", {"image": "https://big.example/i.jpg"})
        self.assertEqual((read["text"], read["read"], read["image"]), ("Own words", True, "https://big.example/i.jpg"))

    def test_hacker_news_addresses_are_not_shown_as_a_summary(self):
        row = newpage.slim({"kind": "article", "summary": "Article URL: https://a.example/x Comments URL: https://b.example/y Points: 541 # Comments: 111"})
        self.assertEqual(row["text"], "")

    def test_pictures_are_only_looked_up_on_github(self):
        root = make_root()
        go(root)
        (root / "brief.json").write_text(json.dumps(make_brief(item_ids(root))))
        with mock.patch.object(newpage.previews, "refresh", wraps=newpage.previews.refresh) as refresh:
            go(root)
        self.assertIsNone(refresh.call_args.args[2])
        self.assertTrue((root / "site" / "previews.json").exists())


class VideoTests(unittest.TestCase):
    def test_new_videos_do_not_change_what_is_usual(self):
        old = [video("o%d" % n, 10 + n, 1000) for n in range(6)]
        rows = newpage.channel_videos([channel("a", old + [video("n%d" % n, 1, 10) for n in range(9)] + [video("hit", 2, 3000)])])
        scored = {row["id"]: row for row in newpage.score_videos(rows, NOW)}
        self.assertEqual(scored["hit"]["score"], 3.0)
        best = newpage.best_videos(list(scored.values()))
        self.assertEqual([tile["id"] for tile in best["rising"]], ["hit"])
        self.assertEqual(best["proven"], [])

    def test_no_score_without_enough_videos_or_views(self):
        rows = newpage.channel_videos([channel("a", [video("1", 10, 5), video("2", 11, None), video("3", 12, 7)])])
        self.assertTrue(all(row["score"] is None for row in newpage.score_videos(rows, NOW)))

    def test_proven_takes_two_per_channel(self):
        videos = [video("o%d" % n, 10 + n, 100) for n in range(9)] + [video("h%d" % n, 20 + n, 900) for n in range(3)]
        best = newpage.best_videos(newpage.score_videos(newpage.channel_videos([channel("a", videos)]), NOW))
        self.assertEqual(len(best["proven"]), 2)

    def test_coverage_counts_channels_and_leaves_out_ones_that_failed(self):
        rows = newpage.channel_videos([
            channel("a", [video("1", 1, 5, "Opus is here"), video("2", 2, 5, "More opus")]),
            channel("b", [video("3", 1, 5, "Other")]),
            channel("c", [video("4", 1, 5, "Opus")], error="HTTP 429"),
        ])
        self.assertEqual(newpage.coverage(["Opus"], rows), {"channels": 1, "of": 2, "words": ["Opus"]})


class DevlogTests(unittest.TestCase):
    def test_newest_dev_log_entries_show_on_today_whatever_the_brief_says(self):
        def art(ident, source, day):
            return {"id": ident, "kind": "article", "source": source, "title": ident, "url": "https://a.example/" + ident,
                    "published": "2026-12-%02dT00:00:00Z" % day}
        items = [art("a:log%d" % n, "Claude changelog", 8 + n) for n in range(8)] + [art("a:other", "OpenAI", 15)]
        data = newpage.build_data({"generated_at": "2026-12-16T06:00:00Z", "items": items}, None,
                                  devlog={"Claude changelog"})
        self.assertEqual([row["id"] for row in data["devlog"]], ["a:log7", "a:log6", "a:log5", "a:log4", "a:log3", "a:log2"])

    def test_devlog_sources_come_from_feeds_json(self):
        root = Path(tempfile.mkdtemp())
        (root / "feeds.json").write_text(json.dumps([{"name": "Log", "devlog": True}, {"name": "News"}]), encoding="utf-8")
        self.assertEqual(newpage.devlog_sources(root), {"Log"})
        self.assertEqual(newpage.devlog_sources(root / "missing"), set())


class TemplateTests(unittest.TestCase):
    def test_new_page_is_self_contained_and_locked_down(self):
        page = newpage.TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("default-src 'none'; connect-src 'self'", page)
        self.assertIn('content="noindex, nofollow"', page)
        self.assertNotIn("<script src=", page)
        self.assertNotIn("innerHTML", page)
        for tab in ("feature-data/features.json", "index.html#posts", "index.html#videos", "index.html#articles"):
            self.assertIn(tab, page)
        self.assertNotIn("page=original", page + newpage.SWITCH)
        self.assertIn("new.html#features", newpage.SWITCH)


if __name__ == "__main__":
    unittest.main()
