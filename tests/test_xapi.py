import unittest
from datetime import datetime, timezone

from morning_feed import xapi
from morning_feed.xposts import normalise_post

NOW = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)
SETTINGS = {"x": {"lookback_hours": 48, "include_replies": False, "include_reposts": False}}
TOKEN = "SECRET-X-TOKEN"

INCLUDES = {
    "users": [{"id": "1", "username": "alpha_dev", "name": "Alpha", "profile_image_url": "https://pbs.twimg.com/a_normal.jpg", "verified": True},
              {"id": "9", "username": "someone", "name": "Someone"}],
    "media": [{"media_key": "3_1", "type": "photo", "url": "https://pbs.twimg.com/media/p.jpg", "width": 800, "height": 600},
              {"media_key": "7_2", "type": "video", "preview_image_url": "https://pbs.twimg.com/v.jpg", "duration_ms": 12000,
               "variants": [{"content_type": "video/mp4", "bit_rate": 832000, "url": "https://video.twimg.com/v.mp4"},
                            {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/v.m3u8"}]}],
    "tweets": [{"id": "500", "text": "the quoted one", "author_id": "9", "created_at": "2026-12-19T01:00:00.000Z"}],
}

POST = {
    "id": "1001", "author_id": "1", "created_at": "2026-12-19T10:00:00.000Z",
    "text": "short text https://t.co/media1 https://t.co/link1",
    "note_tweet": {"text": "The whole long text https://t.co/media1 https://t.co/link1",
                   "entities": {"urls": [{"url": "https://t.co/link1", "expanded_url": "https://example.com/a", "display_url": "example.com/a"},
                                         {"url": "https://t.co/media1", "expanded_url": "https://x.com/alpha_dev/status/1001/photo/1", "media_key": "3_1"}]}},
    "attachments": {"media_keys": ["3_1", "7_2"]},
    "public_metrics": {"like_count": 5, "retweet_count": 2, "reply_count": 1, "quote_count": 0, "impression_count": 900},
    "referenced_tweets": [{"type": "quoted", "id": "500"}],
}


class ToRowTest(unittest.TestCase):
    def test_a_v2_post_becomes_a_full_page_post(self):
        post = normalise_post(xapi.to_row(POST, INCLUDES))
        self.assertEqual(post["id"], "x:1001")
        self.assertEqual(post["handle"], "alpha_dev")
        self.assertEqual(post["text"], "The whole long text https://t.co/link1")
        self.assertEqual(post["links"][0]["url"], "https://example.com/a")
        self.assertEqual([m["type"] for m in post["media"]], ["photo", "video"])
        self.assertEqual(post["media"][1]["video"], "https://video.twimg.com/v.mp4")
        self.assertEqual(post["quoted"]["text"], "the quoted one")
        self.assertEqual(post["metrics"]["views"], 900)
        self.assertEqual(post["published"], "2026-12-19T10:00:00Z")
        self.assertFalse(post["is_reply"] or post["is_repost"])

    def test_reply_and_repost_are_marked(self):
        reply = dict(POST, referenced_tweets=[{"type": "replied_to", "id": "2"}])
        self.assertTrue(normalise_post(xapi.to_row(reply, INCLUDES))["is_reply"])


def fake_api(answers, calls):
    def http(url, token):
        calls.append(url)
        for key, answer in answers:
            if key in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return {"meta": {"result_count": 0}}
    return http


class CollectTest(unittest.TestCase):
    def test_looks_up_ids_then_reads_each_timeline(self):
        calls = []
        http = fake_api([("/users/by", {"data": [{"id": "1", "username": "alpha_dev"}, {"id": "2", "username": "beta_lab"}]}),
                         ("/users/1/tweets", {"data": [POST], "includes": INCLUDES, "meta": {"newest_id": "1001"}})], calls)
        posts, status = xapi.collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, TOKEN, http=http, sleep=lambda s: None)
        self.assertTrue(status["ok"])
        self.assertEqual(status["per_account"], {"alpha_dev": 1, "beta_lab": 0})
        self.assertEqual(status["user_ids"], {"alpha_dev": "1", "beta_lab": "2"})
        self.assertEqual(status["newest_ids"], {"alpha_dev": "1001"})
        self.assertEqual(status["requests"], 3)
        self.assertIn("start_time=", calls[1])
        self.assertIn("exclude=replies%2Cretweets", calls[1])
        self.assertEqual(status["cost_usd_estimate"], 0.025)

    def test_uses_last_ids_and_only_asks_for_newer_posts(self):
        calls = []
        last = {"user_ids": {"alpha_dev": "1"}, "newest_ids": {"alpha_dev": "999"}}
        posts, status = xapi.collect_posts(["alpha_dev"], SETTINGS, NOW, TOKEN, last_x=last, http=fake_api([], calls))
        self.assertEqual(len(calls), 1)
        self.assertIn("since_id=999", calls[0])
        self.assertEqual(status["newest_ids"], {"alpha_dev": "999"})
        self.assertEqual(status["cost_usd_estimate"], 0)

    def test_a_server_error_is_retried_and_a_failing_account_is_not_checked(self):
        calls = []
        flaky = [xapi.XApiError("boom", 503)]

        def http(url, token):
            calls.append(url)
            if "/users/1/" in url and flaky:
                raise flaky.pop()
            if "/users/2/" in url:
                raise xapi.XApiError("X API answered 401: nope " + token, 401)
            return {"meta": {}}
        last = {"user_ids": {"alpha_dev": "1", "beta_lab": "2"}}
        posts, status = xapi.collect_posts(["alpha_dev", "beta_lab"], SETTINGS, NOW, TOKEN, last_x=last, http=http, sleep=lambda s: None)
        self.assertEqual(status["retries"], 1)
        self.assertEqual(status["not_checked"], ["beta_lab"])
        self.assertTrue(status["ok"])
        self.assertIn("1 of 2", status["warning"])
        self.assertNotIn(TOKEN, str(status))

    def test_no_token_means_off(self):
        posts, status = xapi.collect_posts(["alpha_dev"], SETTINGS, NOW, None)
        self.assertFalse(status["configured"])
        self.assertIn("X_BEARER_TOKEN", status["error"])


if __name__ == "__main__":
    unittest.main()
