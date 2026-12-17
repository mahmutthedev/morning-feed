import json
import statistics
import unittest
from datetime import datetime, timezone

from morning_feed.config import ConfigError, parse_channels
from morning_feed.youtube import (
    YouTubeError, collect_videos, parse_channel_page, parse_channel_rss, parse_count, parse_watch_page,
)

NOW = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)
AVATAR = "https://yt3.googleusercontent.com/abc=s900-c-k-c0x00ffffff-no-rj"


def vid(n):
    return "vid%08d" % n  # 11 characters, like a real video id


def header(subscribers="1.18 million subscribers, 662 videos"):
    return {"pageHeaderRenderer": {"content": {"pageHeaderViewModel": {"metadata": {"contentMetadataViewModel": {
        "metadataRows": [{"metadataParts": [
            {"text": {"content": "@nateherk"}},
            {"text": {"content": "1.18M subscribers"}, "accessibilityLabel": subscribers},
        ]}]}}}}}}


def renderer_page(count, name="Nick Saraev", channel_id="UCbo-KbSjJDG6JWQ_MTZ_rNA"):
    """A channel's Videos tab in the older shape: richItemRenderer > videoRenderer."""
    items = [{"richItemRenderer": {"content": {"videoRenderer": {
        "videoId": vid(n),
        "title": {"runs": [{"text": "Video number %d" % n}]},
        "publishedTimeText": {"simpleText": "%d days ago" % (n + 1)},
        "viewCountText": {"simpleText": "%s views" % format(1000 * (n + 1), ",")},
    }}}} for n in range(count)]
    items.append({"continuationItemRenderer": {"continuationEndpoint": {}}})
    data = {
        "header": {"c4TabbedHeaderRenderer": {"subscriberCountText": {"simpleText": "251K subscribers"}}},
        "metadata": {"channelMetadataRenderer": {"title": name, "externalId": channel_id,
                                                 "avatar": {"thumbnails": [{"url": AVATAR}]}}},
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [
            {"tabRenderer": {"title": "Home", "content": {}}},
            {"tabRenderer": {"title": "Videos", "selected": True, "content": {"richGridRenderer": {"contents": items}}}},
        ]}},
    }
    return ('<html><script nonce="x">var ytInitialData = %s;</script></html>' % json.dumps(data)).encode()


def lockup_page(count, views=None):
    """The newer shape: richItemRenderer > lockupViewModel."""
    views = views or ["%d thousand views" % (n + 5) for n in range(count)]
    items = [{"richItemRenderer": {"content": {"lockupViewModel": {
        "contentId": vid(n),
        "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
        "metadata": {"lockupMetadataViewModel": {
            "title": {"content": "Lockup video %d" % n},
            "metadata": {"contentMetadataViewModel": {"metadataRows": [{"metadataParts": [
                {"text": {"content": "5k"}, "accessibilityLabel": views[n]},
                {"text": {"content": "2 hr ago"}, "accessibilityLabel": "%d hours ago" % (n + 2)},
            ]}]}},
        }},
    }}}} for n in range(count)]
    data = {
        "header": header(),
        "metadata": {"channelMetadataRenderer": {"title": "Nate Herk | AI Automation", "externalId": "UC2ojq-nuP8ceeHqiroeKhBA",
                                                 "avatar": {"thumbnails": [{"url": AVATAR}]}}},
        "contents": {"richGridRenderer": {"contents": items}},
    }
    return ("<script>window[\"ytInitialData\"] = %s;</script>" % json.dumps(data)).encode()


def rss(count, channel_id="UCbo-KbSjJDG6JWQ_MTZ_rNA", start=0):
    entries = "".join(
        "<entry><yt:videoId>%s</yt:videoId><title>Feed video %d</title>"
        "<published>2026-12-%02dT10:00:00+00:00</published>"
        "<media:group><media:community><media:statistics views=\"%d\"/></media:community></media:group></entry>"
        % (vid(n), n, 16 - n, 77000 + n) for n in range(start, start + count))
    return ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/" '
            'xmlns:yt="http://www.youtube.com/xml/schemas/2015"><yt:channelId>%s</yt:channelId>'
            '<title>Nick Saraev</title>%s</feed>' % (channel_id, entries)).encode()


def watch_page(video_id):
    return ('<script>var ytInitialPlayerResponse = {"videoDetails":{"videoId":"%s","thumbnail":{"thumbnails":[]},"viewCount":"4321"},'
            '"microformat":{"playerMicroformatRenderer":{"uploadDate":"2026-11-01T08:00:00-07:00",'
            '"publishDate":"2026-11-01T08:00:00-07:00"}}};</script>' % video_id).encode()


CHANNEL = {"handle": "nicksaraev", "channel_id": "UCbo-KbSjJDG6JWQ_MTZ_rNA"}


class CountTests(unittest.TestCase):
    def test_counts(self):
        for text, number in [("12,345 views", 12345), ("5 thousand views", 5000), ("1.18 million subscribers", 1180000),
                             ("251K subscribers", 251000), ("5k", 5000), ("2.3M views", 2300000), ("1 view", 1),
                             ("No views", 0), ("1.2 billion views", 1200000000)]:
            self.assertEqual(parse_count(text), number, text)
        self.assertIsNone(parse_count("Streamed 2 days ago"))


class ParseTests(unittest.TestCase):
    def test_videos_tab_in_renderer_shape(self):
        page = parse_channel_page(renderer_page(25), NOW)
        self.assertEqual(page["name"], "Nick Saraev")
        self.assertEqual(page["channel_id"], "UCbo-KbSjJDG6JWQ_MTZ_rNA")
        self.assertEqual(page["subscribers"], 251000)
        self.assertEqual(page["avatar"], "https://yt3.googleusercontent.com/abc=s176-c-k-c0x00ffffff-no-rj")
        self.assertEqual(len(page["videos"]), 25)
        first = page["videos"][0]
        self.assertEqual((first["id"], first["title"], first["views"]), (vid(0), "Video number 0", 1000))
        self.assertEqual(first["published"], "2026-12-16T06:00:00Z")
        self.assertTrue(first["approx"])

    def test_videos_tab_in_lockup_shape(self):
        page = parse_channel_page(lockup_page(3), NOW)
        self.assertEqual([v["title"] for v in page["videos"]], ["Lockup video 0", "Lockup video 1", "Lockup video 2"])
        self.assertEqual([v["views"] for v in page["videos"]], [5000, 6000, 7000])
        self.assertEqual(page["videos"][1]["published"], "2026-12-17T03:00:00Z")
        self.assertEqual(page["name"], "Nate Herk | AI Automation")
        self.assertEqual(page["subscribers"], 1180000)

    def test_page_data_given_as_an_escaped_string(self):
        data = json.loads(lockup_page(2).decode().split(" = ", 1)[1].rsplit(";</script>", 1)[0])
        escaped = json.dumps(data).replace("{", "\\x7b").replace("}", "\\x7d").replace('"', '\\x22')
        page = parse_channel_page(("<script>var ytInitialData = '%s';</script>" % escaped).encode(), NOW)
        self.assertEqual([v["title"] for v in page["videos"]], ["Lockup video 0", "Lockup video 1"])

    def test_page_without_data_is_an_error(self):
        with self.assertRaises(YouTubeError):
            parse_channel_page(b"<html>Before you continue to YouTube</html>", NOW)

    def test_odd_ids_are_dropped_and_repeats_kept_once(self):
        data = {"contents": [
            {"videoRenderer": {"videoId": "bad id!", "title": {"simpleText": "x"}}},
            {"videoRenderer": {"videoId": vid(1), "title": {"simpleText": "One"}}},
            {"videoRenderer": {"videoId": vid(1), "title": {"simpleText": "One again"}}},
        ]}
        page = parse_channel_page(("var ytInitialData = %s;" % json.dumps(data)).encode(), NOW)
        self.assertEqual([v["id"] for v in page["videos"]], [vid(1)])

    def test_rss(self):
        page = parse_channel_rss(rss(15))
        self.assertEqual(len(page["videos"]), 15)
        first = page["videos"][0]
        self.assertEqual((first["title"], first["published"], first["views"]), ("Feed video 0", "2026-12-16T10:00:00Z", 77000))
        self.assertEqual(page["name"], "Nick Saraev")

    def test_watch_page(self):
        self.assertEqual(parse_watch_page(watch_page(vid(3))), {"published": "2026-11-01T15:00:00Z", "views": 4321})
        self.assertNotIn("published", parse_watch_page(b"<html>nothing</html>"))
        self.assertEqual(parse_watch_page(b"Sign in to confirm you're not a bot")["why"], "bot check")


class CollectTests(unittest.TestCase):
    def test_latest_twenty_with_exact_dates_views_and_outlier_scores(self):
        urls = []

        def fetch(url, timeout=20.0):
            urls.append(url)
            if "/@" in url:
                return renderer_page(30)
            if "feeds/" in url:
                return rss(15)
            return watch_page(url.rsplit("=", 1)[1])

        channels, status = collect_videos([CHANNEL], fetch, now=NOW, limit=20)
        self.assertEqual(urls[0], "https://www.youtube.com/@nicksaraev/videos")
        channel = channels[0]
        self.assertEqual(len(channel["videos"]), 20)
        self.assertEqual(channel["name"], "Nick Saraev")
        self.assertEqual(channel["subscribers"], 251000)
        self.assertTrue(channel["avatar"].startswith("https://yt3."))
        first = channel["videos"][0]
        self.assertEqual(first["url"], "https://www.youtube.com/watch?v=" + vid(0))
        self.assertEqual(first["thumb"], "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid(0))
        # The feed's exact date and view count win over the page's rounded ones.
        self.assertEqual(first["published"], "2026-12-16T10:00:00Z")
        self.assertEqual(first["views"], 77000)
        self.assertNotIn("approx", first)
        # Videos the feed doesn't have get their exact date from their own page.
        late = channel["videos"][17]
        self.assertEqual(late["published"], "2026-11-01T15:00:00Z")
        self.assertNotIn("approx", late)
        self.assertEqual(len([u for u in urls if "watch?v=" in u]), 5)
        # Outlier: views over the median of the channel's 20.
        middle = statistics.median(video["views"] for video in channel["videos"])
        self.assertEqual(first["outlier"], round(77000 / middle, 2))
        self.assertEqual(late["outlier"], round(4321 / middle, 2))
        self.assertTrue(status["ok"])
        self.assertEqual(status["per_channel"], {"nicksaraev": 20})

    def test_exact_dates_are_remembered(self):
        def fetch(url, timeout=20.0):
            if "/@" in url:
                return renderer_page(20)
            raise YouTubeError("HTTP 500")

        previous = [{"handle": "nicksaraev", "videos": [{"id": vid(19), "title": "x", "published": "2026-11-02T00:00:00Z"}]}]
        channels, _ = collect_videos([CHANNEL], fetch, previous=previous, now=NOW, limit=20)
        self.assertEqual(channels[0]["videos"][19]["published"], "2026-11-02T00:00:00Z")
        self.assertNotIn("approx", channels[0]["videos"][19])
        self.assertTrue(channels[0]["videos"][0]["approx"])

    def test_watch_pages_are_capped(self):
        count = []

        def fetch(url, timeout=20.0):
            if "/@" in url:
                return renderer_page(20)
            if "feeds/" in url:
                raise YouTubeError("HTTP 404")
            count.append(url)
            return watch_page(url.rsplit("=", 1)[1])

        _, status = collect_videos([CHANNEL], fetch, now=NOW, limit=20, max_watch_pages=7)
        self.assertEqual(len(count), 7)
        self.assertEqual(status["video_pages"]["dated"], 7)

    def test_stops_reading_video_pages_after_a_refusal(self):
        tried = []

        def fetch(url, timeout=20.0):
            if "/@" in url:
                return renderer_page(20)
            tried.append(url)
            raise YouTubeError("HTTP 429")

        _, status = collect_videos([CHANNEL], fetch, now=NOW, limit=20)
        self.assertEqual([u for u in tried if "watch" in u][1:], [])
        self.assertEqual(status["video_pages"]["why"], {"HTTP 429": 1})

    def test_falls_back_to_the_feed_when_the_page_fails(self):
        def fetch(url, timeout=20.0):
            if "/@" in url:
                raise YouTubeError("HTTP 429")
            if "feeds/" in url:
                self.assertIn("channel_id=UCbo-KbSjJDG6JWQ_MTZ_rNA", url)
                return rss(15)
            raise YouTubeError("HTTP 429")

        old = [{"id": vid(n), "title": "Older %d" % n, "published": "2026-11-%02dT00:00:00Z" % (30 - n), "views": 9, "outlier": 1.0}
               for n in range(10, 22)]
        previous = [{"handle": "nicksaraev", "avatar": AVATAR, "subscribers": 7, "videos": old}]
        channels, status = collect_videos([CHANNEL], fetch, previous=previous, now=NOW, limit=20)
        videos = channels[0]["videos"]
        # The feed's 15, then the last update's older ones to make up 20.
        self.assertEqual([v["id"] for v in videos], [vid(n) for n in range(20)])
        self.assertEqual(videos[0]["title"], "Feed video 0")
        self.assertEqual(videos[17]["title"], "Older 17")
        self.assertEqual((channels[0]["avatar"], channels[0]["subscribers"]), (AVATAR, 7))
        self.assertEqual(channels[0]["source"], "feed")
        self.assertTrue(status["ok"])

    def test_stops_reading_video_pages_after_a_bot_check(self):
        tried = []

        def fetch(url, timeout=20.0):
            if "/@" in url:
                return renderer_page(20)
            if "feeds/" in url:
                raise YouTubeError("HTTP 404")
            tried.append(url)
            return b"Sign in to confirm you're not a bot"

        _, status = collect_videos([CHANNEL], fetch, now=NOW, limit=20)
        self.assertEqual(len(tried), 1)
        self.assertEqual(status["video_pages"]["why"], {"bot check": 1})

    def test_keeps_last_list_when_everything_fails(self):
        def fetch(url, timeout=20.0):
            raise YouTubeError("could not connect")

        previous = [{"handle": "NickSaraev", "name": "Nick Saraev", "subscribers": 5, "videos": [{"id": vid(5), "title": "Old"}]}]
        channels, status = collect_videos([CHANNEL], fetch, previous=previous, now=NOW, limit=20)
        self.assertEqual(channels[0]["videos"][0]["title"], "Old")
        self.assertEqual(channels[0]["subscribers"], 5)
        self.assertTrue(channels[0]["error"].startswith("could not connect"))
        self.assertFalse(status["ok"])
        self.assertIn("nicksaraev", status["error"])

    def test_one_failing_channel_does_not_stop_the_rest(self):
        other = {"handle": "nateherk", "channel_id": None}

        def fetch(url, timeout=20.0):
            if "@nateherk" in url:
                return lockup_page(4)
            raise YouTubeError("HTTP 500")

        channels, status = collect_videos([CHANNEL, other], fetch, now=NOW, limit=20)
        self.assertEqual([len(c["videos"]) for c in channels], [0, 4])
        self.assertTrue(status["ok"])
        self.assertEqual(status["failed"], ["nicksaraev"])


class ChannelConfigTests(unittest.TestCase):
    def test_handles_and_links(self):
        channels = parse_channels([
            "@nicksaraev",
            {"handle": "https://www.youtube.com/@NateHerk/videos", "channel_id": "UC2ojq-nuP8ceeHqiroeKhBA"},
            "nicksaraev",
        ])
        self.assertEqual(channels, [
            {"handle": "nicksaraev", "channel_id": None},
            {"handle": "NateHerk", "channel_id": "UC2ojq-nuP8ceeHqiroeKhBA"},
        ])

    def test_bad_entries(self):
        for bad in (["has space"], [{"handle": "ok", "channel_id": "nope"}], "not a list", [3]):
            with self.assertRaises(ConfigError):
                parse_channels(bad)
