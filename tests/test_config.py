import json
import tempfile
import unittest
from pathlib import Path

from morning_feed.config import DEFAULT_SETTINGS, ConfigError, load_config, parse_accounts


class ParseAccountsTests(unittest.TestCase):
    def test_accepts_common_spellings(self):
        handles, rejected = parse_accounts(
            "theo\n@OpenAI\nhttps://x.com/AnthropicAI\n  twitter.com/MatthewBerman/?s=20 \n"
        )
        self.assertEqual(handles, ["theo", "OpenAI", "AnthropicAI", "MatthewBerman"])
        self.assertEqual(rejected, [])

    def test_ignores_comments_and_blank_lines(self):
        handles, rejected = parse_accounts("# people I picked\n\ntheo  # t3.gg\n\n")
        self.assertEqual(handles, ["theo"])
        self.assertEqual(rejected, [])

    def test_duplicates_keep_the_first_spelling(self):
        handles, _ = parse_accounts("OpenAI\nopenai\n@OPENAI\n")
        self.assertEqual(handles, ["OpenAI"])

    def test_invalid_lines_are_reported_not_fatal(self):
        handles, rejected = parse_accounts("theo.v3\nthis_handle_is_far_too_long\ntwo words\ntheo\n")
        self.assertEqual(handles, ["theo"])
        self.assertEqual(rejected, ["theo.v3", "this_handle_is_far_too_long", "two words"])


class LoadConfigTests(unittest.TestCase):
    def make(self, feeds, settings=None, accounts="theo\n"):
        root = Path(tempfile.mkdtemp())
        (root / "accounts.txt").write_text(accounts, encoding="utf-8")
        (root / "feeds.json").write_text(json.dumps(feeds), encoding="utf-8")
        if settings is not None:
            (root / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        return root

    def test_defaults_apply_without_settings_file(self):
        root = self.make([{"name": "A", "url": "https://a.example/feed", "section": "articles"}])
        config = load_config(root)
        self.assertEqual(config.accounts, ["theo"])
        self.assertEqual(config.settings["keep_days"], 14)
        self.assertEqual(config.settings["x"]["lookback_hours"], 36)
        self.assertEqual(config.feeds[0]["name"], "A")

    def test_settings_merge_over_defaults_including_nested(self):
        root = self.make(
            [{"name": "A", "url": "https://a.example/feed", "section": "briefing"}],
            settings={"keep_days": 7, "x": {"lookback_hours": 48}},
        )
        config = load_config(root)
        self.assertEqual(config.settings["keep_days"], 7)
        self.assertEqual(config.settings["x"]["lookback_hours"], 48)
        self.assertEqual(config.settings["x"]["actor"], DEFAULT_SETTINGS["x"]["actor"])
        self.assertEqual(DEFAULT_SETTINGS["x"]["lookback_hours"], 36, "defaults must not be mutated")

    def test_missing_accounts_file_means_no_accounts(self):
        root = self.make([{"name": "A", "url": "https://a.example/feed", "section": "articles"}])
        (root / "accounts.txt").unlink()
        self.assertEqual(load_config(root).accounts, [])

    def test_feed_needs_http_url(self):
        root = self.make([{"name": "A", "url": "ftp://a.example/feed", "section": "articles"}])
        with self.assertRaises(ConfigError):
            load_config(root)

    def test_feed_needs_known_section(self):
        root = self.make([{"name": "A", "url": "https://a.example/feed", "section": "other"}])
        with self.assertRaises(ConfigError):
            load_config(root)

    def test_page_sources_and_match_are_read(self):
        root = self.make([{"name": "P", "url": "https://a.example/s/", "section": "articles", "type": "page",
                           "links": "https://a.example/s/", "match": "AI"}])
        self.assertEqual(load_config(root).feeds[0], {"name": "P", "url": "https://a.example/s/", "section": "articles",
                                                      "type": "page", "links": "https://a.example/s/", "match": "AI"})

    def test_page_needs_links_and_match_must_compile(self):
        for extra in ({"type": "page"}, {"type": "other"}, {"match": "("}):
            root = self.make([dict({"name": "P", "url": "https://a.example/s/", "section": "articles"}, **extra)])
            with self.assertRaises(ConfigError):
                load_config(root)

    def test_broken_json_is_a_config_error(self):
        root = self.make([])
        (root / "feeds.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(root)


if __name__ == "__main__":
    unittest.main()
