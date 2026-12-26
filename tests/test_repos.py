import json
import unittest
from datetime import datetime, timedelta, timezone

from morning_feed import repos

NOW = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)   # noon in Pacific time
T = NOW.timestamp()


def made(name="a/llm-tool", created="2026-01-01T00:00:00Z", stars=10000, today=10, days=None, **more):
    """A repository with a flat history of 20 stars a day, apart from the days given by how long ago they were."""
    history = {}
    for back in range(0, 75):
        day = repos.star_day(T) - timedelta(days=back)
        if day.isoformat() >= created[:10]:
            history[day.isoformat()] = (days or {}).get(back, today if back == 0 else 20)
    return dict({"name": name, "about": "An LLM tool", "stars": stars, "forks": 900, "created": created, "topics": [],
                 "history": {"at": T, "stars": stars, "days": history}, "counts": [[T, stars]]}, **more)


class Finding(unittest.TestCase):
    def test_repo_name(self):
        self.assertEqual(repos.repo_name("https://github.com/a/b.git"), "a/b")
        self.assertEqual(repos.repo_name("https://github.com/a/b/tree/main?x=1"), "a/b")
        self.assertIsNone(repos.repo_name("https://github.com/sponsors/b"))
        self.assertIsNone(repos.repo_name("https://example.com/a/b"))

    def test_trending_reads_the_heading_not_the_other_links(self):
        page = '<article class="Box-row"><a href="/sponsors/x">S</a><h2 class="h3"><a data-x="1"\n href="/a/b" class="Link">a / b</a></h2></article>'
        self.assertEqual(repos.trending_names(page * 2), ["a/b"])

    def test_is_ai(self):
        def ai(name="x/y", about="", topics=()):
            return repos.is_ai({"name": name, "about": about, "topics": list(topics)})
        self.assertTrue(ai(about="Terminal for AI agents"))
        self.assertTrue(ai(topics=["claude-code"]))
        self.assertTrue(ai(name="x/awesome-llm-apps"))
        self.assertFalse(ai(about="A window switcher for Windows 11 that said hello to rain"))
        self.assertFalse(ai(about="Codex jailbreak prompts", topics=["llm"]))


class Growth(unittest.TestCase):
    def test_flat(self):
        grown = repos.growth(made(), T)
        self.assertEqual((grown["day"], grown["day_before"], grown["week"], grown["week_before"]), (20, 20, 140, 140))
        self.assertEqual(grown["month"], 600)
        self.assertAlmostEqual(grown["month_before"], 600, delta=1)   # one of those days has 25 hours

    def test_counts_since_the_history_are_included(self):
        repo = made(stars=10300)
        repo["history"].update(at=T - 2 * 3600, stars=10000)
        repo["counts"] = [[T - 2 * 3600, 10000], [T, 10300]]
        self.assertGreaterEqual(repos.growth(repo, T)["day"], 300)

    def test_a_young_repository_has_no_earlier_stretch(self):
        repo = made(created="2026-12-24T12:00:00Z", stars=5500, today=100, days={0: 100, 1: 2600, 2: 2800})
        grown = repos.growth(repo, T)
        self.assertEqual(grown["week"], 5500)
        self.assertIsNone(grown["week_before"])
        self.assertIsNotNone(grown["day_before"])

    def test_removed_stars_never_give_negative_growth(self):
        repo = made(stars=9000)
        repo["counts"] = [[T - 5 * 3600, 9100], [T, 9000]]
        self.assertGreaterEqual(repos.growth(repo, T)["day"], 0)

    def test_without_history_nothing_is_claimed(self):
        repo = made()
        del repo["history"]
        grown = repos.growth(repo, T)
        self.assertIsNone(grown["week"])
        self.assertIsNone(repos.blowing_up(repo, grown, T))


class BlowingUp(unittest.TestCase):
    def check(self, repo):
        return repos.blowing_up(repo, repos.growth(repo, T), T)

    def test_a_usual_day_is_not(self):
        self.assertIsNone(self.check(made()))

    def test_a_big_repository_on_its_usual_day_is_not(self):
        self.assertIsNone(self.check(made(stars=200000, today=300, days={back: 600 for back in range(0, 75)})))

    def test_a_jump_is(self):
        blow = self.check(made(today=400, days={0: 400, 1: 300}))
        self.assertEqual(blow["usual"], 20)
        self.assertGreater(blow["times"], 20)

    def test_a_new_one_is(self):
        self.assertTrue(self.check(made(created="2026-12-24T12:00:00Z", stars=1000, days={0: 400, 1: 500, 2: 100}))["new"])

    def test_one_that_has_cooled_down_is_not(self):
        self.assertIsNone(self.check(made(today=200, days={0: 200, 1: 400, 2: 900, 3: 9000})))

    def test_a_jump_in_the_last_two_hours_is_seen_early(self):
        repo = made(stars=10080, today=90)
        repo["counts"] = [[T - 2 * 3600, 10000], [T, 10080]]
        blow = self.check(repo)
        self.assertEqual((blow["hours"], blow["stars"]), (2.0, 80))


class Summaries(unittest.TestCase):
    def test_readme_start(self):
        text = '<p align="center"><img src="x"></p>\n\n[![CI](https://a/b.svg)](https://a/b)\n# Tool\n\nA [fast](https://x/y) **thing**.\n'
        self.assertEqual(repos.readme_start(text), "Tool A fast thing.")

    def test_what_has_no_summary_is_listed_with_its_readme_blowing_up_first(self):
        rows = [{"name": "A/one", "about": "", "stars": 1}, {"name": "b/two", "about": "", "stars": 1}, {"name": "c/three", "about": "", "stars": 1, "blow": {}},
                {"name": "d/four", "about": "", "stars": 1, "blow": {"new": True}}]

        def fetch(url):
            if url.endswith("d/four/HEAD/readme.md"):
                return "# Four"
            raise OSError("404")

        todo = repos.add_notes({"repos": rows}, {"a/one": "Does one thing."}, fetch)
        self.assertEqual(rows[0]["note"], "Does one thing.")
        self.assertEqual([row["name"] for row in todo], ["d/four", "b/two", "c/three"])
        self.assertEqual(todo[0]["readme"], "Four")


class FakeGitHub:
    remaining = 5000

    def __init__(self, facts, weeks):
        self.facts, self.weeks, self.asked = facts, weeks, []

    def left(self):
        return self.remaining

    def search(self, query, page=1):
        return ["a/llm-tool", "b/editor", "c/gone"] if page == 1 else []

    def ask(self, path, params=None, body=None):
        self.asked.append(path)
        if path != "/graphql":
            return self.weeks
        data, errors = {}, []
        for index, piece in enumerate(body["query"].split("repository(owner: ")[1:]):
            name = piece.split('"')[1] + "/" + piece.split('"')[3]
            data["r%d" % index] = self.facts.get(name)
            if name not in self.facts:
                errors.append({"type": "NOT_FOUND", "path": ["r%d" % index]})
        return {"data": data, "errors": errors}


def fact(name, about, stars):
    return {"nameWithOwner": name, "description": about, "stargazerCount": stars, "forkCount": 50, "createdAt": "2026-01-01T00:00:00Z",
            "pushedAt": None, "isArchived": False, "isFork": False, "primaryLanguage": None, "owner": {"avatarUrl": "https://x/y"},
            "repositoryTopics": {"nodes": []}}


class Run(unittest.TestCase):
    def test_two_runs(self):
        sunday = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp())
        weeks = [{"week": sunday - 7 * 86400 * back, "total": 70, "days": [10] * 7} for back in range(12)]
        github = FakeGitHub({"a/llm-tool": fact("a/llm-tool", "An LLM tool", 3000), "b/editor": fact("b/editor", "A text editor", 900)}, weeks)

        def fetch(url):
            if "algolia" in url:
                return json.dumps({"hits": [{"url": "https://github.com/a/llm-tool", "points": 120, "objectID": "7"}]})
            raise OSError("down")

        state = {}
        page = repos.update(state, github, fetch, NOW, log=lambda line: None)
        self.assertEqual([row["name"] for row in page["repos"]], ["a/llm-tool"])
        row = page["repos"][0]
        self.assertEqual((row["day"], row["week"], len(row["days"])), (15, 75, 60))   # Saturday's 10 came in by noon
        self.assertEqual(row["hn"]["points"], 120)
        self.assertIn("GitHub Trending daily", page["failed"])
        state = json.loads(json.dumps(state))

        github.facts = {"new/llm-tool": fact("new/llm-tool", "An LLM tool", 3400)}
        github.facts["a/llm-tool"] = github.facts["new/llm-tool"]   # renamed: GitHub answers with the new name
        page = repos.update(state, github, fetch, NOW + timedelta(hours=2), log=lambda line: None)
        self.assertEqual([row["name"] for row in page["repos"]], ["new/llm-tool"])
        self.assertTrue(page["repos"][0]["blow"])
        self.assertEqual(len(state["repos"]["new/llm-tool"]["counts"]), 2)

    def test_without_requests_left_the_stars_are_still_counted(self):
        github = FakeGitHub({"a/llm-tool": fact("a/llm-tool", "An LLM tool", 3000)}, [])
        github.remaining = 0
        page = repos.update({}, github, lambda url: "{}", NOW, log=lambda line: None)
        self.assertEqual((page["repos"][0]["stars"], page["repos"][0]["week"]), (3000, None))
        self.assertNotIn("/repos/a/llm-tool/stargazers/history", github.asked)

    def test_when_github_answers_nothing_the_run_fails_and_keeps_the_old_file(self):
        github = FakeGitHub({}, [])
        github.ask = lambda *args, **more: (_ for _ in ()).throw(OSError("down"))
        with self.assertRaises(RuntimeError):
            repos.update({}, github, lambda url: "{}", NOW, log=lambda line: None)


if __name__ == "__main__":
    unittest.main()
