import unittest

from morning_feed.dates import iso, parse_date


class ParseDateTests(unittest.TestCase):
    def check(self, text, expected):
        parsed = parse_date(text)
        self.assertIsNotNone(parsed, text)
        self.assertEqual(iso(parsed), expected)

    def test_rfc822(self):
        self.check("Tue, 15 Dec 2026 22:35:52 +0000", "2026-12-15T22:35:52Z")

    def test_rfc822_with_offset_is_converted_to_utc(self):
        self.check("Tue, 15 Dec 2026 08:00:00 +0800", "2026-12-15T00:00:00Z")

    def test_rfc822_gmt(self):
        self.check("Sun, 05 Apr 2026 12:18:24 GMT", "2026-04-05T12:18:24Z")

    def test_iso_with_z(self):
        self.check("2026-12-15T10:37:01Z", "2026-12-15T10:37:01Z")

    def test_iso_with_offset_and_long_fraction(self):
        self.check("2026-12-15T10:37:01.123456789+08:00", "2026-12-15T02:37:01Z")

    def test_iso_without_zone_is_treated_as_utc(self):
        self.check("2026-12-15 10:37:01", "2026-12-15T10:37:01Z")

    def test_date_only(self):
        self.check("2026-12-15", "2026-12-15T00:00:00Z")

    def test_tweet_format(self):
        self.check("Thu Oct 17 09:30:41 +0000 2024", "2024-10-17T09:30:41Z")

    def test_garbage_returns_none(self):
        for text in ("", "   ", "not a date", None, "2026-13-45"):
            self.assertIsNone(parse_date(text), repr(text))


if __name__ == "__main__":
    unittest.main()
