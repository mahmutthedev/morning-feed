import unittest
from datetime import datetime, timezone
from pathlib import Path

from morning_feed.feeds import FeedError, collect_feeds, parse_feed, parse_page, strip_html

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
RSS_FEED = {"name": "Example Lab", "url": "https://lab.example/rss.xml", "section": "articles"}
ATOM_FEED = {"name": "Example Blog", "url": "https://blog.example/atom/", "section": "briefing"}


def rss_items():
    return parse_feed((FIXTURES / "rss.xml").read_bytes(), RSS_FEED, NOW)


def atom_items():
    return parse_feed((FIXTURES / "atom.xml").read_bytes(), ATOM_FEED, NOW)


class StripHtmlTests(unittest.TestCase):
    def test_removes_tags_scripts_and_decodes_entities(self):
        text = strip_html("<p>A <b>short</b> note about&nbsp;it. <script>alert(1)</script>More &amp; more.</p>")
        self.assertEqual(text, "A short note about it. More & more.")

    def test_plain_text_passes_through(self):
        self.assertEqual(strip_html("  already   plain \n text "), "already plain text")


class RssTests(unittest.TestCase):
    def test_item_maps_to_article_shape(self):
        item = rss_items()[0]
        self.assertEqual(item["kind"], "article")
        self.assertEqual(item["section"], "articles")
        self.assertEqual(item["source"], "Example Lab")
        self.assertEqual(item["title"], "Model & tools update")
        self.assertEqual(item["url"], "https://lab.example/news/model-update")
        self.assertEqual(item["published"], "2026-12-15T09:00:00Z")
        self.assertEqual(item["summary"], "A short note about the update. More text.")
        self.assertRegex(item["id"], r"^a:[0-9a-f]{16}$")

    def test_relative_link_resolves_and_content_is_the_fallback_summary(self):
        item = [i for i in rss_items() if i["title"].startswith("Older")][0]
        self.assertEqual(item["url"], "https://lab.example/news/older")
        self.assertEqual(item["summary"], "Body only in content.")

    def test_item_without_date_has_no_published(self):
        item = [i for i in rss_items() if i["title"] == "No date here"][0]
        self.assertIsNone(item["published"])

    def test_non_http_link_drops_the_item(self):
        self.assertEqual([i["title"] for i in rss_items() if i["title"] == "Bad link"], [])
        self.assertEqual(len(rss_items()), 3)

    def test_ids_are_stable_and_differ_between_feeds(self):
        self.assertEqual([i["id"] for i in rss_items()], [i["id"] for i in rss_items()])
        other = parse_feed((FIXTURES / "rss.xml").read_bytes(), dict(RSS_FEED, name="Another"), NOW)
        self.assertNotEqual(rss_items()[0]["id"], other[0]["id"])

    def test_long_summary_is_cut_on_a_word(self):
        body = " ".join(["word%d" % n for n in range(200)])
        xml = (
            "<rss><channel><item><title>T</title><link>https://a.example/1</link>"
            "<description>%s</description></item></channel></rss>" % body
        ).encode()
        summary = parse_feed(xml, RSS_FEED, NOW)[0]["summary"]
        self.assertLessEqual(len(summary), 280)
        self.assertTrue(summary.endswith("…"))
        self.assertIn(summary[:-1].rstrip().split(" ")[-1], body.split(" "))


class AtomTests(unittest.TestCase):
    def test_alternate_link_published_date_and_html_title(self):
        item = atom_items()[0]
        self.assertEqual(item["url"], "https://blog.example/2026/entry-one")
        self.assertEqual(item["published"], "2026-12-15T12:30:00Z")
        self.assertEqual(item["title"], "Atom entry one")
        self.assertEqual(item["summary"], "Summary text.")
        self.assertEqual(item["section"], "briefing")

    def test_updated_is_used_when_published_is_missing(self):
        item = atom_items()[1]
        self.assertEqual(item["published"], "2026-12-14T08:00:00Z")
        self.assertEqual(item["summary"], "Content text.")


def one_item(inner, feed=RSS_FEED):
    xml = (
        '<rss xmlns:media="http://search.yahoo.com/mrss/" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        "<channel><item><title>T</title><link>https://a.example/1</link>%s</item></channel></rss>" % inner
    ).encode()
    return parse_feed(xml, feed, NOW)[0]


class ImageTests(unittest.TestCase):
    def test_media_thumbnail(self):
        item = one_item('<media:thumbnail url="https://img.example/thumb.jpg"/>')
        self.assertEqual(item["image"], "https://img.example/thumb.jpg")

    def test_media_content_image(self):
        item = one_item('<media:content url="https://img.example/big.png" medium="image"/>')
        self.assertEqual(item["image"], "https://img.example/big.png")

    def test_image_enclosure_but_not_audio(self):
        self.assertEqual(
            one_item('<enclosure url="https://img.example/cover.jpg" type="image/jpeg" length="1"/>')["image"],
            "https://img.example/cover.jpg",
        )
        self.assertIsNone(one_item('<enclosure url="https://a.example/show.mp3" type="audio/mpeg"/>')["image"])

    def test_first_picture_in_the_body(self):
        body = "<description><![CDATA[<p>Hi</p><img width=\"1\" height=\"1\" src=\"https://t.example/pixel.gif\">" \
               "<img alt=\"x\" src=\"/pictures/first.jpg\"><img src=\"https://img.example/second.jpg\">]]></description>"
        feed = dict(RSS_FEED, url="https://lab.example/rss.xml")
        self.assertEqual(one_item(body, feed)["image"], "https://lab.example/pictures/first.jpg")

    def test_only_https_pictures_are_kept(self):
        self.assertIsNone(one_item('<media:thumbnail url="http://img.example/thumb.jpg"/>')["image"])
        self.assertIsNone(one_item('<media:thumbnail url="javascript:alert(1)"/>')["image"])

    def test_no_picture_means_none(self):
        self.assertIsNone(one_item("<description>Just words</description>")["image"])


class TechmemeTests(unittest.TestCase):
    def test_the_article_behind_the_entry_is_kept_without_its_sharing_token(self):
        xml = b"""<rss version="2.0"><channel><item><title>A story (Someone/Outlet)</title><link>http://www.techmeme.com/261221/p1#a1</link>
        <description><![CDATA[<a href="https://news.example/a?token=secret"><img src="http://www.techmeme.com/261221/i1.jpg"></a>
        <a href="http://www.techmeme.com/261221/p1#a1">#</a> <a href="https://news.example/a?token=secret">A story</a>]]></description>
        </item></channel></rss>"""
        item = parse_feed(xml, dict(RSS_FEED, name="Techmeme"), NOW)[0]
        self.assertEqual(item["original"], "https://news.example/a")
        self.assertEqual(item["image"], "https://www.techmeme.com/261221/i1.jpg")
        self.assertIn("techmeme.com", item["url"])

    def test_other_feeds_have_no_original(self):
        self.assertNotIn("original", parse_feed((FIXTURES / "rss.xml").read_bytes(), RSS_FEED, NOW)[0])


class SafetyTests(unittest.TestCase):
    def test_entity_declarations_are_refused(self):
        bomb = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><rss><channel/></rss>'
        with self.assertRaises(FeedError):
            parse_feed(bomb, RSS_FEED, NOW)

    def test_malformed_xml_is_a_feed_error(self):
        with self.assertRaises(FeedError):
            parse_feed(b"<html><body>Access denied", RSS_FEED, NOW)

    def test_leading_whitespace_and_bom_are_tolerated(self):
        data = b"\xef\xbb\xbf\n  " + (FIXTURES / "atom.xml").read_bytes()
        self.assertEqual(len(parse_feed(data, ATOM_FEED, NOW)), 2)


class CollectTests(unittest.TestCase):
    def test_one_failing_feed_does_not_stop_the_others(self):
        def fetch(url, timeout=20.0):
            if "lab.example" in url:
                raise FeedError("HTTP 403")
            return (FIXTURES / "atom.xml").read_bytes()

        items, statuses = collect_feeds([RSS_FEED, ATOM_FEED], NOW, fetch=fetch)
        self.assertEqual(len(items), 2)
        by_name = {s["name"]: s for s in statuses}
        self.assertFalse(by_name["Example Lab"]["ok"])
        self.assertIn("403", by_name["Example Lab"]["error"])
        self.assertTrue(by_name["Example Blog"]["ok"])
        self.assertEqual(by_name["Example Blog"]["items"], 2)
        self.assertIsNone(by_name["Example Blog"]["error"])

    def test_unexpected_errors_are_reported_too(self):
        def fetch(url, timeout=20.0):
            raise OSError("connection reset")

        items, statuses = collect_feeds([RSS_FEED], NOW, fetch=fetch)
        self.assertEqual(items, [])
        self.assertIn("connection reset", statuses[0]["error"])

    def test_max_items_keeps_the_newest(self):
        def fetch(url, timeout=20.0):
            return (FIXTURES / "rss.xml").read_bytes()

        items, _ = collect_feeds([RSS_FEED], NOW, max_items=1, fetch=fetch)
        self.assertEqual([i["title"] for i in items], ["Model & tools update"])


if __name__ == "__main__":
    unittest.main()


PAGE = {"name": "Lab Safety", "section": "articles", "type": "page",
        "url": "https://lab.example/safety/", "links": "https://lab.example/safety/"}
PAGE_HTML = b"""<html><body><nav><a href="/safety/">Research and releases</a><a href="/about/">About</a></nav>
<a href="/safety/goal-drift/"><div>Dec 20, 2026</div><h3>Unexpected goal drift</h3></a>
<a href="/safety/goal-drift/">Read more</a>
<a href="https://lab.example/safety/older-report/#top">Older report</a>
<script>var a = '<a href="/safety/hidden/">x</a>';</script></body></html>"""


class PageTests(unittest.TestCase):
    def test_links_under_the_prefix_become_articles(self):
        items = parse_page(PAGE_HTML, PAGE, NOW)
        self.assertEqual([(i["url"], i["title"], i["published"]) for i in items], [
            ("https://lab.example/safety/goal-drift/", "Unexpected goal drift", "2026-12-20T00:00:00Z"),
            ("https://lab.example/safety/older-report/", "Older report", None),
        ])
        self.assertNotIn("from_page", items[0])
        self.assertTrue(items[1]["from_page"])

    def test_a_card_without_a_heading_loses_its_date_and_read_time_from_the_title(self):
        html = (b'<a href="/safety/getting-the-most-out-of-opus-5-6/"><span>Featured</span><span>Playbooks</span>'
                b'<span>Dec 21, 2026</span><span>16 minutes</span> Getting the most out of Opus 5.6 <span>Addy Osmani</span></a>')
        items = parse_page(html, PAGE, NOW)
        self.assertEqual((items[0]["title"], items[0]["published"]),
                         ("Getting the most out of Opus 5.6", "2026-12-21T00:00:00Z"))

    def test_a_page_without_matching_links_is_an_error(self):
        with self.assertRaises(FeedError):
            parse_page(b"<html><a href='/about/'>About</a></html>", PAGE, NOW)

    def test_pages_go_through_collect_feeds(self):
        items, statuses = collect_feeds([PAGE], NOW, fetch=lambda url, timeout=20.0: PAGE_HTML)
        self.assertTrue(statuses[0]["ok"])
        self.assertEqual(statuses[0]["items"], 2)


class MatchTests(unittest.TestCase):
    def test_match_keeps_only_entries_whose_title_or_summary_fits(self):
        feed = dict(RSS_FEED, match=r"\bAI\b|OpenAI|xyz-not-there")
        items, statuses = collect_feeds([feed], NOW, fetch=lambda url, timeout=20.0: (
            b"<rss><channel><item><title>OpenAI report</title><link>https://n.example/1</link></item>"
            b"<item><title>Bond sale</title><link>https://n.example/2</link></item></channel></rss>"))
        self.assertEqual([i["title"] for i in items], ["OpenAI report"])
        self.assertEqual(statuses[0]["items"], 1)


class DigestTests(unittest.TestCase):
    def test_a_days_entries_become_one_article(self):
        feed = dict(RSS_FEED, digest=True)
        xml = (b"<rss><channel>"
               b"<item><title>One</title><link>https://c.example/log/one</link><pubDate>Mon, 14 Dec 2026 10:00:00 GMT</pubDate></item>"
               b"<item><title>Two</title><link>https://c.example/log/two</link><pubDate>Mon, 14 Dec 2026 09:00:00 GMT</pubDate></item>"
               b"<item><title>Three</title><link>https://c.example/log/three</link><pubDate>Mon, 14 Dec 2026 08:00:00 GMT</pubDate></item>"
               b"<item><title>Solo</title><link>https://c.example/log/solo</link><pubDate>Sun, 13 Dec 2026 08:00:00 GMT</pubDate></item>"
               b"</channel></rss>")
        items, statuses = collect_feeds([feed], NOW, fetch=lambda url, timeout=20.0: xml)
        self.assertEqual([(i["title"], i["url"]) for i in items], [
            ("3 updates, 14 Dec: One; Two and 1 more", "https://c.example/log/#2026-12-14"),
            ("Solo", "https://c.example/log/solo"),
        ])
        self.assertEqual(items[0]["summary"], "One · Two · Three")
        self.assertEqual(items[0]["published"], "2026-12-14T10:00:00Z")
