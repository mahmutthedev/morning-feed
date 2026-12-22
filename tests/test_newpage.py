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
        self.assertIn('href="new.html"', (root / "out" / "index.html").read_text(encoding="utf-8"))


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
        data["stories"] = data["stories"] * 9
        data["stories"][0] = dict(data["stories"][0], what="word " * 500)
        checked = brief.check(data, {"a:1"}, set())
        self.assertEqual(len(checked["stories"]), 5)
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


class TemplateTests(unittest.TestCase):
    def test_new_page_is_self_contained_and_locked_down(self):
        page = newpage.TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("default-src 'none'; connect-src 'self'", page)
        self.assertIn('content="noindex, nofollow"', page)
        self.assertNotIn("<script src=", page)
        self.assertNotIn("innerHTML", page)
        self.assertIn('href="./?page=original"', page)


if __name__ == "__main__":
    unittest.main()
