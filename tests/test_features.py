import json
import re
import unittest
from datetime import datetime, timedelta, timezone

from morning_feed import features
from morning_feed.feeds import FeedError

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
URLS = {source["id"]: source["url"] for source in features.SOURCES}


def rss(*items):
    rows = "".join("<item><title>%s</title><link>%s</link><guid>%s</guid><pubDate>%s</pubDate>%s<description><![CDATA[%s]]></description></item>"
                   % (title, link, link, date, "".join("<category>%s</category>" % tag for tag in tags), html)
                   for title, link, date, html, tags in items)
    return ("<rss version='2.0'><channel><title>x</title>%s</channel></rss>" % rows).encode()


def release(version, html="<ul><li>Added a thing</li><li>Fixed a bug</li></ul>", date="Tue, 22 Dec 2026 10:00:00 GMT"):
    return (version, "https://code.claude.com/docs/en/changelog#" + version.replace(".", "-"), date, html, [])


ENTRY = b"""<a href="/changelog?stage=beta">Beta</a><h1 class="t">Two</h1><p class="lead">Lead.</p>
<dl><a href="/changelog?product=claude">Claude</a><a href="/changelog?product=claude-duet">Claude Duet</a></dl>
<article class="e"><img src="https://assets.claude.com/a.png"/><p>Body.</p></article><h2>Earlier updates</h2><a href="/changelog?product=claude-code">x</a>"""
API_ENTRY = b"""<h1>Api</h1><p>Lead.</p><a href="/changelog?product=claude-developer-platform">P</a><article><p>Body.</p></article>"""
LIST = b"""<span>Dec 22, 2026</span><h2><a href="/changelog/two">Two</a></h2><span>Dec 21, 2026</span><h2><a href="/changelog/api">Api</a></h2>"""


class Web:
    def __init__(self):
        self.pages = {
            URLS["claude"]: rss(("Two", "https://claude.com/changelog/two", "Tue, 22 Dec 2026 17:09:39 GMT", "", [])),
            URLS["claude-pages"]: LIST, "https://claude.com/changelog/two": ENTRY, "https://claude.com/changelog/api": API_ENTRY,
            URLS["claude-code"]: rss(release("2.1.2"), release("2.1.1")),
            URLS["claude-code-file"]: b"# Changelog\n\n## 2.1.2\n\n- Added a thing\n- Fixed a bug\n\n## 2.1.1\n\n- Fixed `x` ([docs](https://a.b))\n",
            URLS["grok-bot"]: rss(("Read aloud", "https://grok.com/product/bot/changelog#2026-12-18", "Fri, 18 Dec 2026 00:00:00 GMT",
                                   "<h3>New</h3><ul><li>Read aloud</li></ul><h3>Fixed</h3><ul><li>Calls</li></ul>", [])),
        }

    def __call__(self, url):
        if url not in self.pages:
            raise FeedError("HTTP 404")
        return self.pages[url]


def run(web, state=None, now=NOW):
    state = {} if state is None else state
    features.check(state, web, now, log=lambda *a: None, wait=0)
    return state


def page(state, notes=None, extra=None, now=NOW):
    return features.page_data(state, notes or {}, extra or [], now)


def ids(data):
    return [row["id"] for row in data["entries"]]


class ReadingTests(unittest.TestCase):
    def test_lines_in_lists_in_lists_name_their_area(self):
        self.assertEqual(features.blocks("<h2>Bug fixes</h2><ul><li>Chat<ul><li>Faster <b>search</b></li><li>New look</li></ul></li><li>Alone</li></ul>"),
                         [["h", "Bug fixes"], ["li", "Chat: Faster search"], ["li", "Chat: New look"], ["li", "Alone"]])

    def test_a_bold_line_is_a_heading_and_bold_words_are_not(self):
        self.assertEqual(features.blocks("<p><strong>General</strong></p><p>Say <strong>yes</strong></p>"), [["h", "General"], ["p", "Say yes"]])

    def test_the_heading_decides_then_the_first_word(self):
        new, other = features.sort_lines([["h", "New Features"], ["li", "Fixed layouts for tables"], ["h", "Bug Fixes"], ["li", "Added a missing check"],
                                          ["h", "Code"], ["li", "Added x"], ["li", "[VSCode] Added y"], ["li", "Self-hosted runner: Added z"], ["li", "Changed w"],
                                          ["h", "Full Changelog"], ["li", "#1 whatever"]], False)
        self.assertEqual(new, ["Fixed layouts for tables", "Added x", "[VSCode] Added y", "Self-hosted runner: Added z"])
        self.assertEqual(other, ["Added a missing check", "Changed w"])

    def test_lines_without_a_known_first_word(self):
        body = [["li", "/model shows new models"], ["li", "Fixed a crash"]]
        self.assertEqual(features.sort_lines(body, True), (["/model shows new models"], ["Fixed a crash"]))
        self.assertEqual(features.sort_lines(body, False), ([], ["/model shows new models", "Fixed a crash"]))

    def test_a_heading_with_only_sentences_is_a_feature(self):
        body = [["h", "Grok 4.7"], ["p", "Now in Expert mode."], ["p", "More."], ["h", "Bug fixes"], ["li", "Chat: x"]]
        self.assertEqual(features.sort_lines(body, True), (["Grok 4.7: Now in Expert mode."], ["Chat: x"]))

    def test_codex(self):
        rows = features.codex_feed(rss(
            ("Codex CLI Release: 0.180.0", "https://x.y/#1", "Wed, 23 Dec 2026 00:00:00 GMT", "<h2>New Features</h2><ul><li>Set effort</li></ul><h2>Changelog</h2><ul><li>#1 a</li></ul>", []),
            ("Codex app 26.1209", "https://x.y/#2", "Thu, 10 Dec 2026 00:00:00 GMT", "# Codex app 26.1209\n\n### New features\n\n- Choose **Collapse**\n  here.\n\n### Bug fixes\n- Typing\n", []),
            ("Chat and Work are now in one place", "https://x.y/#3", "Mon, 14 Dec 2026 00:00:00 GMT", "<p>One place.</p>", [])))
        self.assertEqual([(row["id"], row["tools"], row["kind"]) for row in rows], [
            ("codex-cli:0.180.0", ["codex"], "release"), ("codex:2026-12-10:codex-app-26-1209", ["codex"], "release"),
            ("codex:2026-12-14:chat-and-work-are-now-in-one-place", ["chatgpt"], "post")])
        self.assertEqual((rows[0]["new"], rows[0]["other"]), (["Set effort"], []))
        self.assertEqual((rows[1]["new"], rows[1]["other"]), (["Choose Collapse here."], ["Typing"]))

    def test_plain_text_that_lost_its_line_breaks(self):
        self.assertEqual(features.read_body("Turn it on in Settings.In Code Review, open it. Version 1.2 works.", "x"),
                         [["p", "Turn it on in Settings."], ["p", "In Code Review, open it. Version 1.2 works."]])

    def test_codex_test_versions_are_left_out(self):
        data = json.dumps([{"tag_name": tag, "html_url": "https://github.com/x", "published_at": "2026-12-23T00:00:00Z", "prerelease": early, "body": "## New Features\n- Set effort\n"}
                           for tag, early in (("rust-v0.181.0-alpha.2", True), ("rust-v0.180.0", False))]).encode()
        self.assertEqual([row["id"] for row in features.codex_releases(data)], ["codex-cli:0.180.0"])

    def test_openai_notes_for_the_api_only_are_left_out(self):
        rows = features.openai_notes(rss(("Fine-tuning ends", "https://o.c/#a", "Tue, 15 Dec 2026 00:00:00 GMT", "<p>x</p>", ["api"]),
                                         ("Email your dot", "https://o.c/#b", "Tue, 08 Dec 2026 00:00:00 GMT", "<p>x</p>", ["chatgpt"]),
                                         ("Something else", "https://o.c/#c", "Tue, 08 Dec 2026 00:00:00 GMT", "<p>x</p>", [])))
        self.assertEqual([row["left_out"] for row in rows], [True, False, False])


class CheckTests(unittest.TestCase):
    def test_an_entry_gets_its_products_from_its_own_page(self):
        data = page(run(Web()))
        two = next(row for row in data["entries"] if row["id"] == "claude:two")
        self.assertEqual((two["tools"], two["lead"], two["body"], two["image"], two["stage"], two["date"]),
                         (["claude", "claude-duet"], "Lead.", [["p", "Body."]], "https://assets.claude.com/a.png", "beta", "2026-12-22T17:09:39Z"))
        self.assertNotIn("claude:api", ids(data))   # for people who build on the API only

    def test_an_entry_whose_page_fails_shows_anyway_and_is_tried_again(self):
        web = Web()
        kept = web.pages.pop("https://claude.com/changelog/two")
        state = run(web)
        self.assertIn("claude:two", ids(page(state)))
        web.pages["https://claude.com/changelog/two"] = kept
        run(web, state)
        self.assertEqual(state["entries"]["claude:two"]["tools"], ["claude", "claude-duet"])

    def test_nothing_is_forgotten_when_a_changelog_drops_it_or_breaks(self):
        web = Web()
        state = run(web)
        before = set(ids(page(state)))
        web.pages[URLS["claude-code"]] = rss(release("2.1.3"), release("2.1.2"))
        web.pages[URLS["claude-code-file"]] = b"nothing here"
        del web.pages[URLS["grok-bot"]]
        run(web, state, NOW + timedelta(hours=1))
        after = page(state)
        self.assertEqual(set(ids(after)) - before, {"claude-code:2.1.3"})
        self.assertLessEqual(before, set(ids(after)))
        wrong = {row["id"] for row in after["sources"] if not row["ok"]}
        self.assertLessEqual({"claude-code-file", "grok-bot"}, wrong)
        self.assertNotIn("claude-code", wrong)

    def test_a_version_that_only_the_second_place_has_is_taken_from_there(self):
        web = Web()
        state = run(web)
        web.pages[URLS["claude-code-file"]] = b"## 2.1.3\n\n- Added more\n\n## 2.1.2\n\n- Added a thing\n"
        run(web, state, NOW + timedelta(hours=1))
        self.assertEqual(state["entries"]["claude-code:2.1.3"]["new"], ["Added more"])
        web.pages[URLS["claude-code"]] = rss(release("2.1.3", "<ul><li>Added more</li><li>Added even more</li></ul>", "Tue, 29 Dec 2026 12:10:00 GMT"), release("2.1.2"))
        run(web, state, NOW + timedelta(hours=2))
        entry = state["entries"]["claude-code:2.1.3"]
        self.assertEqual((entry["date"], len(entry["new"])), ("2026-12-29T12:10:00Z", 2))

    def test_a_changelog_that_moved_on_too_far_is_reported(self):
        web = Web()
        state = run(web)
        self.assertFalse(any(row["gap"] for row in page(state)["sources"]))
        web.pages[URLS["claude-code"]] = rss(*[release("2.1.%d" % n) for n in (19, 18, 17, 16, 15)])
        run(web, state, NOW + timedelta(days=3))
        self.assertEqual([row["id"] for row in page(state)["sources"] if row["gap"]], ["claude-code"])

    def test_a_source_that_answers_for_the_first_time_later_is_no_flood(self):
        web = Web()
        del web.pages[URLS["grok-bot"]]
        state = run(web)
        web.pages[URLS["grok-bot"]] = rss(*[("Old %d" % day, "https://grok.com/product/bot/changelog#2026-03-%02d" % day, "%02d Mar 2026 00:00:00 GMT" % day, "<ul><li>x</li></ul>", [])
                                            for day in range(28, 8, -1)])
        run(web, state, NOW + timedelta(hours=1))
        self.assertEqual(len([ident for ident in ids(page(state)) if ident.startswith("grok-bot")]), features.KEEP_ON_FIRST_RUN)


    def test_a_second_check_brings_back_nothing_old(self):
        web = Web()
        day = "%s 2026 10:00:00 GMT"
        web.pages[URLS["claude-code"]] = rss(*[release("2.1.%d" % n, date=day % ("20 Dec" if n > 27 else "20 Mar")) for n in range(30, 0, -1)])
        web.pages[URLS["claude-code-file"]] = "".join("## 2.1.%d\n\n- Added x\n\n" % n for n in range(30, 0, -1)).encode()
        web.pages[URLS["claude-pages"]] = LIST + b"""<span>Jan 5, 2026</span><h2><a href="/changelog/ancient">Ancient</a></h2>""" * 1
        state = run(web)
        first = page(state)
        self.assertEqual(len([ident for ident in ids(first) if ident.startswith("claude-code:")]), features.KEEP_ON_FIRST_RUN)
        for hours in (1, 2, 24 * 90):
            run(web, state, NOW + timedelta(hours=hours))
            self.assertEqual(sorted(ids(page(state))), sorted(ids(first)))
            self.assertEqual(features.unannounced(page(state), {}), [])


class PageTests(unittest.TestCase):
    def test_a_launch_in_two_changelogs_shows_once_under_its_first_name(self):
        def entry(ident, source, seen, tools):
            return {"id": ident, "source": source, "seen": seen, "tools": tools, "kind": "post", "title": "Chat and Work: one place", "url": "https://a.b", "date": "2026-12-14T00:00:00Z", "body": []}
        rows = features.visible([entry("codex:x", "codex", "2026-12-15T00:00:00Z", ["codex"]), entry("openai:y", "openai", "2026-12-14T00:00:00Z", ["chatgpt"])])
        self.assertEqual([(row["id"], sorted(row["tools"])) for row in rows], [("openai:y", ["chatgpt", "codex"])])

    def test_only_what_came_in_after_the_start_is_announced_and_only_once(self):
        web = Web()
        state = run(web)
        self.assertEqual(features.unannounced(page(state), {}), [])
        web.pages[URLS["claude-code"]] = rss(release("2.1.3"), release("2.1.2"))
        run(web, state, NOW + timedelta(hours=1))
        todo = features.unannounced(page(state), {})
        self.assertEqual([(row["id"], row["n"], row["new"]) for row in todo], [("claude-code:2.1.3", 1, ["Added a thing"])])
        notes = {"claude-code:2.1.3": {"note": "A thing.", "n": 1}}
        self.assertEqual(features.unannounced(page(state, notes), notes), [])
        web.pages[URLS["claude-code"]] = rss(release("2.1.3", "<ul><li>Added a thing</li><li>Added late</li></ul>"), release("2.1.2"))
        run(web, state, NOW + timedelta(hours=2))
        self.assertEqual([row["had"] for row in features.unannounced(page(state, notes), notes)], [1])

    def test_extras_need_a_tool_a_link_and_a_date(self):
        good = {"id": "Skydive Windows", "tools": ["chatgpt"], "title": "Skydive on Windows", "url": "https://x.com/a/status/1", "date": "2026-12-18", "text": "It works."}
        bad = [dict(good, tools=["other"]), dict(good, url="javascript:1"), dict(good, date="soon"), "text"]
        data = page(run(Web()), extra=[good] + bad)
        self.assertEqual([ident for ident in ids(data) if ident.startswith("extra:")], ["extra:skydive-windows"])

    def test_the_files_in_the_repository_are_right(self):
        with open(features.NOTES, encoding="utf-8") as file:
            notes = json.load(file)
        self.assertTrue(all(isinstance(note, dict) and isinstance(note.get("n"), int) and isinstance(note.get("note"), str) for note in notes.values()))
        with open(features.EXTRA, encoding="utf-8") as file:
            rows = json.load(file)
        self.assertEqual(len(features.extras(rows, NOW)), len(rows))

    def test_every_name_fits_the_card_and_every_drawing_exists(self):
        with open(features.NAMES, encoding="utf-8") as file:
            names = json.load(file)
        with open("morning_feed/template_new.html", encoding="utf-8") as file:
            scenes = set(re.findall(r"^      (\w+): function", file.read(), re.M))
        for key, words in names.items():
            with self.subTest(key):
                self.assertLessEqual(set(words), {"name", "line", "art", "inside", "grade", "why"})
                self.assertTrue(0 < len(words["name"]) <= 42 and 0 < len(words["line"]) <= 125)
                self.assertNotEqual("art" in words, words.get("inside", False))
                self.assertNotEqual("grade" in words, words.get("inside", False))
                self.assertIn(words.get("grade", "no"), features.GRADES)
                self.assertLessEqual(len(words.get("why", "")), 110)
                if words.get("grade") in ("yes", "maybe"):
                    self.assertTrue(words.get("why"))
                if "art" in words:
                    self.assertIn(words["art"].split(":")[0], scenes)
                    self.assertLessEqual(max(map(len, words["art"].split(":", 1)[1].split("~"))), 30)

    def test_a_feature_without_a_name_is_shown_and_listed_as_open(self):
        web = Web()
        state = run(web)
        everything = page(state)
        release = next(row for row in everything["entries"] if row.get("new"))
        key = release["id"] + "#" + release["new"][0][0]
        self.assertEqual(len(release["new"][0]), 2)
        self.assertIn(key, [row["key"] for row in features.unnamed(everything)])
        words = {"name": "A thing", "line": "What it does.", "art": "spark:Thing"}
        self.assertIn(key, [row["key"] for row in features.unnamed(features.page_data(state, {}, [], NOW, {key: words}))])   # no grade yet
        words.update(grade="yes", why="Looks great on screen.")
        named = features.page_data(state, {}, [], NOW, {key: words})
        line = next(row for row in named["entries"] if row["id"] == release["id"])["new"][0]
        self.assertEqual(line[2], words)
        self.assertNotIn(key, [row["key"] for row in features.unnamed(named)])


if __name__ == "__main__":
    unittest.main()
