import json
import tempfile
import unittest
from pathlib import Path

from morning_feed import add_channels
from morning_feed.youtube import YouTubeError

ROOT = Path(__file__).resolve().parent.parent
ID = "UC" + "a" * 22


def page(name="Greg Isenberg", channel_id=ID, handle="gregisenberg"):
    data = {"metadata": {"channelMetadataRenderer": {"title": name, "externalId": channel_id, "vanityChannelUrl": "http://www.youtube.com/@" + handle}}, "contents": {}}
    return ("<script>var ytInitialData = %s;</script>" % json.dumps(data)).encode()


class ReadTest(unittest.TestCase):
    def test_reads_links_and_handles_however_they_are_written(self):
        text = "Add YouTuber: @GregIsenberg, https://www.youtube.com/@AIJasonZ/videos?x=1\nyoutube.com/channel/%s and @gregisenberg" % ID
        self.assertEqual(add_channels.wanted(text), ["@GregIsenberg", "@AIJasonZ", "channel/" + ID])

    def test_other_text_is_not_a_channel(self):
        self.assertEqual(add_channels.wanted("Add YouTuber: $(rm -rf /) me@mail.com https://evil.example/@someone `x`"), [])


class AddTest(unittest.TestCase):
    def add(self, asked, fetch, have='[\n  {"handle": "old", "channel_id": "UCbbbbbbbbbbbbbbbbbbbbbb"}\n]\n'):
        root = Path(tempfile.mkdtemp())
        (root / "youtube.json").write_text(have, encoding="utf-8")
        said = add_channels.add(root, asked, fetch)
        return json.loads((root / "youtube.json").read_text(encoding="utf-8")), said

    def test_a_channel_that_exists_is_added_under_its_own_handle(self):
        rows, said = self.add(["@GREGISENBERG"], lambda url: page())
        self.assertEqual(rows[-1], {"handle": "gregisenberg", "channel_id": ID})
        self.assertIn("Greg Isenberg", said)

    def test_a_listed_channel_is_not_added_twice(self):
        for asked in ("@Old", "@renamed"):
            rows, said = self.add([asked], lambda url: page("Old", "UCbbbbbbbbbbbbbbbbbbbbbb", "old"))
            self.assertEqual(len(rows), 1)
            self.assertIn("already", said)

    def test_a_channel_that_does_not_load_is_said_and_not_added(self):
        def fetch(url):
            raise YouTubeError("HTTP 404")
        rows, said = self.add(["@nobody"], fetch)
        self.assertEqual(len(rows), 1)
        self.assertIn("@nobody", said)

    def test_a_name_with_markup_cannot_mention_anyone(self):
        _, said = self.add(["@x"], lambda url: page("@octocat [a](http://x)"))
        self.assertNotIn("@octocat", said)
        self.assertNotIn("](", said)


class WorkflowTest(unittest.TestCase):
    def test_only_the_owner_can_add_and_the_text_never_becomes_code(self):
        text = (ROOT / ".github" / "workflows" / "add-youtuber.yml").read_text()
        self.assertIn("github.event.issue.user.login == github.repository_owner", text)
        for line in text.splitlines():
            if "github.event.issue.title" in line or "github.event.issue.body" in line:
                self.assertTrue(line.strip().startswith(("TITLE:", "BODY:", "startsWith(")), line)
