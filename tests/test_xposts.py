import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from morning_feed.xposts import ApifyError, build_queries, collect_posts, normalise_post, run_actor

RAW = json.loads((Path(__file__).parent / "fixtures" / "apify_items.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
SINCE = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
SETTINGS = {
    "x": {
        "actor": "someone/some-actor",
        "lookback_hours": 36,
        "max_posts_per_run": 300,
        "handles_per_query": 10,
        "include_replies": False,
        "include_reposts": False,
        "extra_input": {},
    }
}


class FakeRun:
    """Stands in for run_actor: returns queued results and records calls."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, actor, actor_input, token, max_items):
        self.calls.append({"actor": actor, "input": actor_input, "token": token, "max_items": max_items})
        result = self.results.pop(0) if self.results else []
        if isinstance(result, Exception):
            raise result
        return result


class BuildQueriesTests(unittest.TestCase):
    def test_one_precise_query(self):
        self.assertEqual(
            build_queries(["theo", "OpenAI"], SINCE),
            ["(from:theo OR from:OpenAI) since:2026-12-14_18:00:00_UTC -filter:replies"],
        )

    def test_date_only_style(self):
        self.assertEqual(
            build_queries(["theo"], SINCE, precise=False),
            ["(from:theo) since:2026-12-14 -filter:replies"],
        )

    def test_batches_by_per_query(self):
        queries = build_queries(["a", "b", "c", "d", "e"], SINCE, per_query=2)
        self.assertEqual(len(queries), 3)
        self.assertTrue(queries[0].startswith("(from:a OR from:b) "))
        self.assertTrue(queries[2].startswith("(from:e) "))

    def test_reply_filter_only_when_replies_are_excluded(self):
        self.assertNotIn("filter:replies", build_queries(["a"], SINCE, include_replies=True)[0])

    def test_repost_operator_only_when_reposts_are_included(self):
        self.assertNotIn("nativeretweets", build_queries(["a"], SINCE)[0])
        self.assertTrue(build_queries(["a"], SINCE, include_reposts=True)[0].endswith(" include:nativeretweets"))


class NormaliseTests(unittest.TestCase):
    def test_maps_the_actor_shape(self):
        post = normalise_post(RAW[0])
        self.assertEqual(post["id"], "x:1001")
        self.assertEqual(post["kind"], "post")
        self.assertEqual(post["section"], "posts")
        self.assertEqual(post["handle"], "alpha_dev")
        self.assertEqual(post["name"], "Alpha Dev")
        self.assertTrue(post["verified"])
        self.assertEqual(post["avatar"], "https://pbs.twimg.com/profile_images/1/a_x96.jpg")
        self.assertEqual(post["url"], "https://x.com/alpha_dev/status/1001")
        self.assertEqual(post["published"], "2026-12-16T01:00:00Z")
        self.assertEqual(post["text"], "Placeholder post one & a link https://t.co/aaa")
        self.assertEqual(
            post["metrics"], {"likes": 120, "reposts": 14, "replies": 3, "quotes": 2, "views": 9000}
        )
        self.assertEqual(post["media"], [{"type": "photo", "url": "https://pbs.twimg.com/media/one.jpg"}])
        self.assertEqual(
            post["links"],
            [{"short": "https://t.co/aaa", "url": "https://example.com/article", "display": "example.com/article"}],
        )
        self.assertEqual(
            post["quoted"],
            {
                "handle": "gamma",
                "name": "Gamma",
                "text": "Quoted placeholder text",
                "url": "https://x.com/gamma/status/900",
            },
        )
        self.assertFalse(post["is_reply"])
        self.assertFalse(post["is_repost"])

    def test_tolerates_alternative_keys(self):
        post = normalise_post(RAW[7])
        self.assertEqual(post["id"], "x:1008")
        self.assertEqual(post["handle"], "beta_lab")
        self.assertEqual(post["text"], "Alternative shape placeholder")
        self.assertEqual(post["url"], "https://x.com/beta_lab/status/1008")
        self.assertEqual(post["published"], "2026-12-16T03:30:00Z")
        self.assertEqual(post["metrics"]["likes"], 7)
        self.assertEqual(post["metrics"]["reposts"], 1)
        self.assertIsNone(post["metrics"]["views"])
        self.assertEqual(post["avatar"], "https://pbs.twimg.com/profile_images/2/b_x96.jpg")
        self.assertEqual(post["media"], [])
        self.assertIsNone(post["quoted"])

    def test_reply_and_repost_flags(self):
        self.assertTrue(normalise_post(RAW[3])["is_reply"])
        self.assertTrue(normalise_post(RAW[6])["is_repost"])

    def test_unreadable_rows_return_none(self):
        self.assertIsNone(normalise_post(RAW[5]), "promo row")
        self.assertIsNone(normalise_post({}))
        self.assertIsNone(normalise_post("not a dict"))
        self.assertIsNone(normalise_post({"id": "1", "text": "no author", "createdAt": "2026-12-16T00:00:00Z"}))
        self.assertIsNone(normalise_post({"id": "1", "text": "no date", "author": {"userName": "a"}}))
        self.assertIsNone(
            normalise_post({"id": "1", "text": "bad handle", "createdAt": "2026-12-16T00:00:00Z",
                            "author": {"userName": "not a handle!"}})
        )

    def test_non_http_urls_are_not_kept(self):
        raw = dict(RAW[1], entities={"urls": [{"url": "https://t.co/x", "expanded_url": "javascript:alert(1)"}]},
                   media=["javascript:alert(1)"])
        post = normalise_post(raw)
        self.assertEqual(post["links"], [])
        self.assertEqual(post["media"], [])


class CollectTests(unittest.TestCase):
    def test_keeps_only_listed_recent_original_posts(self):
        run = FakeRun(RAW)
        posts, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run)
        self.assertEqual({p["id"] for p in posts}, {"x:1001", "x:1002", "x:1008"})
        self.assertTrue(status["configured"])
        self.assertTrue(status["ok"])
        self.assertIsNone(status["error"])
        self.assertEqual(status["fetched"], 8)
        self.assertEqual(status["kept"], 3)
        self.assertEqual(
            status["dropped"],
            {"not_on_list": 1, "reply": 1, "repost": 1, "too_old": 1, "unreadable": 1},
        )
        self.assertEqual(status["per_account"], {"alpha_dev": 1, "beta_lab": 2})
        self.assertEqual(status["since"], "2026-12-14T18:00:00Z")

    def test_status_describes_the_rows_by_field_name_only(self):
        _, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=FakeRun(RAW))
        shape = status["row_shape"]
        self.assertIn("createdAt", shape["fields"])
        self.assertIn("userName", shape["author"])
        self.assertIn("urls", shape["entities"])
        self.assertNotIn("Placeholder", json.dumps(shape), "values must not leak into the report")
        self.assertNotIn("alpha_dev", json.dumps(shape))

    def test_actor_input_shape(self):
        run = FakeRun(RAW)
        settings = {"x": dict(SETTINGS["x"], extra_input={"lang": "en"})}
        collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run)
        call = run.calls[0]
        self.assertEqual(call["actor"], "someone/some-actor")
        self.assertEqual(call["max_items"], 300)
        self.assertEqual(call["token"], "tok")
        self.assertEqual(
            call["input"],
            {
                "searchTerms": ["(from:alpha_dev OR from:beta_lab) since:2026-12-14_18:00:00_UTC -filter:replies"],
                "maxItems": 300,
                "queryType": "Latest",
                "lang": "en",
            },
        )

    def test_cap_is_shared_between_queries(self):
        run = FakeRun(RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run)
        self.assertEqual(len(run.calls[0]["input"]["searchTerms"]), 3)
        self.assertEqual(run.calls[0]["input"]["maxItems"], 100)
        self.assertEqual(run.calls[0]["max_items"], 300)

    def test_replies_and_reposts_can_be_included(self):
        settings = {"x": dict(SETTINGS["x"], include_replies=True, include_reposts=True)}
        posts, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=FakeRun(RAW))
        self.assertEqual({p["id"] for p in posts}, {"x:1001", "x:1002", "x:1004", "x:1007", "x:1008"})
        self.assertEqual(status["dropped"]["reply"], 0)
        self.assertEqual(status["dropped"]["repost"], 0)

    def test_without_token_nothing_is_called(self):
        run = FakeRun(RAW)
        posts, status = collect_posts(["alpha_dev"], SETTINGS, NOW, None, run=run)
        self.assertEqual(posts, [])
        self.assertFalse(status["configured"])
        self.assertFalse(status["ok"])
        self.assertIn("APIFY_TOKEN", status["error"])
        self.assertEqual(run.calls, [])

    def test_without_accounts_nothing_is_called(self):
        run = FakeRun(RAW)
        posts, status = collect_posts([], SETTINGS, NOW, "tok", run=run)
        self.assertEqual(posts, [])
        self.assertFalse(status["configured"])
        self.assertIn("accounts.txt", status["error"])
        self.assertEqual(run.calls, [])

    def test_actor_failure_is_reported(self):
        posts, status = collect_posts(["alpha_dev"], SETTINGS, NOW, "tok", run=FakeRun(ApifyError("run ended as FAILED")))
        self.assertEqual(posts, [])
        self.assertTrue(status["configured"])
        self.assertFalse(status["ok"])
        self.assertIn("FAILED", status["error"])

    def test_token_never_appears_in_the_status(self):
        boom = RuntimeError("request with SECRET-TOKEN-VALUE failed")
        _, status = collect_posts(["alpha_dev"], SETTINGS, NOW, "SECRET-TOKEN-VALUE", run=FakeRun(boom))
        self.assertFalse(status["ok"])
        self.assertNotIn("SECRET-TOKEN-VALUE", json.dumps(status))

    def test_retries_with_date_only_query_when_nothing_comes_back(self):
        run = FakeRun([], RAW)
        posts, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run)
        self.assertEqual(len(run.calls), 2)
        self.assertIn("since:2026-12-14 ", run.calls[1]["input"]["searchTerms"][0])
        self.assertEqual(len(posts), 3)
        self.assertTrue(status["ok"])

    def test_nothing_at_all_is_still_a_successful_run(self):
        run = FakeRun([], [])
        posts, status = collect_posts(["alpha_dev"], SETTINGS, NOW, "tok", run=run)
        self.assertEqual(posts, [])
        self.assertTrue(status["ok"])
        self.assertEqual(status["per_account"], {"alpha_dev": 0})


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, token, body=None, timeout=60.0):
        self.calls.append((method, url, token, body))
        return self.responses.pop(0)


class RunActorTests(unittest.TestCase):
    def test_start_poll_then_items(self):
        http = FakeHttp([
            {"data": {"id": "run1", "status": "RUNNING", "defaultDatasetId": "ds1"}},
            {"data": {"id": "run1", "status": "RUNNING", "defaultDatasetId": "ds1"}},
            {"data": {"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1"}},
            [{"id": "1"}, {"id": "2"}],
        ])
        items = run_actor("user/actor-name", {"q": 1}, "tok", 50, http=http, sleep=lambda s: None)
        self.assertEqual(items, [{"id": "1"}, {"id": "2"}])
        method, url, token, body = http.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://api.apify.com/v2/acts/user~actor-name/runs")
        self.assertEqual(token, "tok")
        self.assertEqual(body, {"q": 1})
        self.assertEqual(http.calls[1][1], "https://api.apify.com/v2/actor-runs/run1?waitForFinish=30")
        self.assertEqual(
            http.calls[3][1], "https://api.apify.com/v2/datasets/ds1/items?format=json&clean=true&limit=50"
        )
        for call in http.calls:
            self.assertNotIn("tok", call[1], "the token must travel in a header, not the URL")

    def test_failed_run_raises_with_the_reason(self):
        http = FakeHttp([
            {"data": {"id": "run1", "status": "FAILED", "statusMessage": "Actor ran out of memory",
                      "defaultDatasetId": "ds1"}},
        ])
        with self.assertRaises(ApifyError) as caught:
            run_actor("user/actor", {}, "tok", 50, http=http, sleep=lambda s: None)
        self.assertIn("FAILED", str(caught.exception))
        self.assertIn("out of memory", str(caught.exception))

    def test_run_that_never_finishes_times_out(self):
        ticks = iter(range(0, 100000, 100))
        http = FakeHttp([{"data": {"id": "run1", "status": "RUNNING", "defaultDatasetId": "ds1"}}] * 50)
        with self.assertRaises(ApifyError) as caught:
            run_actor("user/actor", {}, "tok", 50, timeout=300.0, http=http, sleep=lambda s: None,
                      clock=lambda: next(ticks))
        self.assertIn("did not finish", str(caught.exception))

    def test_unexpected_start_response_raises(self):
        with self.assertRaises(ApifyError):
            run_actor("user/actor", {}, "tok", 50, http=FakeHttp([{"error": "nope"}]), sleep=lambda s: None)

    def test_items_must_be_a_list(self):
        http = FakeHttp([
            {"data": {"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1"}},
            {"error": "nope"},
        ])
        with self.assertRaises(ApifyError):
            run_actor("user/actor", {}, "tok", 50, http=http, sleep=lambda s: None)


if __name__ == "__main__":
    unittest.main()
