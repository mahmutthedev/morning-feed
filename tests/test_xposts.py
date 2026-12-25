import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from morning_feed.xposts import HELD_RETRY_WAITS, RUN_LIMIT_ON_FREE_PLAN, TRY_AGAIN, ApifyError, RunRows, build_queries, collect_from_sources, collect_posts, normalise_post, run_actor, scweet_row

RAW = json.loads((Path(__file__).parent / "fixtures" / "apify_items.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
SINCE = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
SETTINGS = {
    "x": {
        "actor": "someone/some-actor",
        "lookback_hours": 36,
        "max_posts_per_run": 300,
        "handles_per_query": 10,
        "parallel_runs": 1,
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


def held_back():
    """An empty run the way the scraper reports it when Apify's free plan holds it back (wording from a real run)."""
    rows = RunRows([])
    rows.info = {
        "status_message": "Apify Free plan fair-use limit reached (0 items billed). Limit resets automatically within about 1 hour.",
        "log_tail": [
            "2026-12-16T11:20:01.100Z [PlanAccess] Free plan standard access active (origin=API, max_items=50)",
            "2026-12-16T11:20:01.200Z [RunSummary] status=FREE_QUEUE_BUSY_SKIP real=0 mock=0 capped=0 unrec_pages=0",
        ],
    }
    return rows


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
        queries = build_queries(["a", "b", "c", "d"], SINCE, per_query=2)
        self.assertEqual(len(queries), 2)
        self.assertTrue(queries[0].startswith("(from:a OR from:b) "))
        self.assertTrue(queries[1].startswith("(from:c OR from:d) "))

    def test_a_lone_last_account_joins_the_group_before_it(self):
        queries = build_queries(["a", "b", "c", "d", "e"], SINCE, per_query=2)
        self.assertEqual(len(queries), 2)
        self.assertTrue(queries[1].startswith("(from:c OR from:d OR from:e) "))
        self.assertEqual(len(build_queries(["a", "b", "c"], SINCE, per_query=1)), 3, "one per run stays one per run")
        self.assertEqual(len(build_queries(["a"], SINCE, per_query=2)), 1)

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
        quoted = post["quoted"]
        self.assertEqual(quoted["handle"], "gamma")
        self.assertEqual(quoted["name"], "Gamma")
        self.assertEqual(quoted["text"], "Quoted placeholder text")
        self.assertEqual(quoted["url"], "https://x.com/gamma/status/900")
        self.assertEqual(quoted["media"], [])
        self.assertIsNone(post["card"])
        self.assertIsNone(post["poll"])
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


def tweet(**extra):
    row = {"type": "tweet", "id": "77", "url": "https://x.com/alpha_dev/status/77", "text": "Placeholder",
           "createdAt": "Wed Dec 16 01:00:00 +0000 2026", "author": {"userName": "alpha_dev", "name": "Alpha Dev"}}
    row.update(extra)
    return row


VIDEO = {
    "type": "video", "media_url_https": "https://pbs.twimg.com/amplify_video_thumb/1/img/poster.jpg",
    "url": "https://t.co/vid", "original_info": {"width": 1920, "height": 1080},
    "video_info": {"aspect_ratio": [16, 9], "duration_millis": 27627, "variants": [
        {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/v/pl/list.m3u8"},
        {"content_type": "video/mp4", "bitrate": 256000, "url": "https://video.twimg.com/v/480x270/low.mp4"},
        {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://video.twimg.com/v/1280x720/good.mp4"},
        {"content_type": "video/mp4", "bitrate": 10368000, "url": "https://video.twimg.com/v/1920x1080/huge.mp4"},
    ]},
}
PHOTO = {"type": "photo", "media_url_https": "https://pbs.twimg.com/media/abc.jpg", "url": "https://t.co/pic",
         "original_info": {"width": 1920, "height": 1848}}
CARD = {"name": "summary_large_image", "url": "https://t.co/card", "binding_values": [
    {"key": "title", "value": {"type": "STRING", "string_value": "A placeholder headline"}},
    {"key": "description", "value": {"type": "STRING", "string_value": "A placeholder description."}},
    {"key": "domain", "value": {"type": "STRING", "string_value": "www.example.com"}},
    {"key": "vanity_url", "value": {"type": "STRING", "string_value": "example.com"}},
    {"key": "thumbnail_image_large", "value": {"type": "IMAGE", "image_value": {"url": "https://pbs.twimg.com/card_img/1/small?name=600x600"}}},
    {"key": "summary_photo_image_large", "value": {"type": "IMAGE", "image_value": {"url": "https://pbs.twimg.com/card_img/1/big?name=800x419"}}},
]}
CARD_LINK = {"urls": [{"url": "https://t.co/card", "expanded_url": "https://www.example.com/story", "display_url": "example.com/story"}]}


class RichPostTests(unittest.TestCase):
    def test_video_gets_a_playable_file_poster_size_and_length(self):
        post = normalise_post(tweet(text="Watch this https://t.co/vid", extendedEntities={"media": [VIDEO]}))
        self.assertEqual(post["text"], "Watch this")
        self.assertEqual(post["media"], [{
            "type": "video", "url": "https://pbs.twimg.com/amplify_video_thumb/1/img/poster.jpg",
            "w": 1920, "h": 1080, "video": "https://video.twimg.com/v/1280x720/good.mp4", "duration": 28,
        }])

    def test_smallest_file_is_used_when_every_file_is_large(self):
        media = dict(VIDEO, video_info={"variants": [
            {"content_type": "video/mp4", "bitrate": 9000000, "url": "https://video.twimg.com/v/b.mp4"},
            {"content_type": "video/mp4", "bitrate": 6000000, "url": "https://video.twimg.com/v/a.mp4"},
        ]})
        post = normalise_post(tweet(extendedEntities={"media": [media]}))
        self.assertEqual(post["media"][0]["video"], "https://video.twimg.com/v/a.mp4")

    def test_video_without_a_usable_file_keeps_its_poster(self):
        media = dict(VIDEO, video_info={"variants": [{"content_type": "video/mp4", "bitrate": 1, "url": "javascript:x"}]})
        post = normalise_post(tweet(extendedEntities={"media": [media]}))
        self.assertEqual(post["media"][0]["type"], "video")
        self.assertNotIn("video", post["media"][0])

    def test_animated_gif_is_its_own_kind(self):
        media = dict(VIDEO, type="animated_gif")
        self.assertEqual(normalise_post(tweet(extendedEntities={"media": [media]}))["media"][0]["type"], "gif")

    def test_photo_carries_its_size(self):
        post = normalise_post(tweet(extendedEntities={"media": [PHOTO, PHOTO, PHOTO, PHOTO, PHOTO]}))
        self.assertEqual(len(post["media"]), 4)
        self.assertEqual(post["media"][0], {"type": "photo", "url": "https://pbs.twimg.com/media/abc.jpg", "w": 1920, "h": 1848})

    def test_media_in_the_xquik_shape(self):
        entry = {"type": "photo", "url": "https://t.co/pic", "mediaUrl": "https://pbs.twimg.com/media/q.jpg",
                 "displayUrl": "pic.x.com/q", "expandedUrl": "https://x.com/a/status/1/photo/1", "width": 800, "height": 600}
        post = normalise_post(tweet(text="Look https://t.co/pic", media=[entry]))
        self.assertEqual(post["text"], "Look")
        self.assertEqual(post["media"], [{"type": "photo", "url": "https://pbs.twimg.com/media/q.jpg", "w": 800, "h": 600}])

    def test_link_card(self):
        post = normalise_post(tweet(text="Read more: https://t.co/card", card=CARD, entities=CARD_LINK))
        self.assertEqual(post["card"], {
            "title": "A placeholder headline", "description": "A placeholder description.", "domain": "example.com",
            "image": "https://pbs.twimg.com/card_img/1/big?name=800x419", "url": "https://www.example.com/story",
        })
        self.assertEqual(post["text"], "Read more:", "the link the card stands for is not repeated in the text")
        self.assertEqual(post["links"], [])

    def test_card_without_a_title_or_address_is_ignored(self):
        self.assertIsNone(normalise_post(tweet(card={"name": "summary", "binding_values": []}))["card"])
        untitled = dict(CARD, binding_values=CARD["binding_values"][1:])
        self.assertIsNone(normalise_post(tweet(card=untitled, entities=CARD_LINK))["card"])

    def test_poll(self):
        card = {"name": "poll2choice_text_only", "binding_values": [
            {"key": "choice1_label", "value": {"type": "STRING", "string_value": "Yes"}},
            {"key": "choice1_count", "value": {"type": "STRING", "string_value": "30"}},
            {"key": "choice2_label", "value": {"type": "STRING", "string_value": "No"}},
            {"key": "choice2_count", "value": {"type": "STRING", "string_value": "10"}},
        ]}
        post = normalise_post(tweet(card=card))
        self.assertEqual(post["poll"], [{"label": "Yes", "votes": 30}, {"label": "No", "votes": 10}])
        self.assertIsNone(post["card"])

    def test_quoted_post_is_complete(self):
        quoted = {"id": "900", "url": "https://x.com/gamma/status/900", "text": "Quoted &amp; shown in full https://t.co/pic",
                  "createdAt": "Tue Dec 15 09:00:00 +0000 2026",
                  "author": {"userName": "gamma", "name": "Gamma", "isBlueVerified": True,
                             "profilePicture": "https://pbs.twimg.com/profile_images/9/g_normal.jpg"},
                  "extendedEntities": {"media": [PHOTO, VIDEO]}}
        post = normalise_post(tweet(quoted_tweet=quoted))
        self.assertEqual(post["quoted"], {
            "handle": "gamma", "name": "Gamma", "avatar": "https://pbs.twimg.com/profile_images/9/g_x96.jpg", "verified": True,
            "text": "Quoted & shown in full", "url": "https://x.com/gamma/status/900", "published": "2026-12-15T09:00:00Z",
            "links": [],
            "media": [
                {"type": "photo", "url": "https://pbs.twimg.com/media/abc.jpg", "w": 1920, "h": 1848},
                {"type": "video", "url": "https://pbs.twimg.com/amplify_video_thumb/1/img/poster.jpg", "w": 1920, "h": 1080,
                 "video": "https://video.twimg.com/v/1280x720/good.mp4", "duration": 28},
            ],
        })

    def test_article_post(self):
        post = normalise_post(tweet(article={"title": "A long-form piece", "preview_text": "How it starts."}))
        self.assertEqual(post["article"], {"title": "A long-form piece", "preview": "How it starts."})
        self.assertIsNone(normalise_post(tweet(article=None))["article"])
        self.assertIsNone(normalise_post(tweet(article={}))["article"])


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
        self.assertEqual(status["returned_per_account"], {"alpha_dev": 4, "beta_lab": 2})
        self.assertEqual(status["since"], "2026-12-14T18:00:00Z")

    def test_rows_per_account_also_read_a_lower_case_username(self):
        rows = [dict(row, author={"username": row["author"]["userName"]}) if isinstance(row.get("author"), dict) and "userName" in row["author"] else row for row in RAW]
        _, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=FakeRun(rows))
        self.assertEqual(status["returned_per_account"], {"alpha_dev": 4, "beta_lab": 2})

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

    def test_each_group_of_accounts_gets_its_own_run_and_shares_the_cap(self):
        run = FakeRun(RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run)
        self.assertEqual(len(run.calls), 3)
        self.assertEqual([len(call["input"]["searchTerms"]) for call in run.calls], [1, 1, 1])
        self.assertTrue(run.calls[1]["input"]["searchTerms"][0].startswith("(from:beta_lab) "))
        self.assertEqual({call["input"]["maxItems"] for call in run.calls}, {100})
        self.assertEqual(status["runs"], 3)
        self.assertEqual(len(posts), 3)

    def test_several_searches_can_share_one_run(self):
        run = FakeRun(RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1, queries_per_run=3)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run)
        self.assertEqual(len(run.calls), 1)
        call = run.calls[0]
        self.assertEqual(len(call["input"]["searchTerms"]), 3)
        self.assertTrue(call["input"]["searchTerms"][1].startswith("(from:beta_lab) "))
        self.assertEqual(call["input"]["maxItemsPerTarget"], 100)
        self.assertEqual(call["input"]["maxItems"], 300)
        self.assertEqual(call["max_items"], 300)
        self.assertEqual(status["runs"], 1)
        self.assertEqual(len(posts), 3)

    def test_accounts_in_a_shared_run_that_was_held_back_are_all_not_checked(self):
        run = FakeRun(RAW, *[held_back() for _ in range(len(HELD_RETRY_WAITS) + 1)])
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1, queries_per_run=2)}
        _, status = collect_posts(["alpha_dev", "beta_lab", "gamma", "delta"], settings, NOW, "tok", run=run,
                                  sleep=lambda seconds: None)
        self.assertEqual(status["not_checked"], ["gamma", "delta"])

    def test_one_failed_group_does_not_lose_the_others(self):
        run = FakeRun(ApifyError("the scraper run ended as FAILED"), RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run)
        self.assertTrue(status["ok"])
        self.assertEqual(len(posts), 3)
        self.assertEqual(status["failed_runs"], 1)
        self.assertIn("1 of 2 scraper runs failed", status["warning"])

    def test_a_run_that_comes_back_exactly_full_is_flagged(self):
        full = [dict(RAW[0], id=str(2000 + n), url="https://x.com/alpha_dev/status/%d" % (2000 + n)) for n in range(RUN_LIMIT_ON_FREE_PLAN)]
        _, status = collect_posts(["alpha_dev"], SETTINGS, NOW, "tok", run=FakeRun(full))
        self.assertEqual(status["capped_runs"], 1)
        _, status = collect_posts(["alpha_dev"], SETTINGS, NOW, "tok", run=FakeRun(full[:-1]))
        self.assertEqual(status["capped_runs"], 0)

    def test_a_run_that_missed_a_page_is_asked_once_more(self):
        first = RunRows(RAW[:1])
        first.info = {"log_tail": ["[RunSummary] status=SUCCEEDED real=1 gw_fails=1 unrec_pages=1 sec=21"]}
        run = FakeRun(first, RAW)
        posts, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run)
        self.assertEqual(len(run.calls), 2)
        self.assertEqual({post["id"] for post in posts}, {"x:1001", "x:1002", "x:1008"})
        self.assertTrue(status["run"]["retried"])

    def test_a_held_run_is_tried_again_after_a_wait_and_then_the_rest_carry_on(self):
        run = FakeRun(RAW, held_back(), held_back(), RAW, RAW)
        waits = []
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run, sleep=waits.append)
        self.assertEqual(len(run.calls), 5)
        self.assertEqual(waits, list(HELD_RETRY_WAITS[:2]))
        self.assertEqual(run.calls[1]["input"], run.calls[3]["input"], "the held group is the one asked again")
        self.assertNotIn("not_checked", status)
        self.assertIsNone(status.get("warning"))
        self.assertTrue(status["ok"])
        self.assertEqual(status["held"], {"times": 2, "waited_seconds": sum(HELD_RETRY_WAITS[:2]), "cleared": True})

    def test_progress_shows_what_came_in_while_the_rest_wait(self):
        run = FakeRun(RAW, held_back(), held_back(), RAW, RAW)
        seen = []
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run,
                                      sleep=lambda s: None, clock=lambda: 1766124000.0,
                                      progress=lambda p, st: seen.append((len(p), st)))
        self.assertEqual(len(seen), 2, "once before each wait")
        count, first = seen[0]
        self.assertTrue(first["in_progress"])
        self.assertEqual(first["not_checked"], ["beta_lab", "gamma"])
        self.assertEqual(first["next_try_at"], "2025-12-19T06:01:00Z")
        self.assertEqual(count, 3, "what the first run returned is already in")
        self.assertNotIn("in_progress", status)
        self.assertNotIn("not_checked", status)
        self.assertEqual(len(posts), 3)

    def test_a_failing_progress_callback_does_not_stop_the_update(self):
        def boom(posts, status):
            raise RuntimeError("could not publish")
        run = FakeRun(RAW, held_back(), RAW, RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run,
                                      sleep=lambda s: None, progress=boom)
        self.assertTrue(status["ok"])
        self.assertEqual(len(posts), 3)

    def test_a_run_that_failed_because_x_had_no_capacity_is_tried_again(self):
        busy = ApifyError("the scraper run ended as FAILED: 0 tweets: X data provider did not respond to "
                          "tweet/advanced_search: HTTP 503 b'{\"error\":\"no_capacity\"}'. Charged $0.")
        run = FakeRun(RAW, busy, RAW, RAW)
        waits = []
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run, sleep=waits.append)
        self.assertEqual(len(run.calls), 4)
        self.assertEqual(run.calls[1]["input"], run.calls[2]["input"])
        self.assertEqual(waits, [HELD_RETRY_WAITS[0]])
        self.assertEqual(status["failed_runs"], 0)
        self.assertIsNone(status.get("warning"))

    def test_a_run_that_stopped_partway_is_asked_again_and_both_answers_are_kept(self):
        part = RunRows(RAW[:1])
        part.info = {"status_message": "Saved 1 tweets, then the run stopped: X data provider did not respond", "log_tail": []}
        run = FakeRun(part, RAW)
        waits = []
        posts, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run, sleep=waits.append)
        self.assertEqual(len(run.calls), 2)
        self.assertEqual(len(posts), 3)
        self.assertEqual(len(waits), 1)

    def test_a_run_where_xquik_was_busy_for_some_searches_is_asked_again(self):
        part = RunRows(RAW[:1])
        part.info = {"status_message": "X could not find 2 targets. Xquik was busy, so 2 targets failed. Busy answers are never charged.", "log_tail": []}
        run = FakeRun(part, RAW)
        posts, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run, sleep=lambda seconds: None)
        self.assertEqual(len(run.calls), 2)
        self.assertEqual(len(posts), 3)

    def test_busy_searches_are_asked_again_soon_also_when_runs_go_in_parallel(self):
        part = RunRows(RAW[:1])
        part.info = {"status_message": "Xquik was busy, so 1 target failed.", "log_tail": []}
        run = FakeRun(part, RAW)
        waits = []
        settings = {"x": dict(SETTINGS["x"], parallel_runs=2)}
        posts, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run, sleep=waits.append)
        self.assertEqual(len(run.calls), 2)
        self.assertEqual(len(posts), 3)
        self.assertEqual(waits, [20])
        self.assertNotIn("held", status)

    def test_a_scraper_that_stays_busy_is_asked_three_more_times_at_most(self):
        def busy():
            rows = RunRows(RAW[:1])
            rows.info = {"status_message": "Xquik was busy, so 2 targets failed.", "log_tail": []}
            return rows
        run = FakeRun(*[busy() for _ in range(6)])
        collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run, sleep=lambda seconds: None)
        self.assertEqual(len(run.calls), 4)

    def test_accounts_whose_runs_kept_failing_count_as_not_checked(self):
        busy = ApifyError("the scraper run ended as FAILED: X data provider did not respond: HTTP 503 no_capacity")
        run = FakeRun(RAW, *[busy for _ in range(len(HELD_RETRY_WAITS) + 1)])
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run, sleep=lambda s: None)
        self.assertEqual(status["not_checked"], ["beta_lab"])
        self.assertEqual(len(posts), 3)
        self.assertTrue(status["ok"])

    def test_a_scraper_at_its_capacity_is_asked_again_later_and_never_counts_as_nobody_posted(self):
        def full():
            rows = RunRows([])
            rows.info = {"status_message": "The service is at its capacity for a moment. Please retry in a few minutes.", "log_tail": []}
            return rows
        waits = []
        posts, _ = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=FakeRun(full(), full(), RAW), sleep=waits.append)
        self.assertEqual(waits, list(HELD_RETRY_WAITS[:2]))
        self.assertEqual(len(posts), 3)
        run = FakeRun(*[full() for _ in range(20)])
        posts, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=run, sleep=lambda s: None)
        self.assertEqual(status["not_checked"], ["alpha_dev", "beta_lab"])
        self.assertFalse(status["ok"])

    def test_other_failures_are_not_retried(self):
        run = FakeRun(ApifyError("the scraper run ended as FAILED: invalid input"), RAW)
        waits = []
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        _, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run, sleep=waits.append)
        self.assertEqual(waits, [])
        self.assertEqual(status["failed_runs"], 1)
        self.assertNotIn("not_checked", status)

    def test_an_update_that_runs_out_of_time_hands_the_rest_on(self):
        ticks = iter(range(0, 100000, 1000))
        run = FakeRun(RAW, RAW, RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run,
                                      sleep=lambda s: None, clock=lambda: next(ticks), budget_seconds=2500)
        self.assertLess(len(run.calls), 3)
        self.assertIn("gamma", status["not_checked"])
        self.assertTrue(status["ok"])

    def test_it_keeps_trying_for_up_to_half_an_hour_in_all(self):
        self.assertGreaterEqual(sum(HELD_RETRY_WAITS), 25 * 60)
        self.assertLessEqual(sum(HELD_RETRY_WAITS), 32 * 60, "must end inside the job's 60 minutes")

    def test_waits_for_held_runs_are_shared_by_the_whole_update(self):
        steps = len(HELD_RETRY_WAITS)
        run = FakeRun(held_back(), RAW, *[held_back() for _ in range(steps)], RAW)
        waits = []
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        _, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run, sleep=waits.append)
        self.assertEqual(waits, list(HELD_RETRY_WAITS))
        self.assertEqual(status["not_checked"], ["beta_lab", "gamma"])
        self.assertFalse(status["held"]["cleared"])

    def test_a_run_held_back_by_the_plan_stops_the_rest_and_says_so(self):
        steps = len(HELD_RETRY_WAITS)
        run = FakeRun(RAW, *[held_back() for _ in range(steps + 1)], RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run, sleep=lambda seconds: None)
        self.assertEqual(len(run.calls), steps + 2, "runs after the held one are not started: they would come back empty too")
        self.assertEqual(len(posts), 3, "what came back before the hold is kept")
        self.assertTrue(status["ok"])
        self.assertEqual(status["not_checked"], ["beta_lab", "gamma"])
        self.assertIn("2 of 3 accounts were not checked", status["warning"])
        self.assertIn("fair-use limit", status["warning"])

    def test_a_first_run_held_back_by_the_plan_is_a_failure_not_an_empty_success(self):
        steps = len(HELD_RETRY_WAITS)
        run = FakeRun(*[held_back() for _ in range(steps + 1)], RAW, RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        posts, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run, sleep=lambda seconds: None)
        self.assertEqual(len(run.calls), steps + 1, "then no further runs and no second try with the plain date")
        self.assertEqual(posts, [])
        self.assertFalse(status["ok"])
        self.assertIn("fair-use limit", status["error"])
        self.assertEqual(status["not_checked"], ["alpha_dev", "beta_lab"])

    def test_an_ordinary_empty_run_is_not_mistaken_for_a_held_one(self):
        quiet = RunRows([])
        quiet.info = {"status_message": "Done (0 tweets)", "log_tail": [
            "[PlanAccess] Free plan standard access active (origin=API, max_items=50)",
            "[RunSummary] status=SUCCEEDED real=0 capped=0 unrec_pages=0"]}
        run = FakeRun(RAW, quiet, RAW)
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1)}
        _, status = collect_posts(["alpha_dev", "beta_lab", "gamma"], settings, NOW, "tok", run=run)
        self.assertEqual(len(run.calls), 3)
        self.assertNotIn("not_checked", status)
        self.assertIsNone(status.get("warning"))

    def test_the_apify_account_id_in_a_run_log_is_not_published(self):
        rows = RunRows(RAW)
        rows.info = {"status_message": "Done (3 tweets)", "log_tail": [
            "2026-12-16T11:19:57.081Z actor_run_context: user_id=AbC123xyz, actor limit info",
            "2026-12-16T11:19:57.090Z [RunSummary] status=SUCCEEDED real=3 capped=0 unrec_pages=0"]}
        _, status = collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, "tok", run=FakeRun(rows))
        self.assertNotIn("AbC123xyz", json.dumps(status))
        self.assertIn("RunSummary", json.dumps(status["run_log"]), "the scraper's own summary is still kept")

    def test_runs_in_parallel_give_the_same_posts(self):
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1, parallel_runs=3)}
        def run(actor, actor_input, token, max_items):
            return [row for row in RAW if isinstance(row.get("author"), dict)
                    and "from:" + str(row["author"].get("userName") or row["author"].get("screen_name")).lower() + ")" in actor_input["searchTerms"][0].lower()]
        posts, status = collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run)
        self.assertEqual({post["id"] for post in posts}, {"x:1001", "x:1002", "x:1008"})
        self.assertEqual(status["per_account"], {"alpha_dev": 1, "beta_lab": 2})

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
        self.assertEqual(items.info["log_tail"], [], "the log is only read over the real connection")
        self.assertIn("status_message", items.info)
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

    def test_run_that_never_finishes_is_stopped_and_counts_as_a_failure_to_try_again(self):
        ticks = iter(range(0, 100000, 100))
        running = {"data": {"id": "run1", "status": "RUNNING", "defaultDatasetId": "ds1"}}
        http = FakeHttp([running, running, running, running, {"data": {}}, []])
        with self.assertRaises(ApifyError) as caught:
            run_actor("user/actor", {}, "tok", 50, timeout=300.0, http=http, sleep=lambda s: None,
                      clock=lambda: next(ticks))
        self.assertIn("did not finish", str(caught.exception))
        self.assertIn(("POST", "https://api.apify.com/v2/actor-runs/run1/abort", "tok", None), http.calls)
        self.assertTrue(TRY_AGAIN.search(str(caught.exception)))

    def test_a_stopped_slow_run_keeps_what_it_saved(self):
        ticks = iter(range(0, 100000, 100))
        running = {"data": {"id": "run1", "status": "RUNNING", "defaultDatasetId": "ds1"}}
        http = FakeHttp([running, running, running, running, {"data": {}}, RAW[:2]])
        rows = run_actor("user/actor", {}, "tok", 50, timeout=300.0, http=http, sleep=lambda s: None,
                         clock=lambda: next(ticks))
        self.assertEqual(len(rows), 2)
        self.assertIn("run stopped", rows.info["status_message"])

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


class ByActor:
    """Stands in for run_actor when several scrapers are chained: answers per actor, in order."""

    def __init__(self, **answers):
        self.answers = {name: list(queue) for name, queue in answers.items()}
        self.calls = []

    def __call__(self, actor, actor_input, token, max_items, **_):
        name = actor.split("/")[0]
        self.calls.append((name, actor_input))
        queue = self.answers.get(name) or []
        result = queue.pop(0) if queue else []
        if isinstance(result, Exception):
            raise result
        return result


def chain_settings(**extra):
    x = dict(SETTINGS["x"], handles_per_query=1)
    x["sources"] = [{"name": "first", "actor": "first/actor"}, {"name": "second", "actor": "second/actor"}]
    x.update(extra)
    return {"x": x}


def rows_for(handle, ident):
    row = dict(RAW[0])
    row = json.loads(json.dumps(row))
    row["id"] = ident
    row["url"] = "https://x.com/%s/status/%s" % (handle, ident)
    row["author"] = dict(row.get("author") or {}, userName=handle)
    return [row]


class ChainTests(unittest.TestCase):
    def test_the_second_scraper_fills_in_the_accounts_the_first_missed(self):
        busy = ApifyError("X data provider did not respond: HTTP 503 no_capacity")
        run = ByActor(first=[rows_for("alpha_dev", "5001")] + [busy] * 20, second=[rows_for("beta_lab", "5002")])
        posts, status = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                             sleep=lambda s: None)
        asked_second = [i for name, i in run.calls if name == "second"]
        self.assertEqual(len(asked_second), 1)
        self.assertIn("from:beta_lab", asked_second[0]["searchTerms"][0])
        self.assertNotIn("from:alpha_dev", asked_second[0]["searchTerms"][0])
        self.assertEqual(sorted(p["handle"] for p in posts), ["alpha_dev", "beta_lab"])
        self.assertNotIn("not_checked", status)
        self.assertTrue(status["ok"])
        self.assertEqual([step["name"] for step in status["sources"]], ["first", "second"])
        self.assertEqual(status["per_account"], {"alpha_dev": 1, "beta_lab": 1})

    def test_the_next_scraper_is_not_asked_when_nothing_was_missed(self):
        run = ByActor(first=[rows_for("alpha_dev", "5001"), rows_for("beta_lab", "5002")])
        _, status = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                         sleep=lambda s: None)
        self.assertEqual({name for name, _ in run.calls}, {"first"})
        self.assertEqual(len(status["sources"]), 1)

    def test_a_scraper_that_fails_entirely_hands_every_account_on(self):
        gone = ApifyError("the scraper run ended as FAILED: This Actor has been permanently discontinued (410 Gone)")
        run = ByActor(first=[gone, gone], second=[rows_for("alpha_dev", "5001"), rows_for("beta_lab", "5002")])
        posts, status = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                             sleep=lambda s: None)
        self.assertEqual(len(posts), 2)
        self.assertTrue(status["ok"])
        self.assertIsNone(status["error"])

    def test_accounts_no_scraper_could_check_are_listed(self):
        busy = ApifyError("HTTP 503 no_capacity")
        run = ByActor(first=[rows_for("alpha_dev", "5001")] + [busy] * 20, second=[busy] * 20)
        _, status = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                         sleep=lambda s: None)
        self.assertEqual(status["not_checked"], ["beta_lab"])
        self.assertIn("@beta_lab", status["warning"])

    def test_the_same_post_from_two_scrapers_is_kept_once(self):
        busy = ApifyError("HTTP 503 no_capacity")
        run = ByActor(first=[rows_for("alpha_dev", "5001")] + [busy] * 20,
                      second=[rows_for("alpha_dev", "5001") + rows_for("beta_lab", "5002")])
        posts, _ = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                        sleep=lambda s: None)
        self.assertEqual(len(posts), 2)

    def test_extra_sources_are_tried_last_for_what_is_still_missing(self):
        busy = ApifyError("HTTP 503 no_capacity")
        run = ByActor(first=[busy] * 20, second=[busy] * 20)
        asked = []
        def xapi(handles):
            asked.append(list(handles))
            return [], {"configured": True, "ok": True, "error": None, "per_account": {}, "fetched": 0}
        _, status = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                         sleep=lambda s: None, extra_sources=[("X API", xapi)])
        self.assertEqual(asked, [["alpha_dev", "beta_lab"]])
        self.assertNotIn("not_checked", status)

    def test_scweet_input_and_rows(self):
        settings = {"x": dict(SETTINGS["x"], handles_per_query=1, queries_per_run=2, input_style="scweet",
                              actor="altimis/scweet")}
        row = {"id": "tweet-777", "tweet_url": "https://x.com/alpha_dev/status/777",
               "tweet": {"rest_id": "777", "media": [{"type": "photo"}]}}
        self.assertEqual(scweet_row(row)["id"], "777")
        self.assertEqual(scweet_row(row)["url"], "https://x.com/alpha_dev/status/777")
        run = ByActor(altimis=[[]])
        collect_posts(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run, sleep=lambda s: None)
        sent = run.calls[0][1]
        self.assertEqual(len(sent["search_terms"]), 2)
        self.assertEqual(sent["search_sort"], "Latest")
        self.assertNotIn("searchTerms", sent)


class SkippedTargetTests(unittest.TestCase):
    def test_accounts_with_nothing_in_a_run_that_skipped_searches_are_handed_on(self):
        rows = RunRows(rows_for("alpha_dev", "6001"))
        rows.info = {"status_message": "Finished. 1 tweets fetched. X could not find 1 target. Read 1 targets & skipped 1.",
                     "log_tail": []}
        run = ByActor(first=[rows], second=[rows_for("beta_lab", "6002")])
        settings = chain_settings(handles_per_query=2)
        posts, status = collect_from_sources(["alpha_dev", "beta_lab"], settings, NOW, "tok", run=run,
                                             sleep=lambda s: None)
        second = [i for name, i in run.calls if name == "second"]
        self.assertEqual(len(second), 1)
        self.assertIn("from:beta_lab", second[0]["searchTerms"][0])
        self.assertNotIn("from:alpha_dev", second[0]["searchTerms"][0])
        self.assertEqual(len(posts), 2)
        self.assertNotIn("not_checked", status)


class RefusedTests(unittest.TestCase):
    def refused(self):
        rows = RunRows([])
        rows.info = {"status_message": "Xquik, the Actor developer, requires a paid Apify plan to run this Actor.",
                     "log_tail": []}
        return rows

    def test_a_scraper_that_requires_a_paid_plan_hands_every_account_on(self):
        run = ByActor(first=[self.refused(), self.refused()],
                      second=[rows_for("alpha_dev", "7001"), rows_for("beta_lab", "7002")])
        posts, status = collect_from_sources(["alpha_dev", "beta_lab"], chain_settings(), NOW, "tok", run=run,
                                             sleep=lambda s: None)
        self.assertEqual(len(posts), 2)
        self.assertEqual(status["sources"][0]["missed"], 2)
        self.assertIn("paid Apify plan", status["sources"][0]["error"])
        self.assertTrue(status["ok"])
        self.assertNotIn("not_checked", status)

    def test_a_refusal_is_not_mistaken_for_nobody_posting_and_is_not_retried(self):
        run = ByActor(first=[self.refused()])
        waits = []
        settings = {"x": dict(SETTINGS["x"], actor="first/actor")}
        _, status = collect_posts(["alpha_dev"], settings, NOW, "tok", run=run, sleep=waits.append)
        self.assertFalse(status["ok"])
        self.assertEqual(status["not_checked"], ["alpha_dev"])
        self.assertEqual(waits, [])
        self.assertEqual(len(run.calls), 1)
