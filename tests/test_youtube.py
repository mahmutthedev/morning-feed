import json
import unittest

from morning_feed.config import ConfigError, parse_channels
from morning_feed.youtube import (
    YouTubeError, collect_videos, parse_channel_page, parse_channel_rss,
)


def vid(n):
    return "vid%08d" % n  # 11 characters, like a real video id


def renderer_page(count, name="Nick Saraev", channel_id="UCbo-KbSjJDG6JWQ_MTZ_rNA"):
    """A channel's Videos tab in the older shape: richItemRenderer > videoRenderer."""
    items = [{"richItemRenderer": {"content": {"videoRenderer": {
        "videoId": vid(n),
        "title": {"runs": [{"text": "Video number %d" % n}]},
        "publishedTimeText": {"simpleText": "%d days ago" % n},
    }}}} for n in range(count)]
    items.append({"continuationItemRenderer": {"continuationEndpoint": {}}})
    data = {
        "metadata": {"channelMetadataRenderer": {"title": name, "externalId": channel_id}},
        "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [
            {"tabRenderer": {"title": "Home", "content": {}}},
            {"tabRenderer": {"title": "Videos", "selected": True, "content": {"richGridRenderer": {"contents": items}}}},
        ]}},
    }
    return ('<html><script nonce="x">var ytInitialData = %s;</script></html>' % json.dumps(data)).encode()


def lockup_page(count):
    """The newer shape: richItemRenderer > lockupViewModel."""
    items = [{"richItemRenderer": {"content": {"lockupViewModel": {
        "contentId": vid(n),
        "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
        "metadata": {"lockupMetadataViewModel": {"title": {"content": "Lockup video %d" % n}}},
    }}}} for n in range(count)]
    data = {
        "metadata": {"channelMetadataRenderer": {"title": "Nate Herk | AI Automation", "externalId": "UC2ojq-nuP8ceeHqiroeKhBA"}},
        "contents": {"richGridRenderer": {"contents": items}},
    }
    return ("<script>window[\"ytInitialData\"] = %s;</script>" % json.dumps(data)).encode()


def rss(count, channel_id="UCbo-KbSjJDG6JWQ_MTZ_rNA"):
    entries = "".join(
        "<entry><yt:videoId>%s</yt:videoId><title>Feed video %d</title>"
        "<published>2026-12-%02dT10:00:00+00:00</published></entry>" % (vid(n), n, 15 - n)
        for n in range(count))
    return ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" '
            'xmlns:yt="http://www.youtube.com/xml/schemas/2015"><yt:channelId>%s</yt:channelId>'
            '<title>Nick Saraev</title>%s</feed>' % (channel_id, entries)).encode()


CHANNEL = {"handle": "nicksaraev", "channel_id": "UCbo-KbSjJDG6JWQ_MTZ_rNA"}


class ParseTests(unittest.TestCase):
    def test_videos_tab_in_renderer_shape(self):
        page = parse_channel_page(renderer_page(25))
        self.assertEqual(page["name"], "Nick Saraev")
        self.assertEqual(page["channel_id"], "UCbo-KbSjJDG6JWQ_MTZ_rNA")
        self.assertEqual(len(page["videos"]), 25)
        self.assertEqual(page["videos"][0], {"id": vid(0), "title": "Video number 0", "ago": "0 days ago"})

    def test_videos_tab_in_lockup_shape(self):
        page = parse_channel_page(lockup_page(3))
        self.assertEqual([v["title"] for v in page["videos"]], ["Lockup video 0", "Lockup video 1", "Lockup video 2"])
        self.assertEqual(page["name"], "Nate Herk | AI Automation")

    def test_page_without_data_is_an_error(self):
        with self.assertRaises(YouTubeError):
            parse_channel_page(b"<html>Before you continue to YouTube</html>")

    def test_odd_ids_are_dropped_and_repeats_kept_once(self):
        data = {"contents": [
            {"videoRenderer": {"videoId": "bad id!", "title": {"simpleText": "x"}}},
            {"videoRenderer": {"videoId": vid(1), "title": {"simpleText": "One"}}},
            {"videoRenderer": {"videoId": vid(1), "title": {"simpleText": "One again"}}},
        ]}
        page = parse_channel_page(("var ytInitialData = %s;" % json.dumps(data)).encode())
        self.assertEqual([v["id"] for v in page["videos"]], [vid(1)])

    def test_rss(self):
        page = parse_channel_rss(rss(15))
        self.assertEqual(len(page["videos"]), 15)
        self.assertEqual(page["videos"][0]["title"], "Feed video 0")
        self.assertEqual(page["videos"][0]["published"], "2026-12-15T10:00:00Z")
        self.assertEqual(page["name"], "Nick Saraev")


class CollectTests(unittest.TestCase):
    def test_keeps_the_latest_twenty_from_the_videos_tab(self):
        urls = []

        def fetch(url, timeout=20.0):
            urls.append(url)
            return renderer_page(30) if "/@" in url else rss(15)

        channels, status = collect_videos([CHANNEL], fetch, limit=20)
        self.assertEqual(urls[0], "https://www.youtube.com/@nicksaraev/videos")
        channel = channels[0]
        self.assertEqual(len(channel["videos"]), 20)
        self.assertEqual(channel["name"], "Nick Saraev")
        self.assertEqual(channel["url"], "https://www.youtube.com/@nicksaraev")
        first = channel["videos"][0]
        self.assertEqual(first["url"], "https://www.youtube.com/watch?v=" + vid(0))
        self.assertEqual(first["thumb"], "https://i.ytimg.com/vi/%s/hqdefault.jpg" % vid(0))
        # the feed adds exact dates where it knows them
        self.assertEqual(first["published"], "2026-12-15T10:00:00Z")
        self.assertTrue(status["ok"])
        self.assertEqual(status["per_channel"], {"nicksaraev": 20})

    def test_falls_back_to_the_feed_when_the_page_fails(self):
        def fetch(url, timeout=20.0):
            if "/@" in url:
                raise YouTubeError("HTTP 429")
            self.assertIn("channel_id=UCbo-KbSjJDG6JWQ_MTZ_rNA", url)
            return rss(15)

        channels, status = collect_videos([CHANNEL], fetch, limit=20)
        self.assertEqual(len(channels[0]["videos"]), 15)
        self.assertEqual(channels[0]["source"], "feed")
        self.assertTrue(status["ok"])

    def test_keeps_last_list_when_everything_fails(self):
        def fetch(url, timeout=20.0):
            raise YouTubeError("could not connect")

        previous = [{"handle": "NickSaraev", "name": "Nick Saraev", "videos": [{"id": vid(5), "title": "Old"}]}]
        channels, status = collect_videos([CHANNEL], fetch, previous=previous, limit=20)
        self.assertEqual(channels[0]["videos"][0]["title"], "Old")
        self.assertTrue(channels[0]["error"].startswith("could not connect"))
        self.assertFalse(status["ok"])
        self.assertIn("nicksaraev", status["error"])

    def test_one_failing_channel_does_not_stop_the_rest(self):
        other = {"handle": "nateherk", "channel_id": None}

        def fetch(url, timeout=20.0):
            if "nateherk" in url:
                return lockup_page(4)
            raise YouTubeError("HTTP 500")

        channels, status = collect_videos([CHANNEL, other], fetch, limit=20)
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
