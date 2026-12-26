import json
import unittest

from morning_feed.site import embed_json, render_page

HOSTILE = "</script><script>alert(1)</script> & <img src=x onerror=alert(2)>   end"
OPEN_TAG = '<script id="feed-data" type="application/json">'


def page_data(**overrides):
    data = {
        "title": "Morning feed",
        "generated_at": "2026-12-16T06:00:00Z",
        "accounts": ["alpha_dev"],
        "items": [{"id": "x:1", "kind": "post", "section": "posts", "text": HOSTILE}],
        "report": {"feeds": [], "x": {"configured": False}},
    }
    data.update(overrides)
    return data


def embedded(html):
    start = html.index(OPEN_TAG) + len(OPEN_TAG)
    end = html.index("</script>", start)
    return json.loads(html[start:end])


class EmbedTests(unittest.TestCase):
    def test_no_markup_characters_and_round_trip(self):
        text = embed_json({"a": HOSTILE})
        for char in ("<", ">", "&", " ", " "):
            self.assertNotIn(char, text)
        self.assertEqual(json.loads(text), {"a": HOSTILE})


class RenderTests(unittest.TestCase):
    def test_data_round_trips_through_the_page(self):
        data = page_data()
        html = render_page(data)
        self.assertEqual(html.count('id="feed-data"'), 1)
        self.assertEqual(embedded(html), data)
        self.assertNotIn("__FEED_DATA__", html)
        self.assertNotIn("__PAGE_TITLE__", html)

    def test_hostile_content_never_appears_as_markup(self):
        html = render_page(page_data())
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<img src=x", html)

    def test_title_is_escaped(self):
        html = render_page(page_data(title="A <b> & c"))
        self.assertIn("<title>A &lt;b&gt; &amp; c</title>", html)

    def test_the_opportunities_view_may_only_load_its_numbers_from_the_repository(self):
        html = render_page(page_data())
        self.assertIn("connect-src 'self' https://raw.githubusercontent.com;", html)
        self.assertIn("/video-data/opportunities.json", html)

    def test_page_is_self_contained_and_not_indexed(self):
        html = render_page(page_data())
        self.assertTrue(html.lstrip().lower().startswith("<!doctype html>"))
        self.assertIn('name="robots" content="noindex', html)
        self.assertNotIn("<script src=", html)
        self.assertNotIn('rel="stylesheet"', html)

    def test_page_may_only_fetch_from_its_own_site(self):
        html = render_page(page_data())
        self.assertIn("connect-src 'self'", html)
        self.assertIn("default-src 'none'", html)


if __name__ == "__main__":
    unittest.main()
