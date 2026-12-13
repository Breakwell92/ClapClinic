"""Offline tests for the benchmark (DEV-214): picking repos with a mocked
GitHub API, recording and combining results, the action's results file, and
the benchmark workflow's guarantees. Nothing is contacted."""
import contextlib
import csv
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import REPO_ROOT, load_git_swabbed
from test_baseline import ALL_CURRENT, write_report

sys.path.insert(0, os.path.join(REPO_ROOT, "benchmark"))
import results  # noqa: E402
import select_repos as sel  # noqa: E402

WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows", "benchmark.yml")


def sha(n):
    return f"{n:040x}"


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, headers=None, body=None):
    return urllib.error.HTTPError("https://api.github.test/x", code, "err", headers or {},
                                  io.BytesIO(body.encode()) if body else None)


class FakeGitHub:
    """Answers the API calls select_repos makes from a table of repos:
    {name: {"language", "stars", "files", "fork", "archived", "private"}}."""

    def __init__(self, repos, failures=None):
        self.repos = repos
        self.failures = failures or {}  # path -> list of errors to raise first
        self.requests = []

    def info(self, name):
        r = self.repos[name]
        return {"full_name": name, "default_branch": "main", "language": r.get("language"),
                "stargazers_count": r.get("stars", 0), "fork": r.get("fork", False),
                "archived": r.get("archived", False), "private": r.get("private", False)}

    def __call__(self, request, timeout=None):
        url = request.full_url
        path, _, query = url.partition("?")
        path = path.replace("https://api.github.test", "")
        self.requests.append(url)
        queue = self.failures.get(path)
        if queue:
            raise queue.pop(0)
        params = dict(p.split("=", 1) for p in query.split("&")) if query else {}
        if path == "/search/repositories":
            q = urllib.parse.unquote_plus(params["q"])
            lang = re.search(r'language:("([^"]+)"|(\S+))', q)
            lang = lang.group(2) or lang.group(3)
            page, per = int(params["page"]), int(params["per_page"])
            matching = sorted((n for n, r in self.repos.items()
                               if lang in [r.get("language"), *r.get("also", [])]),
                              key=lambda n: -self.repos[n].get("stars", 0))
            items = [self.info(n) for n in matching[(page - 1) * per:page * per]]
            return Response(json.dumps({"items": items}).encode())
        m = re.match(r"^/repos/([^/]+/[^/]+)(/.*)?$", path)
        name, rest = m.group(1), m.group(2) or ""
        if name not in self.repos:
            raise http_error(404)
        if rest == "":
            return Response(json.dumps(self.info(name)).encode())
        if rest.startswith("/branches/"):
            return Response(json.dumps({"commit": {"sha": self.repos[name].get("sha", sha(1))}}).encode())
        if rest.startswith("/git/trees/"):
            tree = [{"path": p, "type": "blob"} for p in self.repos[name].get("files", [])]
            return Response(json.dumps({"tree": tree, "truncated": self.repos[name].get("truncated", False)}).encode())
        raise AssertionError(f"unexpected call {url}")


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def __call__(self):
        return self.t


def api(fake, clock=None):
    clock = clock or Clock()
    return sel.Api("tok", "https://api.github.test", opener=fake, sleep=clock.sleep, clock=clock,
                   now=lambda: 5000)


class QueryAndFilterTest(unittest.TestCase):
    def test_query_has_every_qualifier_and_quotes_odd_languages(self):
        q = sel.search_query("Python", 1000, "2026-06-16")
        self.assertEqual(q, "language:Python stars:>=1000 pushed:>=2026-06-16 fork:false archived:false is:public")
        self.assertTrue(sel.search_query("C#", 5, "d").startswith('language:"C#" '))
        self.assertTrue(sel.search_query("C++", 5, "d").startswith("language:C++ "))

    def test_lockfile_filter(self):
        tree = [{"path": p, "type": "blob"} for p in [
            "package-lock.json", "web/yarn.lock", "node_modules/x/package-lock.json",
            "vendor/a/composer.lock", "README.md", "go.mod", "docs/requirements.txt",
            "third_party/x/Cargo.lock"]] + [{"path": "Cargo.lock", "type": "tree"}]
        self.assertEqual(sel.lockfiles_in(tree),
                         ["package-lock.json", "web/yarn.lock", "go.mod", "docs/requirements.txt"])

    def test_fixed_list_parsing(self):
        self.assertEqual(sel.parse_repos(f"a/b, c/d@{sha(7)}\nA/B  e/f.g"),
                         [("a/b", ""), ("c/d", sha(7)), ("e/f.g", "")])
        for bad in ["a", "-a/b", "a/-b", "a/b@123", "a/b/c", "a/b@" + "A" * 40]:
            with self.subTest(bad=bad), self.assertRaises(sel.SelectError):
                sel.parse_repos(bad)


class ApiTest(unittest.TestCase):
    def test_search_calls_are_paced_and_others_are_not(self):
        fake = FakeGitHub({"o/a": {"language": "Go", "files": ["go.mod"]}})
        clock = Clock()
        a = api(fake, clock)
        for _ in range(3):
            a.get("/search/repositories", {"q": "language:Go", "page": 1, "per_page": 5}, search=True)
        self.assertEqual(clock.sleeps, [sel.SEARCH_INTERVAL, sel.SEARCH_INTERVAL])
        a.get("/repos/o/a")
        a.get("/repos/o/a")
        self.assertEqual(len(clock.sleeps), 2)

    def test_rate_limits_wait_for_the_reset_then_retry(self):
        fake = FakeGitHub({"o/a": {}}, failures={"/repos/o/a": [
            http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "5030"}),
            http_error(429, {"Retry-After": "7"}),
            http_error(403, {"Retry-After": "9999"})]})
        clock = Clock()
        self.assertEqual(api(fake, clock).get("/repos/o/a")["full_name"], "o/a")
        self.assertEqual(clock.sleeps, [31, 7, 300])

    def test_secondary_limits_without_headers_and_date_retry_after_wait_a_minute(self):
        fake = FakeGitHub({"o/a": {}}, failures={"/repos/o/a": [
            http_error(403, body='{"message": "You have exceeded a secondary rate limit."}'),
            http_error(429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})]})
        clock = Clock()
        self.assertEqual(api(fake, clock).get("/repos/o/a")["full_name"], "o/a")
        self.assertEqual(clock.sleeps, [60, 60])

    def test_a_used_up_limit_that_resets_later_fails_at_once(self):
        fake = FakeGitHub({"o/a": {}}, failures={"/repos/o/a": [
            http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "6000"})]})
        clock = Clock()
        with self.assertRaisesRegex(sel.SelectError, "rate limit is used up for another 17 minutes"):
            api(fake, clock).get("/repos/o/a")
        self.assertEqual(clock.sleeps, [])

    def test_a_used_up_limit_stops_the_search_rather_than_skipping_repos(self):
        repos = table()
        fake = FakeGitHub(repos, failures={"/repos/go/r2/branches/main": [
            http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9000"})]})
        with self.assertRaisesRegex(sel.SelectError, "used up"):
            sel.searched_list(api(fake), ["Go"], 3, 1, "d")

    def test_server_errors_back_off_then_give_up(self):
        fake = FakeGitHub({"o/a": {}}, failures={"/repos/o/a": [http_error(502) for _ in range(9)]})
        clock = Clock()
        with self.assertRaisesRegex(sel.SelectError, "HTTP 502"):
            api(fake, clock).get("/repos/o/a")
        self.assertEqual(clock.sleeps, [5, 10, 20, 40])
        self.assertEqual(len(fake.requests), sel.RETRIES + 1)

    def test_other_errors_are_not_retried(self):
        fake = FakeGitHub({"o/a": {}}, failures={"/repos/o/a": [http_error(403)]})
        clock = Clock()
        with self.assertRaisesRegex(sel.SelectError, "HTTP 403"):
            api(fake, clock).get("/repos/o/a")
        self.assertEqual(clock.sleeps, [])
        with self.assertRaisesRegex(sel.SelectError, "HTTP 404"):
            api(fake, clock).get("/repos/o/missing")


def table():
    repos = {}
    for i in range(6):
        repos[f"py/r{i}"] = {"language": "Python", "stars": 100 - i, "files": ["requirements.txt"], "sha": sha(i + 1)}
        repos[f"go/r{i}"] = {"language": "Go", "stars": 100 - i, "files": ["go.mod"], "sha": sha(i + 11)}
    repos["py/r1"]["files"] = ["README.md"]          # no lockfile
    repos["py/r2"]["fork"] = True                    # a fork
    repos["go/r0"]["archived"] = True                # archived
    repos["rb/only"] = {"language": "Ruby", "stars": 50, "files": ["Gemfile.lock"]}
    return repos


class SearchTest(unittest.TestCase):
    def test_even_spread_round_robin_and_skips(self):
        fake = FakeGitHub(table())
        chosen, skipped, short = sel.searched_list(api(fake), ["Python", "Go", "Ruby"], 7, 10, "2026-01-01")
        self.assertEqual([r["repo"] for r in chosen],
                         ["py/r0", "go/r1", "rb/only", "py/r3", "go/r2", "py/r4", "go/r3"])
        self.assertEqual(short, {"Ruby": 1})
        self.assertEqual(skipped, [{"repo": "py/r1", "reason": "no lockfile found"}])
        self.assertEqual(chosen[0], {"repo": "py/r0", "sha": sha(1), "language": "Python",
                                     "stars": 100, "lockfiles": 1})

    def test_a_repo_found_twice_is_picked_once(self):
        repos = table()
        repos["py/r0"]["also"] = ["Go"]   # found by the Go search too
        fake = FakeGitHub(repos)
        chosen, _, _ = sel.searched_list(api(fake), ["Python", "Go"], 4, 10, "d")
        self.assertEqual([r["repo"] for r in chosen], ["py/r0", "go/r1", "py/r3", "go/r2"])

    def test_fewer_repos_than_languages_searches_only_the_first(self):
        fake = FakeGitHub(table())
        chosen, _, _ = sel.searched_list(api(fake), ["Go", "Python", "Ruby"], 2, 10, "d")
        self.assertEqual([r["repo"] for r in chosen], ["go/r1", "py/r0"])
        self.assertFalse(any("Ruby" in u for u in fake.requests))

    def test_a_language_that_runs_out_leaves_its_turns_to_the_others(self):
        chosen, _, short = sel.searched_list(api(FakeGitHub(table())), ["Ruby", "Go"], 4, 10, "d")
        self.assertEqual([r["repo"] for r in chosen], ["rb/only", "go/r1", "go/r2", "go/r3"])
        self.assertEqual(short, {"Ruby": 1})

    def test_an_uneven_share_is_cut_to_count(self):
        chosen, _, _ = sel.searched_list(api(FakeGitHub(table())), ["Python", "Go"], 5, 10, "d")
        self.assertEqual([r["repo"] for r in chosen], ["py/r0", "go/r1", "py/r3", "go/r2", "py/r4"])

    def test_a_language_given_twice_is_searched_once(self):
        fake = FakeGitHub(table())
        chosen, _, _ = sel.searched_list(api(fake), ["Go", "Ruby", "go", "Go "], 3, 10, "d")
        self.assertEqual([r["repo"] for r in chosen], ["go/r1", "rb/only", "go/r2"])
        self.assertEqual(sum("/search/" in u and "Go" in u for u in fake.requests), 1)

    def test_truncated_tree_is_named_in_the_reason(self):
        fake = FakeGitHub({"go/big": {"language": "Go", "files": [], "truncated": True}})
        _, skipped, _ = sel.searched_list(api(fake), ["Go"], 1, 1, "d")
        self.assertEqual(skipped, [{"repo": "go/big", "reason": "no lockfile found (file list truncated)"}])

    def test_a_repo_that_cant_be_read_is_skipped(self):
        fake = FakeGitHub(table(), failures={"/repos/go/r1/branches/main": [http_error(409)]})
        chosen, skipped, _ = sel.searched_list(api(fake), ["Go"], 1, 1, "d")
        self.assertEqual(chosen[0]["repo"], "go/r2")
        self.assertIn("HTTP 409", skipped[0]["reason"])

    def test_search_stops_after_its_depth(self):
        repos = {f"py/n{i}": {"language": "Python", "stars": 1000 - i, "files": []} for i in range(400)}
        fake = FakeGitHub(repos)
        chosen, skipped, short = sel.searched_list(api(fake), ["Python"], 5, 1, "d")
        self.assertEqual(chosen, [])
        self.assertEqual(len(skipped), sel.SEARCH_DEPTH)
        self.assertEqual(sum("/search/" in u for u in fake.requests), sel.SEARCH_DEPTH // sel.SEARCH_PAGE)


class FixedListTest(unittest.TestCase):
    def test_given_shas_are_kept_and_missing_ones_resolved(self):
        repos = table()
        fake = FakeGitHub(repos)
        chosen, skipped = sel.fixed_list(api(fake), f"py/r1@{sha(99)} go/r0 nope/x", 10)
        self.assertEqual([(r["repo"], r["sha"], r["lockfiles"]) for r in chosen],
                         [("py/r1", sha(99), 0), ("go/r0", sha(11), 1)])
        self.assertFalse(any("/branches/" in u and "py/r1" in u for u in fake.requests))
        self.assertEqual(skipped[0]["repo"], "nope/x")

    def test_a_used_up_limit_stops_a_fixed_list_too(self):
        fake = FakeGitHub(table(), failures={"/repos/go/r2": [
            http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9000"})]})
        with self.assertRaisesRegex(sel.SelectError, "used up"):
            sel.fixed_list(api(fake), "go/r1 go/r2 go/r3", 5)

    def test_private_repos_are_refused_and_count_cuts_the_list(self):
        repos = table()
        repos["go/r1"]["private"] = True
        chosen, skipped = sel.fixed_list(api(FakeGitHub(repos)), "go/r1 go/r2 go/r3", 2)
        self.assertEqual([r["repo"] for r in chosen], ["go/r2"])
        self.assertEqual(skipped, [{"repo": "go/r3", "reason": "beyond count (2)"},
                                   {"repo": "go/r1", "reason": "not public"}])


class SelectMainTest(unittest.TestCase):
    def run_main(self, fake, **env):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = os.path.join(tmp, "output")
        base = {"OUTPUT_DIR": tmp, "GITHUB_OUTPUT": out, "GITHUB_STEP_SUMMARY": os.path.join(tmp, "s.md"),
                "GH_TOKEN": "t", "GITHUB_API_URL": "https://api.github.test"}
        with mock.patch.dict(os.environ, {**base, **env}, clear=True), \
                mock.patch.object(sel.urllib.request, "urlopen", fake), \
                mock.patch.object(sel.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            sel.main()
        with open(os.path.join(tmp, "repos.json")) as f:
            repos = json.load(f)
        with open(out) as f:
            matrix = json.loads(f.read().split("matrix=", 1)[1])
        with open(os.path.join(tmp, "s.md")) as f:
            return repos, matrix, f.read()

    def test_writes_the_list_the_matrix_and_the_summary(self):
        repos, matrix, text = self.run_main(FakeGitHub(table()), COUNT="2", LANGUAGES="Go,Ruby")
        self.assertEqual(matrix, [{"repo": "go/r1", "sha": sha(12)}, {"repo": "rb/only", "sha": sha(1)}])
        self.assertFalse(repos["fixed_list"])
        self.assertIn(f"| go/r1 | Go | 99 | 1 | `{sha(12)[:12]}` |", text)
        self.assertEqual(repos["repos"][0]["repo"], "go/r1")

    def test_fixed_list(self):
        repos, matrix, text = self.run_main(FakeGitHub(table()), REPOS=f"go/r3@{sha(5)}")
        self.assertTrue(repos["fixed_list"])
        self.assertEqual(matrix, [{"repo": "go/r3", "sha": sha(5)}])
        self.assertIn("From the given list.", text)

    def test_bad_settings_and_nothing_chosen_fail(self):
        for env, message in [({"COUNT": "0"}, "between 1 and 256"), ({"COUNT": "257"}, "between 1 and 256"),
                             ({"COUNT": "x"}, "whole numbers"), ({"SCAN_TIMEOUT": "101"}, "between 1 and 100"),
                             ({"REPOS": "nope/x"}, "No repos were chosen")]:
            with self.subTest(env=env), self.assertRaisesRegex(sel.SelectError, message):
                self.run_main(FakeGitHub(table()), **env)


class RecordTest(unittest.TestCase):
    def record(self, **env):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        out = os.path.join(tmp, "r.json")
        with contextlib.redirect_stdout(io.StringIO()):
            results.record({"REPO": "o/a", "SHA": sha(1), "OUT": out, **env})
        with open(out) as f:
            return json.load(f)

    def test_outcomes(self):
        self.assertEqual(self.record(CHECKOUT="failure")["error"], "checkout failure")
        self.assertEqual(self.record(CHECKOUT="success", SCAN="failure")["status"], "failed")
        self.assertIn("skipped", self.record(CHECKOUT="success", SCAN="")["error"])
        self.assertIn("no results file", self.record(CHECKOUT="success", SCAN="success", RESULTS_FILE="")["error"])

    def checkout(self, files):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for name in files:
            os.makedirs(os.path.join(tmp, os.path.dirname(name)), exist_ok=True)
            open(os.path.join(tmp, name), "w").close()
        path = os.path.join(tmp, "res.json")
        with open(path, "w") as f:
            json.dump({"advisories": 3}, f)
        return tmp, path

    def test_a_scan_with_results(self):
        target, path = self.checkout(["package-lock.json", "web/yarn.lock", "web/node_modules/x/yarn.lock",
                                      ".git/yarn.lock", "vendor/composer.lock", "README.md"])
        with mock.patch.object(results.time, "time", return_value=1100):
            got = self.record(CHECKOUT="success", SCAN="success", RESULTS_FILE=path, STARTED="1000",
                              TARGET=target)
        self.assertEqual(got, {"repo": "o/a", "sha": sha(1), "seconds": 100, "lockfiles": 2, "status": "ok",
                               "results": {"advisories": 3}})

    def test_a_checkout_with_no_lockfile_is_not_clean(self):
        target, path = self.checkout(["README.md", "node_modules/a/package-lock.json"])
        got = self.record(CHECKOUT="success", SCAN="success", RESULTS_FILE=path, TARGET=target)
        self.assertEqual((got["status"], got["error"], got["lockfiles"]),
                         ("failed", "no lockfile found in the checkout", 0))


def scan_result(advisories, **severity):
    return {"advisories": advisories, "distinct_advisories": (advisories + 1) // 2,
            "lockfiles_with_advisories": ["a/package-lock.json"] if advisories else [],
            "by_severity": {"malicious": 0, "critical": 0, "high": 0, "moderate": 0, "low": 0,
                            "unknown": 0, **severity},
            "by_ecosystem": {"npm": advisories}, "known_exploited": 1 if advisories else 0,
            "with_fix": advisories, "packages": advisories}


class SummariseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        os.makedirs(os.path.join(self.tmp, "res"))
        chosen = [{"repo": f"o/r{i}", "sha": sha(i), "language": "JavaScript", "stars": 9} for i in range(5)]
        with open(os.path.join(self.tmp, "repos.json"), "w") as f:
            json.dump({"repos": chosen, "skipped": [{"repo": "o/x", "reason": "no lockfile found"}]}, f)
        items = [
            {"repo": "o/r0", "sha": sha(0), "lockfiles": 2, "status": "ok", "seconds": 12, "results": scan_result(4, critical=1, high=3)},
            {"repo": "O/R1", "sha": sha(1), "lockfiles": 2, "status": "ok", "seconds": 5, "results": scan_result(0)},
            {"repo": "o/r2", "sha": sha(2), "lockfiles": 2, "status": "ok", "seconds": 7, "results": scan_result(1, low=1)},
            {"repo": "o/r3", "sha": sha(3), "status": "failed", "error": "scan failure (see the job's log)"},
            # o/r4 has no result at all
        ]
        for n, item in enumerate(items):
            with open(os.path.join(self.tmp, "res", f"result-{n}.json"), "w") as f:
                json.dump(item, f)
        with open(os.path.join(self.tmp, "res", "junk.json"), "w") as f:
            f.write("not json")
        summary = os.path.join(self.tmp, "summary.md")
        with contextlib.redirect_stdout(io.StringIO()):
            results.summarise({"REPOS_FILE": os.path.join(self.tmp, "repos.json"),
                               "RESULTS_DIR": os.path.join(self.tmp, "res"), "OUT_DIR": os.path.join(self.tmp, "out"),
                               "GIT_SWABBED": "v1 (abc)", "GITHUB_STEP_SUMMARY": summary})
        with open(os.path.join(self.tmp, "out", "benchmark.json")) as f:
            self.data = json.load(f)
        with open(summary) as f:
            self.text = f.read()

    def test_totals(self):
        t = self.data["totals"]
        self.assertEqual((t["repos"], t["scanned"], t["failed"], t["with_advisories"], t["advisories"]),
                         (5, 3, 2, 2, 5))
        self.assertEqual(t["median_per_repo"], 1)
        self.assertEqual(t["distinct_advisories"], 3)
        self.assertEqual(t["by_severity"], {"malicious": 0, "critical": 1, "high": 3, "moderate": 0,
                                            "low": 1, "unknown": 0})
        self.assertEqual(t["by_ecosystem"], {"npm": 5})
        self.assertEqual((t["known_exploited"], t["with_fix"], t["lockfiles"]), (2, 5, 6))
        self.assertEqual(self.data["skipped"], [{"repo": "o/x", "reason": "no lockfile found"}])

    def test_failed_and_missing_repos_are_listed_not_counted_clean(self):
        status = {r["repo"]: (r["status"], r["error"]) for r in self.data["repos"]}
        self.assertEqual(status["o/r3"], ("failed", "scan failure (see the job's log)"))
        self.assertEqual(status["o/r4"], ("failed", "no result (the job was cancelled, timed out or couldn't record it)"))
        self.assertIn("### Failed (2)", self.text)
        self.assertIn(f"- o/r4 (`{sha(4)[:12]}`): no result", self.text)

    def test_summary_table_and_caveat(self):
        self.assertIn("**3** of 5 repos scanned; **2** have at least one advisory. **5** advisories in all, "
                      "counting one per lockfile (3 counting each advisory once a repo; median 1 a repo): "
                      "1 critical, 3 high, 1 low.", self.text)
        self.assertIn(results.CAVEAT, self.text)
        self.assertIn("GitSwabbed `v1 (abc)`", self.text)
        rows = [l for l in self.text.splitlines() if l.startswith("| o/")]
        self.assertEqual([r.split(" | ")[0] for r in rows], ["| o/r0", "| o/r2", "| o/r1"])
        self.assertEqual(rows[0], "| o/r0 | JavaScript | 2 | 4 | 2 | 0 | 1 | 3 | 0 | 0 | 0 | 1 | 4 | 12 |")

    def test_csv(self):
        with open(os.path.join(self.tmp, "out", "benchmark.csv")) as f:
            got = list(csv.DictReader(f))
        self.assertEqual(list(got[0]), results.CSV_FIELDS)
        self.assertEqual((got[0]["repo"], got[0]["advisories"], got[0]["critical"], got[0]["sha"]),
                         ("o/r0", "4", "1", sha(0)))
        self.assertEqual((got[4]["status"], got[4]["advisories"]), ("failed", ""))

    def test_a_result_for_another_commit_is_a_failure(self):
        found = {"o/r0": {"repo": "o/r0", "sha": sha(9), "status": "ok", "results": scan_result(1)}}
        row = results.rows([{"repo": "o/r0", "sha": sha(0)}], found)[0]
        self.assertEqual(row["status"], "failed")
        self.assertIn("not the chosen commit", row["error"])


class ResultsFileTest(unittest.TestCase):
    """git_swabbed writes RESULTS_FILE (the action's results-file output)."""

    def run_main(self, **env):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        write_report(os.path.join(state, "osv.json"))
        self.seen_file = os.path.join(state, "seen.json")
        cc = load_git_swabbed(self, {"EXPLOIT_SIGNALS": "false", "SCAN_FILE": os.path.join(state, "osv.json"),
                                     "SEEN_FILE": os.path.join(state, "seen.json"),
                                     "GITHUB_OUTPUT": os.path.join(state, "out"), **env})
        with mock.patch.object(cc.urllib.request, "urlopen", side_effect=AssertionError("network")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cc.main(), 0)
        with open(os.path.join(state, "out")) as f:
            self.outputs = f.read()

    def test_counts(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        path = os.path.join(state, "r.json")
        self.run_main(BASELINE="true", RESULTS_FILE=path, NOTIFY="auto")
        with open(path) as f:
            got = json.load(f)
        self.assertIn(f"results-file={path}", self.outputs)
        self.assertEqual(got["advisories"], 3)
        self.assertEqual(sorted(f["id"] for f in got["findings"]), ALL_CURRENT)
        self.assertEqual(len(got["lockfiles_with_advisories"]), 1)
        self.assertTrue(got["lockfiles_with_advisories"][0].endswith("/github/workspace/package-lock.json"))
        self.assertEqual(got["by_ecosystem"], {"npm": 3})
        self.assertEqual(sum(got["by_severity"].values()), 3)
        self.assertEqual(got["packages"], 1)
        self.assertEqual(got["distinct_advisories"], 3)
        self.assertEqual(got["with_fix"], 0)  # the fixture's advisories name no fixed version
        # Nothing was sent, so nothing is marked reported: a later baseline
        # sees every advisory again.
        with open(self.seen_file) as f:
            self.assertEqual(json.load(f), {})
        self.assertTrue(got["baseline"])
        self.assertNotIn("details", got["findings"][0])

    def test_a_scan_with_nothing_new_still_writes_the_file(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        path = os.path.join(state, "r.json")
        self.run_main(BASELINE="false", LOOKBACK_DAYS="0", NEW_DEPENDENCY_CHECK="false", RESULTS_FILE=path)
        with open(path) as f:
            got = json.load(f)
        self.assertEqual((got["advisories"], got["findings"], got["baseline"]), (0, [], False))
        # The lockfile has advisories, just none new to report.
        self.assertEqual(len(got["lockfiles_with_advisories"]), 1)

    def test_no_file_without_the_setting(self):
        self.run_main(BASELINE="true")
        self.assertNotIn("results-file", self.outputs)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        with open(WORKFLOW) as f:
            self.text = f.read()
        sys.path.insert(0, os.path.join(REPO_ROOT, "vendor"))
        import yaml
        self.wf = yaml.safe_load(self.text)

    def test_only_callable_from_another_workflow(self):
        # It runs from a private repo, so the results stay private.
        self.assertEqual(list(self.wf[True]), ["workflow_call"])
        self.assertEqual(self.wf["permissions"], {})
        for name, job in self.wf["jobs"].items():
            with self.subTest(job=name):
                self.assertEqual(job["permissions"], {"contents": "read"})

    def test_every_checkout_keeps_no_credentials(self):
        checkouts = [s for job in self.wf["jobs"].values() for s in job["steps"]
                     if s.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual(len(checkouts), 4)
        for step in checkouts:
            self.assertIs(step["with"]["persist-credentials"], False)

    def test_every_job_uses_the_one_pinned_commit(self):
        jobs = self.wf["jobs"]
        self.assertEqual(jobs["select"]["outputs"]["git-swabbed-sha"], "${{ steps.pin.outputs.sha }}")
        for name in ["scan", "summary"]:
            refs = [s["with"]["ref"] for s in jobs[name]["steps"]
                    if s.get("uses", "").startswith("actions/checkout@") and s["with"]["path"] == "git-swabbed"]
            self.assertEqual(refs, ["${{ needs.select.outputs.git-swabbed-sha }}"])

    def test_the_scan_sends_and_opens_nothing(self):
        scan = next(s for s in self.wf["jobs"]["scan"]["steps"] if s.get("id") == "scan")
        self.assertEqual(scan["uses"], "./git-swabbed")
        w = scan["with"]
        self.assertEqual((w["baseline"], w["create-pr"], w["upload-sarif"], w["notify"], w["config-file"]),
                         ("true", "false", "false", "auto", "none"))
        # No secret is passed to the action, so auto finds no channel and no AI.
        self.assertNotIn("secrets.", self.text)
        self.assertTrue(scan["continue-on-error"])
        self.assertEqual(self.wf["jobs"]["scan"]["strategy"]["fail-fast"], False)

    def test_untrusted_names_reach_scripts_only_through_env(self):
        for job in self.wf["jobs"].values():
            for step in job["steps"]:
                with self.subTest(step=step.get("name") or step.get("uses")):
                    self.assertNotIn("${{", step.get("run", ""))


if __name__ == "__main__":
    unittest.main()
