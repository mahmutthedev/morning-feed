import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from morning_feed import previews

NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
QUIET = lambda *a: None


def page(image):
    return ('<html><head><meta property="og:image" content="%s"><meta name="description" content="About &amp; more"></head>' % image).encode()


class PreviewTests(unittest.TestCase):
    def test_reads_the_picture_a_page_names_for_itself(self):
        row = previews.read_page(page("/pic.jpg"), "https://a.example/story")
        self.assertEqual(row, {"image": "https://a.example/pic.jpg", "description": "About & more"})

    def test_only_https_pictures(self):
        for bad in ("http://a.example/p.jpg", "javascript:alert(1)", "data:image/png;base64,x"):
            self.assertIsNone(previews.read_page(page(bad), "https://a.example/story")["image"])
        self.assertIsNone(previews.read_page(b"\xff\xfe<not a page", "https://a.example/")["image"])

    def test_known_pages_are_not_read_again_and_failures_do_no_harm(self):
        asked = []

        def fetch(url, timeout):
            asked.append(url)
            if "bad" in url:
                raise OSError("no")
            return page("https://a.example/p.jpg")

        known = {"https://a.example/1": {"image": None, "read": "2026-12-01T00:00:00Z"}}
        cache = previews.refresh(known, ["https://a.example/1", "https://a.example/2", "https://bad.example/", None, "ftp://x"], fetch, NOW, QUIET)
        self.assertEqual(sorted(asked), ["https://a.example/2", "https://bad.example/"])
        self.assertEqual(sorted(cache), ["https://a.example/1", "https://a.example/2"])

    def test_old_pages_nobody_asks_for_are_forgotten(self):
        old = {"image": None, "read": (NOW - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        cache = previews.refresh({"https://a.example/old": old, "https://a.example/used": old}, ["https://a.example/used"], None, NOW, QUIET)
        self.assertEqual(list(cache), ["https://a.example/used"])

    def test_a_logo_used_on_every_page_is_not_a_picture(self):
        cache = {"https://a.example/%d" % n: {"image": "https://a.example/logo.png"} for n in range(3)}
        cache["https://b.example/1"] = {"image": "https://b.example/p.jpg"}
        self.assertEqual(previews.pictures(cache), {"https://b.example/1": "https://b.example/p.jpg"})

    def test_a_broken_file_is_an_empty_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "previews.json"
            self.assertEqual(previews.load(path), {})
            path.write_text("[1")
            self.assertEqual(previews.load(path), {})


if __name__ == "__main__":
    unittest.main()
