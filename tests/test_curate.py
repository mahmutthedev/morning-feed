import json
import unittest
from datetime import datetime, timezone

from morning_feed import curate
from morning_feed.store import merge

NOW = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)


def post(n, text="Something", **extra):
    item = {"id": "x:%d" % n, "kind": "post", "section": "posts", "handle": "someone", "name": "Some One",
            "text": text, "url": "https://x.com/someone/status/%d" % n, "published": "2026-12-18T10:00:00Z"}
    item.update(extra)
    return item


def archive_of(*items):
    return {"version": 1, "items": {item["id"]: dict(item) for item in items}, "seen": {}}


def answer_from(keep_by_text):
    """A stand-in for the model: keeps a post when its text is in keep_by_text."""
    calls = []

    def ask(messages, model, token):
        calls.append({"messages": messages, "model": model, "token": token})
        posts = json.loads(messages[-1]["content"])["posts"]
        return json.dumps({"verdicts": [
            {"n": entry["n"], "keep": entry["text"] in keep_by_text, "why": "reason %d" % entry["n"]} for entry in posts
        ]})

    ask.calls = calls
    return ask


class CurateTests(unittest.TestCase):
    def test_marks_each_unjudged_post_and_leaves_articles_alone(self):
        archive = archive_of(post(1, "New model released"), post(2, "Watching the game tonight"),
                             {"id": "a:1", "kind": "article", "section": "articles", "title": "A"})
        ask = answer_from({"New model released"})
        status = curate.curate(archive, NOW, token="T", ask=ask, pause=0)
        items = archive["items"]
        self.assertTrue(items["x:1"]["curation"]["keep"])
        self.assertFalse(items["x:2"]["curation"]["keep"])
        self.assertEqual(items["x:2"]["curation"]["why"], "reason 2")
        self.assertNotIn("curation", items["a:1"])
        self.assertTrue(status["ok"])
        self.assertEqual((status["judged"], status["hidden_now"]), (2, 1))
        self.assertEqual(ask.calls[0]["token"], "T")

    def test_does_not_judge_a_post_twice(self):
        archive = archive_of(post(1, "Old news", curation={"keep": True, "why": "", "rule": curate.RULE}), post(2, "Fresh"))
        ask = answer_from({"Fresh"})
        curate.curate(archive, NOW, token="T", ask=ask, pause=0)
        sent = json.loads(ask.calls[0]["messages"][-1]["content"])["posts"]
        self.assertEqual([entry["text"] for entry in sent], ["Fresh"])

    def test_judges_again_when_the_rule_changes(self):
        archive = archive_of(post(1, "Old news", curation={"keep": False, "why": "", "rule": "old"}))
        curate.curate(archive, NOW, token="T", ask=answer_from({"Old news"}), pause=0)
        self.assertTrue(archive["items"]["x:1"]["curation"]["keep"])

    def test_sends_posts_in_batches(self):
        archive = archive_of(*[post(n, "p%d" % n) for n in range(1, 46)])
        ask = answer_from(set())
        curate.curate(archive, NOW, token="T", ask=ask, pause=0, batch_size=20)
        self.assertEqual(len(ask.calls), 3)
        self.assertTrue(all("curation" in item for item in archive["items"].values()))

    def test_without_a_token_nothing_is_hidden(self):
        archive = archive_of(post(1))
        status = curate.curate(archive, NOW, token=None, ask=answer_from(set()), pause=0)
        self.assertFalse(status["ok"])
        self.assertNotIn("curation", archive["items"]["x:1"])
        self.assertIn("ANTHROPIC_API_KEY", status["error"])

    def test_a_failed_request_keeps_the_posts_visible_and_stops(self):
        archive = archive_of(*[post(n, "p%d" % n) for n in range(1, 30)])
        calls = []

        def broken(messages, model, token):
            calls.append(1)
            raise curate.CurateError("HTTP 429: rate limit")

        status = curate.curate(archive, NOW, token="T", ask=broken, pause=0, batch_size=10)
        self.assertEqual(len(calls), 1)
        self.assertFalse(status["ok"])
        self.assertIn("429", status["error"])
        self.assertTrue(all("curation" not in item for item in archive["items"].values()))
        self.assertTrue(curate.visible(archive["items"]["x:1"]))

    def test_an_answer_that_skips_a_post_leaves_that_post_unjudged(self):
        archive = archive_of(post(1, "a"), post(2, "b"))

        def partial(messages, model, token):
            return json.dumps({"verdicts": [{"n": 1, "keep": False, "why": "joke"}]})

        curate.curate(archive, NOW, token="T", ask=partial, pause=0)
        self.assertFalse(archive["items"]["x:1"]["curation"]["keep"])
        self.assertNotIn("curation", archive["items"]["x:2"])

    def test_a_declined_batch_is_skipped_and_the_next_one_still_runs(self):
        archive = archive_of(*[post(n, "p%d" % n) for n in range(1, 5)])
        calls = []

        def declines_first(messages, model, token):
            calls.append(1)
            if len(calls) == 1:
                raise curate.CurateSkip()
            return answer_from(set())(messages, model, token)

        status = curate.curate(archive, NOW, token="T", ask=declines_first, pause=0, batch_size=2)
        self.assertTrue(status["ok"])
        self.assertEqual((len(calls), status["judged"], status["skipped"]), (2, 2, 2))

    def test_the_model_comes_from_the_caller(self):
        ask = answer_from(set())
        curate.curate(archive_of(post(1)), NOW, token="T", ask=ask, pause=0, model="claude-haiku-5-5")
        self.assertEqual(ask.calls[0]["model"], "claude-haiku-5-5")

    def test_an_unreadable_answer_is_an_error_not_a_crash(self):
        archive = archive_of(post(1))
        status = curate.curate(archive, NOW, token="T", ask=lambda m, model, t: "not json", pause=0)
        self.assertFalse(status["ok"])
        self.assertNotIn("curation", archive["items"]["x:1"])

    def test_the_prompt_carries_the_quoted_post_and_link_card(self):
        archive = archive_of(post(1, "love this", quoted={"handle": "lab", "text": "We released v2"},
                                  card={"title": "Release notes", "url": "https://lab.example/v2"}))
        ask = answer_from(set())
        curate.curate(archive, NOW, token="T", ask=ask, pause=0)
        entry = json.loads(ask.calls[0]["messages"][-1]["content"])["posts"][0]
        self.assertEqual(entry["quoted"], "@lab: We released v2")
        self.assertEqual(entry["link"], "Release notes (lab.example)")

    def test_visible_and_hidden_lists(self):
        keep = post(1, "keep", curation={"keep": True, "why": "", "rule": curate.RULE})
        drop = post(2, "drop", curation={"keep": False, "why": "personal", "rule": curate.RULE})
        unjudged = post(3, "?")
        article = {"id": "a:1", "kind": "article"}
        self.assertEqual([i["id"] for i in curate.shown([keep, drop, unjudged, article])], ["x:1", "x:3", "a:1"])
        hidden = curate.hidden_summary([keep, drop, unjudged, article])
        self.assertEqual(hidden, [{"handle": "someone", "text": "drop", "why": "personal",
                                   "url": "https://x.com/someone/status/2"}])

    def test_merge_keeps_the_verdict_when_a_post_is_collected_again(self):
        archive = archive_of(post(1, "x", curation={"keep": False, "why": "joke", "rule": curate.RULE}))
        merge(archive, [post(1, "x")], NOW)
        self.assertEqual(archive["items"]["x:1"]["curation"]["why"], "joke")

    def test_merge_judges_again_when_the_text_was_edited(self):
        archive = archive_of(post(1, "x", curation={"keep": False, "why": "joke", "rule": curate.RULE}))
        merge(archive, [post(1, "edited text")], NOW)
        self.assertNotIn("curation", archive["items"]["x:1"])


if __name__ == "__main__":
    unittest.main()
