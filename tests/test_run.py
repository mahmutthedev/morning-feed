import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from morning_feed.__main__ import refilter, run
from morning_feed.feeds import FeedError
from morning_feed.xposts import RunRows

FIXTURES = Path(__file__).parent / "fixtures"
RAW = json.loads((FIXTURES / "apify_items.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
TOKEN = "SECRET-TOKEN-VALUE"
FEEDS = [
    {"name": "Example Lab", "url": "https://lab.example/rss.xml", "section": "articles"},
    {"name": "Example Blog", "url": "https://blog.example/atom/", "section": "briefing"},
]


def make_root(accounts="alpha_dev\nbeta_lab\n"):
    root = Path(tempfile.mkdtemp())
    (root / "accounts.txt").write_text(accounts, encoding="utf-8")
    (root / "feeds.json").write_text(json.dumps(FEEDS), encoding="utf-8")
    return root


def good_fetch(url, timeout=20.0):
    name = "rss.xml" if "lab.example" in url else "atom.xml"
    return (FIXTURES / name).read_bytes()


def bad_fetch(url, timeout=20.0):
    raise FeedError("HTTP 503")


def held_rows():
    rows = RunRows([])
    rows.info = {"status_message": "", "log_tail": [
        "2026-12-18T22:06:30.000Z [RunSummary] status=FREE_QUEUE_BUSY_SKIP real=0 mock=0 capped=0 unrec_pages=0"]}
    return rows


def good_actor(actor, actor_input, token, max_items):
    return RAW


def bad_actor(actor, actor_input, token, max_items):
    raise RuntimeError("scraper exploded while using " + token)


def go(root, env=None, fetch=good_fetch, actor=good_actor, now=NOW):
    code = run(root, root / "data", root / "site", now=now,
               env={"APIFY_TOKEN": TOKEN} if env is None else env,
               fetch=fetch, run_actor=actor, log=lambda *a: None)
    report_path = root / "site" / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
    return code, report


class RunTests(unittest.TestCase):
    def test_normal_run_writes_everything(self):
        root = make_root()
        code, report = go(root)
        self.assertEqual(code, 0)
        for name in ("site/index.html", "site/archive.json", "site/report.json", "site/.nojekyll",
                     "data/archive.json"):
            self.assertTrue((root / name).exists(), name)
        self.assertEqual([f["name"] for f in report["feeds"]], ["Example Lab", "Example Blog"])
        self.assertTrue(all(f["ok"] for f in report["feeds"]))
        self.assertEqual(report["x"]["per_account"], {"alpha_dev": 1, "beta_lab": 2})
        self.assertEqual(report["archive"]["added"], 8)   # 3 + 2 articles, 3 posts
        self.assertEqual(report["archive"]["total"], 8)
        self.assertEqual(report["generated_at"], "2026-12-16T06:00:00Z")
        html = (root / "site" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Placeholder post two", html)
        self.assertIn("Model \\u0026 tools update", html)
        self.assertEqual(
            (root / "site" / "archive.json").read_text(encoding="utf-8"),
            (root / "data" / "archive.json").read_text(encoding="utf-8"),
        )

    def test_noise_filter_hides_posts_from_the_page_and_lists_them_in_the_report(self):
        root = make_root()
        code, report = go(root)
        posts = [i for i in json.loads((root / "data" / "archive.json").read_text())["items"].values() if i["kind"] == "post"]
        target = next(p for p in posts if "Placeholder post two" in p["text"])
        (root / "verdicts.json").write_text(json.dumps({"posts": {target["id"]: {"keep": False, "why": "joke"}}}))
        code, report = go(root)
        self.assertEqual(code, 0)
        html = (root / "site" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("Placeholder post two", html.split('"report"')[0])
        self.assertEqual([h["why"] for h in report["filter"]["hidden"]], ["joke"])
        self.assertEqual(report["filter"]["waiting"], 2)
        self.assertEqual(report["archive"]["total"], 8)

    def test_refilter_rebuilds_the_page_from_the_last_update_without_collecting(self):
        root = make_root()
        go(root)
        last = root / "last"
        last.mkdir()
        for name in ("archive.json", "youtube.json"):
            (last / name).write_text((root / "site" / name).read_text())
        (last / "last_report.json").write_text((root / "site" / "report.json").read_text())
        archive = json.loads((last / "archive.json").read_text())
        target = next(i for i in archive["items"].values() if "Placeholder post two" in i.get("text", ""))
        (root / "verdicts.json").write_text(json.dumps({"posts": {target["id"]: {"keep": False, "why": "joke"}}}))
        code = refilter(root, last, root / "out", env={}, log=lambda *a: None)
        self.assertEqual(code, 0)
        report = json.loads((root / "out" / "report.json").read_text())
        self.assertEqual(report["generated_at"], "2026-12-16T06:00:00Z")
        self.assertEqual(len(report["filter"]["hidden"]), 1)
        self.assertEqual(report["feeds"][0]["name"], "Example Lab")
        html = (root / "out" / "index.html").read_text()
        self.assertNotIn("Placeholder post two", html.split('"report"')[0])
        self.assertIn("Model \\u0026 tools update", html)

    def test_page_links_to_the_update_button_when_run_on_github(self):
        root = make_root()
        go(root, env={"APIFY_TOKEN": TOKEN, "GITHUB_REPOSITORY": "someone/morning-feed"})
        html = (root / "site" / "index.html").read_text(encoding="utf-8")
        self.assertIn('"update_url":"https://github.com/someone/morning-feed/actions/workflows/morning.yml"', html)

    def test_no_update_link_outside_github_or_with_an_odd_repository_name(self):
        for env in ({"APIFY_TOKEN": TOKEN}, {"APIFY_TOKEN": TOKEN, "GITHUB_REPOSITORY": "bad name/<x>"}):
            root = make_root()
            go(root, env=env)
            html = (root / "site" / "index.html").read_text(encoding="utf-8")
            self.assertIn('"update_url":null', html)

    def test_accounts_missed_last_time_are_checked_first(self):
        root = make_root(accounts="alpha_dev\nbeta_lab\ngamma\ndelta\n")
        (root / "data").mkdir()
        (root / "data" / "last_report.json").write_text(
            json.dumps({"x": {"not_checked": ["gamma", "delta"]}}), encoding="utf-8")
        queries = []
        def actor(name, actor_input, token, max_items):
            queries.extend(actor_input["searchTerms"])
            return RAW
        code, report = go(root, actor=actor)
        self.assertEqual(code, 0)
        self.assertTrue(queries[0].startswith("(from:gamma OR from:delta) "), queries[0])
        self.assertEqual(report["accounts"], ["alpha_dev", "beta_lab", "gamma", "delta"])

    def test_a_missing_or_broken_last_report_keeps_the_usual_order(self):
        root = make_root(accounts="alpha_dev\nbeta_lab\ngamma\ndelta\n")
        (root / "data").mkdir()
        (root / "data" / "last_report.json").write_text("not json", encoding="utf-8")
        queries = []
        def actor(name, actor_input, token, max_items):
            queries.extend(actor_input["searchTerms"])
            return RAW
        go(root, actor=actor)
        self.assertTrue(queries[0].startswith("(from:alpha_dev OR from:beta_lab) "), queries[0])

    def test_while_apify_holds_runs_back_the_page_is_published_with_what_is_in(self):
        root = make_root(accounts="alpha_dev\nbeta_lab\ngamma\ndelta\n")
        snapshots = root / "snapshots"
        script = root / "publish.sh"
        script.write_text('mkdir -p "%s" && cp "$1/report.json" "%s/$(date +%%s%%N).json"\n' % (snapshots, snapshots), encoding="utf-8")
        answers = [RAW, held_rows(), RAW]
        def actor(name, actor_input, token, max_items):
            return answers.pop(0) if answers else RAW
        code, report = go(root, env={"APIFY_TOKEN": TOKEN, "MF_PUBLISH_SCRIPT": str(script)}, actor=actor)
        self.assertEqual(code, 0)
        early = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(snapshots.iterdir())]
        self.assertEqual(len(early), 1)
        self.assertTrue(early[0]["x"]["in_progress"])
        self.assertEqual(early[0]["x"]["not_checked"], ["gamma", "delta"])
        self.assertIn("next_try_at", early[0]["x"])
        self.assertNotIn("in_progress", report["x"])
        self.assertNotIn("not_checked", report["x"])
        self.assertIn("published_at", report)

    def test_one_failing_feed_is_reported_and_the_run_still_succeeds(self):
        def fetch(url, timeout=20.0):
            if "lab.example" in url:
                raise FeedError("HTTP 403")
            return good_fetch(url)

        code, report = go(make_root(), fetch=fetch)
        self.assertEqual(code, 0)
        lab = [f for f in report["feeds"] if f["name"] == "Example Lab"][0]
        self.assertFalse(lab["ok"])
        self.assertIn("403", lab["error"])

    def test_without_a_token_the_page_is_built_without_posts(self):
        root = make_root()
        code, report = go(root, env={})
        self.assertEqual(code, 0)
        self.assertFalse(report["x"]["configured"])
        self.assertEqual(report["archive"]["total"], 5)
        self.assertTrue((root / "site" / "index.html").exists())

    def test_raw_rows_are_written_only_when_asked_and_never_reach_the_report(self):
        root = make_root()
        go(root)
        self.assertFalse((root / "site" / "raw_sample.json").exists())
        code, report = go(root, env={"APIFY_TOKEN": TOKEN, "MF_DUMP_RAW": "1"})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((root / "site" / "raw_sample.json").read_text(encoding="utf-8")), RAW)
        self.assertNotIn("raw_rows", report["x"])
        self.assertNotIn("raw_rows", (root / "site" / "index.html").read_text(encoding="utf-8"))

    def test_token_saved_as_a_variable_is_explained(self):
        code, report = go(make_root(), env={"TOKEN_SAVED_AS_VARIABLE": "true"})
        self.assertEqual(code, 0)
        self.assertFalse(report["x"]["configured"])
        self.assertIn("repository secret named APIFY_TOKEN", report["x"]["error"])

    def test_everything_failing_returns_1_but_still_writes_the_page(self):
        root = make_root()
        code, report = go(root, fetch=bad_fetch, actor=bad_actor)
        self.assertEqual(code, 1)
        self.assertTrue((root / "site" / "index.html").exists())
        self.assertFalse(report["x"]["ok"])

    def test_feeds_failing_with_no_token_configured_also_returns_1(self):
        code, _ = go(make_root(), env={}, fetch=bad_fetch)
        self.assertEqual(code, 1)

    def test_second_run_adds_nothing_and_keeps_first_seen(self):
        root = make_root()
        go(root)
        code, report = go(root, now=NOW + timedelta(hours=1))
        self.assertEqual(code, 0)
        self.assertEqual(report["archive"]["added"], 0)
        self.assertEqual(report["archive"]["total"], 8)
        archive = json.loads((root / "data" / "archive.json").read_text(encoding="utf-8"))
        self.assertEqual({i["first_seen"] for i in archive["items"].values()}, {"2026-12-16T06:00:00Z"})

    def test_token_is_not_written_anywhere(self):
        root = make_root()
        go(root, actor=bad_actor)
        for path in list((root / "site").iterdir()) + list((root / "data").iterdir()):
            self.assertNotIn(TOKEN, path.read_text(encoding="utf-8"), path.name)

    def test_rejected_account_lines_reach_the_report(self):
        code, report = go(make_root(accounts="alpha_dev\ntheo.v3\n"))
        self.assertEqual(code, 0)
        self.assertEqual(report["rejected_accounts"], ["theo.v3"])
        self.assertEqual(report["accounts"], ["alpha_dev"])

    def test_corrupt_archive_starts_fresh(self):
        root = make_root()
        (root / "data").mkdir()
        (root / "data" / "archive.json").write_text("{broken", encoding="utf-8")
        code, report = go(root)
        self.assertEqual(code, 0)
        self.assertEqual(report["archive"]["total"], 8)


if __name__ == "__main__":
    unittest.main()


class VideoRunTests(unittest.TestCase):
    def test_videos_are_collected_kept_and_published(self):
        from tests.test_youtube import renderer_page

        root = make_root()
        (root / "youtube.json").write_text(json.dumps(["@nicksaraev"]), encoding="utf-8")

        def fetch_youtube(url, timeout=20.0):
            if "/@" in url:
                return renderer_page(25)
            from morning_feed.youtube import YouTubeError
            raise YouTubeError("feed not used here")

        code = run(root, root / "data", root / "site", now=NOW, env={"APIFY_TOKEN": TOKEN},
                   fetch=good_fetch, run_actor=good_actor, fetch_youtube=fetch_youtube, log=lambda *a: None)
        self.assertEqual(code, 0)
        report = json.loads((root / "site" / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["youtube"]["per_channel"], {"nicksaraev": 20})
        saved = json.loads((root / "site" / "youtube.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved["channels"][0]["videos"]), 20)
        self.assertTrue((root / "data" / "youtube.json").exists())
        page = (root / "site" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Video number 19", page)

        # Next update: YouTube can't be reached, last update's list stays.
        def down(url, timeout=20.0):
            from morning_feed.youtube import YouTubeError
            raise YouTubeError("HTTP 429")

        run(root, root / "data", root / "site", now=NOW, env={"APIFY_TOKEN": TOKEN},
            fetch=good_fetch, run_actor=good_actor, fetch_youtube=down, log=lambda *a: None)
        saved = json.loads((root / "site" / "youtube.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved["channels"][0]["videos"]), 20)
        self.assertEqual(saved["channels"][0]["source"], "last update")

    def test_no_youtube_file_means_no_videos(self):
        root = make_root()
        code, report = go(root)
        self.assertEqual(code, 0)
        self.assertFalse(report["youtube"]["configured"])


class XApiRunTest(unittest.TestCase):
    def test_with_an_x_api_token_posts_come_from_x_and_ids_are_kept_for_next_time(self):
        from unittest import mock
        from morning_feed import xapi
        from tests.test_xapi import INCLUDES, POST
        calls = []

        def http(url, token):
            calls.append(url)
            if "/users/by" in url:
                return {"data": [{"id": "1", "username": "alpha_dev"}, {"id": "2", "username": "beta_lab"}]}
            if "/users/1/tweets" in url:
                return {"data": [POST], "includes": INCLUDES, "meta": {"newest_id": "1001"}}
            return {"meta": {}}
        root = make_root()
        with mock.patch.object(xapi, "http_get", http):
            code, report = go(root, env={"X_BEARER_TOKEN": "X-SECRET"}, actor=bad_actor,
                              now=datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(code, 0)
        self.assertEqual(report["x"]["source"], "x_api")
        self.assertEqual(report["x"]["per_account"]["alpha_dev"], 1)
        self.assertEqual(report["x"]["user_ids"]["beta_lab"], "2")
        self.assertNotIn("X-SECRET", (root / "site" / "report.json").read_text(encoding="utf-8"))
        self.assertNotIn("X-SECRET", (root / "site" / "index.html").read_text(encoding="utf-8"))
