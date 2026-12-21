import json
import tempfile
import unittest
from pathlib import Path

from morning_feed import curate


def post(n, text="Something", **extra):
    item = {"id": "x:%d" % n, "kind": "post", "section": "posts", "handle": "someone", "name": "Some One",
            "text": text, "url": "https://x.com/someone/status/%d" % n, "published": "2026-12-18T1%d:00:00Z" % (n % 10)}
    item.update(extra)
    return item


def archive_of(*items):
    return {"version": 1, "items": {item["id"]: dict(item) for item in items}, "seen": {}}


ARTICLE = {"id": "a:1", "kind": "article", "section": "articles", "title": "A"}


class CurateTests(unittest.TestCase):
    def test_apply_marks_posts_and_leaves_articles_alone(self):
        archive = archive_of(post(1), post(2), post(3), ARTICLE)
        status = curate.apply(archive, {"x:1": {"keep": True, "why": "launch"}, "x:2": {"keep": False, "why": "joke"}})
        items = archive["items"]
        self.assertTrue(items["x:1"]["curation"]["keep"])
        self.assertEqual(items["x:2"]["curation"], {"keep": False, "why": "joke"})
        self.assertNotIn("curation", items["x:3"])
        self.assertNotIn("curation", items["a:1"])
        self.assertEqual((status["judged"], status["waiting"]), (2, 1))

    def test_apply_removes_a_verdict_that_was_taken_back(self):
        archive = archive_of(post(1, curation={"keep": False, "why": "joke"}))
        curate.apply(archive, {})
        self.assertNotIn("curation", archive["items"]["x:1"])

    def test_load_verdicts_ignores_broken_entries_and_files(self):
        folder = Path(tempfile.mkdtemp())
        path = folder / "verdicts.json"
        path.write_text(json.dumps({"posts": {"x:1": {"keep": False, "why": "joke"}, "x:2": {"keep": "no"}, "x:3": 4}}))
        self.assertEqual(curate.load_verdicts(path), {"x:1": {"keep": False, "why": "joke"}})
        path.write_text("not json")
        self.assertEqual(curate.load_verdicts(path), {})
        self.assertEqual(curate.load_verdicts(folder / "missing.json"), {})

    def test_pending_lists_unjudged_posts_newest_first_with_context(self):
        archive = archive_of(post(1, "old"), post(2, "love this", quoted={"handle": "lab", "text": "We released v2"},
                                                  card={"title": "Release notes", "url": "https://www.lab.example/v2"}),
                             post(3, "judged"), ARTICLE)
        entries = curate.pending(archive, {"x:3": {"keep": True, "why": ""}})
        self.assertEqual([e["id"] for e in entries], ["x:2", "x:1"])
        self.assertEqual(entries[0]["quoted"], "@lab: We released v2")
        self.assertEqual(entries[0]["link"], "Release notes (lab.example)")

    def test_add_merges_new_verdicts_and_drops_posts_that_left_the_archive(self):
        archive = archive_of(post(1), post(2))
        merged = curate.add(archive, {"x:1": {"keep": True, "why": "a"}, "x:9": {"keep": False, "why": "gone"}},
                            [{"id": "x:2", "keep": False, "why": "joke"}, {"id": "x:3", "keep": True}, {"keep": True}])
        self.assertEqual(merged, {"x:1": {"keep": True, "why": "a"}, "x:2": {"keep": False, "why": "joke"}})

    def test_command_line_round_trip(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "archive.json").write_text(json.dumps(archive_of(post(1, "p1"), post(2, "p2"))))
        (folder / "new.json").write_text(json.dumps([{"id": "x:1", "keep": False, "why": "joke"}]))
        verdicts = folder / "verdicts.json"
        self.assertEqual(curate._main(["add", str(folder / "archive.json"), str(verdicts), str(folder / "new.json")]), 0)
        self.assertEqual(json.loads(verdicts.read_text())["posts"], {"x:1": {"keep": False, "why": "joke"}})
        self.assertEqual(curate._main(["nonsense"]), 2)

    def test_picks_from_an_issue_body_hide_posts_and_beat_claudes_verdict(self):
        body = ("Posts I marked as noise\n\n- @someone: p1\n\n<details>\n\n```json\n"
                '[{"id":"x:1","comment":"plugging his course"},{"id":"x:2","comment":""},{"id":"a:1"},{"nope":1}]'
                "\n```\n</details>\n")
        picks = curate.read_picks(body)
        self.assertEqual(picks, [{"id": "x:1", "comment": "plugging his course"}, {"id": "x:2", "comment": ""}])
        self.assertEqual(curate.read_picks("no block here ```json\n{broken\n```"), [])
        folder = Path(tempfile.mkdtemp())
        (folder / "archive.json").write_text(json.dumps(archive_of(post(1, "p1"), post(2, "p2"))))
        (folder / "issue.md").write_text(body)
        verdicts = folder / "verdicts.json"
        verdicts.write_text(json.dumps({"posts": {"x:1": {"keep": True, "why": "launch"}}}))
        self.assertEqual(curate._main(["picks", str(folder / "archive.json"), str(verdicts), str(folder / "issue.md")]), 0)
        self.assertEqual(json.loads(verdicts.read_text())["posts"],
                         {"x:1": {"keep": False, "why": "your pick: plugging his course"}, "x:2": {"keep": False, "why": "your pick"}})

    def test_visible_and_hidden_lists(self):
        keep = post(1, "keep", curation={"keep": True, "why": ""})
        drop = post(2, "drop", curation={"keep": False, "why": "personal"})
        unjudged = post(3, "?")
        self.assertEqual([i["id"] for i in curate.shown([keep, drop, unjudged, ARTICLE])], ["x:1", "x:3", "a:1"])
        self.assertEqual(curate.hidden_summary([keep, drop, unjudged, ARTICLE]),
                         [{"handle": "someone", "text": "drop", "why": "personal", "url": "https://x.com/someone/status/2"}])


if __name__ == "__main__":
    unittest.main()
