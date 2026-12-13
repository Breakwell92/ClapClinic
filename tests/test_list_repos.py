"""Tests for list_repos.py: which repos the organisation-wide workflow scans.
Private and internal repos come from the token; public repos only when
organisation.public-repos is all or a list (DEV-218)."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import REPO_ROOT, write_config

import list_repos as lr


def repo(name, visibility="PRIVATE", archived=False, fork=False, permission="WRITE"):
    return {"nameWithOwner": name, "visibility": visibility, "isArchived": archived,
            "isFork": fork, "viewerPermission": permission}


OWNER_REPOS = [
    repo("acme/app"),
    repo("acme/intranet", "INTERNAL"),
    repo("acme/site", "PUBLIC", permission="READ"),
    repo("acme/sdk", "PUBLIC"),
    repo("acme/old", archived=True),
    repo("acme/old-site", "PUBLIC", archived=True),
    repo("acme/forked", fork=True),
]
ELSEWHERE = {
    "other/lib": repo("other/lib", "PUBLIC", permission="READ"),
    "acme/site": OWNER_REPOS[2],
    "acme/sdk": OWNER_REPOS[3],
    "acme/old-site": OWNER_REPOS[5],
}


def by_visibility(repos):
    """A stand-in for owner_repos: the repos of one visibility."""
    calls = []

    def list_owner(owner, visibility):
        calls.append(visibility)
        return [r for r in repos if r["visibility"] == visibility.upper()]
    list_owner.calls = calls
    return list_owner


def build(public, write_needed=False, list_owner=None):
    return lr.build("acme", public, write_needed,
                    list_owner=list_owner or by_visibility(OWNER_REPOS),
                    view=lambda name: ELSEWHERE.get(name))


class BuildTest(unittest.TestCase):
    def test_default_is_private_and_internal_only(self):
        list_owner = by_visibility(OWNER_REPOS)
        names, notes, missing = build("none", list_owner=list_owner)
        self.assertEqual(names, ["acme/app", "acme/intranet"])
        self.assertEqual(missing, [])
        # Public repos aren't even listed, so they can't crowd out private ones.
        self.assertEqual(list_owner.calls, ["private", "internal"])
        self.assertIn("2 private or internal repo(s) the token can reach.", notes)
        self.assertIn("Public repos of acme are left out: public-repos is none.", notes)
        self.assertIn("Skipped 1 archived repo(s).", notes)
        self.assertIn("Skipped 1 fork(s).", notes)

    def test_all_adds_public_repos_but_not_archived_ones_or_forks(self):
        list_owner = by_visibility(OWNER_REPOS)
        names, notes, _ = build("all", list_owner=list_owner)
        self.assertEqual(list_owner.calls, ["private", "internal", "public"])
        self.assertEqual(names, ["acme/app", "acme/intranet", "acme/sdk", "acme/site"])
        self.assertIn("Skipped 2 archived repo(s).", notes)
        self.assertIn("2 public repo(s): public-repos is all.", notes)
        self.assertFalse(any(n.startswith("Skipped") and "public" in n for n in notes), notes)

    def test_a_list_adds_exactly_those(self):
        names, notes, missing = build(["acme/site", "other/lib"])
        self.assertEqual(names, ["acme/app", "acme/intranet", "acme/site", "other/lib"])
        self.assertEqual(missing, [])
        self.assertIn("2 listed public repo(s) added.", notes)
        self.assertIn("Other public repos of acme are left out: not listed in public-repos.", notes)

    def test_a_name_listed_twice_in_other_case_is_added_once(self):
        names, notes, _ = build(["acme/site", "ACME/Site"])
        self.assertEqual(names.count("acme/site"), 1)
        self.assertIn("1 listed public repo(s) added.", notes)

    def test_a_listed_repo_whose_real_name_differs_in_case_is_added_once(self):
        real = repo("Other/Lib", "PUBLIC")
        names, notes, _ = lr.build("acme", ["other/lib", "OTHER/LIB"], False,
                                   list_owner=by_visibility([]),
                                   view=lambda name: real if name.lower() == "other/lib" else None)
        self.assertEqual(names, ["Other/Lib"])
        self.assertIn("1 listed public repo(s) added.", notes)

    def test_listing_a_private_repo_the_token_reaches_is_fine(self):
        names, notes, missing = build(["ACME/app"])
        self.assertEqual(names, ["acme/app", "acme/intranet"])
        self.assertEqual(missing, [])
        self.assertIn("0 listed public repo(s) added.", notes)

    def test_a_missing_listed_repo_is_reported_by_name(self):
        names, notes, missing = build(["acme/nope", "acme/sdk"])
        self.assertEqual(missing, ["acme/nope"])
        self.assertIn("acme/sdk", names)
        self.assertNotIn("acme/nope", names)
        self.assertTrue(any(n.startswith("Listed but not found: acme/nope.") for n in notes), notes)

    def test_a_listed_archived_repo_is_skipped(self):
        names, notes, _ = build(["acme/old-site"])
        self.assertNotIn("acme/old-site", names)
        self.assertIn("Listed but archived, so skipped: acme/old-site.", notes)

    def test_read_only_repos_are_warned_about_only_when_writing_is_needed(self):
        warning = ("The token's account can only read 1 repo(s), so GitHub issues and fix "
                   "pull requests will fail there: acme/site.")
        self.assertNotIn(warning, build("all", write_needed=False)[1])
        self.assertIn(warning, build("all", write_needed=True)[1])

    def test_which_roles_count_as_read_only(self):
        roles = ["ADMIN", "MAINTAIN", "WRITE", "TRIAGE", "READ"]
        repos = [repo(f"acme/{role.lower()}", permission=role) for role in roles]
        _, notes, _ = lr.build("acme", "none", True, list_owner=by_visibility(repos), view=lambda n: None)
        self.assertIn("The token's account can only read 2 repo(s), so GitHub issues and fix "
                      "pull requests will fail there: acme/read, acme/triage.", notes)

    def test_more_than_a_matrix_holds_is_an_error(self):
        many = [repo(f"acme/r{i}") for i in range(lr.MATRIX_LIMIT + 1)]
        with self.assertRaises(lr.ListError) as cm:
            lr.build("acme", "none", False, list_owner=by_visibility(many), view=lambda n: None)
        self.assertIn("257 repos to scan", str(cm.exception))
        exactly = many[:lr.MATRIX_LIMIT]
        names, _, _ = lr.build("acme", "none", False, list_owner=by_visibility(exactly), view=lambda n: None)
        self.assertEqual(len(names), lr.MATRIX_LIMIT)


class SettingTest(unittest.TestCase):
    def test_public_repos_values(self):
        for value, expected in (
            (None, "none"), ("none", "none"), ("", "none"), ("ALL", "all"), (" all ", "all"),
            (["acme/site", "sdk"], ["acme/site", "acme/sdk"]),
            ("acme/site, sdk,", ["acme/site", "acme/sdk"]),
            (["acme/site", "acme/site"], ["acme/site"]),
            (["acme/Site", "ACME/site"], ["acme/Site"]),
            ([".github"], ["acme/.github"]),
        ):
            with self.subTest(value=value):
                self.assertEqual(lr.public_setting(value, "acme", "x"), expected)

    def test_bad_public_repos_values(self):
        for value in (True, {"a": 1}, 3, ["acme/site", None], ["a/b/c"], "some thing", ["a b"],
                      ["-b/x"], ["--help"], ["acme/-x"], ["all"], "none, all", ["acme/site", "None"]):
            with self.subTest(value=value):
                with self.assertRaises(lr.ListError) as cm:
                    lr.public_setting(value, "acme", "where")
                self.assertTrue(str(cm.exception).startswith("where"), cm.exception)
                self.assertNotIn("{item}", str(cm.exception))

    def test_missing_repos_values(self):
        self.assertEqual(lr.missing_setting(None, "x"), "warn")
        self.assertEqual(lr.missing_setting(" FAIL ", "x"), "fail")
        with self.assertRaises(lr.ListError) as cm:
            lr.missing_setting("maybe", "where")
        self.assertIn("must be warn or fail, not 'maybe'", str(cm.exception))


class ReadConfigTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="git-swabbed-org-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = os.path.join(self.folder, "git-swabbed.yml")

    def read(self, content):
        write_config(self.path, content)
        return lr.read_config(self.path)

    def test_no_file_or_none_gives_nothing(self):
        self.assertEqual(lr.read_config(self.path), {})
        self.assertEqual(lr.read_config("none"), {})

    def test_reads_the_organisation_section_only(self):
        self.assertEqual(self.read("slack:\n  mention: x\norganisation:\n  public-repos: [a/b]\n"),
                         {"public-repos": ["a/b"]})
        self.assertEqual(self.read("slack:\n  mention: x\n"), {})
        self.assertEqual(self.read("organisation:\n  # nothing yet\n"), {})
        self.assertEqual(self.read("# empty\n"), {})

    def test_errors_name_the_setting(self):
        for content, message in (
            ("organisation:\n  public-repo: all\n", "unknown setting 'organisation.public-repo'"),
            ("organisation: all\n", "'organisation' is a section"),
            ("- a\n", "the top level must be settings"),
            ("organisation:\n  public-repos: [a\n", "not valid YAML"),
            ("organisation:\n  public-repos: all\n  public-repos: none\n", "is set more than once"),
        ):
            with self.subTest(content=content):
                with self.assertRaises(lr.ListError) as cm:
                    self.read(content)
                self.assertIn(message, str(cm.exception))
                self.assertIn(self.path, str(cm.exception))

    def test_reading_does_not_leave_config_file_changed(self):
        os.environ["CONFIG_FILE"] = "kept"
        self.addCleanup(os.environ.pop, "CONFIG_FILE", None)
        self.read("organisation:\n  public-repos: all\n")
        self.assertEqual(os.environ["CONFIG_FILE"], "kept")


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
data = json.load(open(os.environ["FAKE_GH_DATA"]))
with open(os.environ["FAKE_GH_DATA"] + ".calls", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
args = sys.argv[1:]
if args[:2] == ["repo", "list"]:
    if data.get("list_fails"):
        sys.stderr.write("HTTP 401: Bad credentials\n"); sys.exit(1)
    visibility = args[args.index("--visibility") + 1].upper()
    repos = [r for r in data["owner"] if r["visibility"] == visibility]
    full = data.get("list_full")
    if full and full[0] == visibility:
        repos = [repos[0]] * full[1]
    print(json.dumps(repos)); sys.exit(0)
if args[:2] == ["repo", "view"]:
    if data.get("view_fails"):
        sys.stderr.write("HTTP 502: Bad Gateway\n"); sys.exit(1)
    if args[-2] != "--":
        sys.stderr.write("the name must follow --\n"); sys.exit(2)
    found = data["view"].get(args[-1])
    if found is None:
        sys.stderr.write("GraphQL: Could not resolve to a Repository with the name '%s'.\n" % args[-1]); sys.exit(1)
    print(json.dumps(found)); sys.exit(0)
sys.exit(2)
'''


class RunTest(unittest.TestCase):
    """Runs list_repos.py as the action does, with a stand-in gh."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="git-swabbed-org-run-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        bin_dir = os.path.join(self.folder, "bin")
        os.makedirs(bin_dir)
        gh = os.path.join(bin_dir, "gh")
        with open(gh, "w") as f:
            f.write(FAKE_GH)
        os.chmod(gh, os.stat(gh).st_mode | stat.S_IEXEC)
        self.data = os.path.join(self.folder, "gh.json")
        self.output = os.path.join(self.folder, "output")
        self.summary = os.path.join(self.folder, "summary")
        self.env = {"PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""), "OWNER": "acme",
                    "GH_TOKEN": "a-token",
                    "FAKE_GH_DATA": self.data, "GITHUB_OUTPUT": self.output,
                    "GITHUB_STEP_SUMMARY": self.summary,
                    "CONFIG_FILE": os.path.join(self.folder, "git-swabbed.yml")}

    def run_list(self, config=None, list_fails=False, view_fails=False, list_full=False, **env):
        with open(self.data, "w") as f:
            json.dump({"owner": OWNER_REPOS, "view": ELSEWHERE, "list_fails": list_fails,
                       "view_fails": view_fails, "list_full": list_full}, f)
        if config is not None:
            write_config(self.env["CONFIG_FILE"], config)
        result = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "list_repos.py")],
                                capture_output=True, text=True, timeout=60, cwd=self.folder,
                                env={**self.env, **env})
        listed = None
        if os.path.exists(self.output):
            with open(self.output) as f:
                lines = [line for line in f.read().splitlines() if line.startswith("list=")]
            listed = json.loads(lines[-1][5:]) if lines else None
        return result, listed

    def test_default_run(self):
        result, listed = self.run_list()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(listed, ["acme/app", "acme/intranet"])
        self.assertIn("::notice::Public repos of acme are left out: public-repos is none.", result.stdout)
        with open(self.summary) as f:
            summary = f.read()
        self.assertIn("### Repos to scan for acme: 2", summary)
        self.assertIn("- Public repos of acme are left out: public-repos is none.", summary)
        self.assertIn("- Skipped 1 archived repo(s).", summary)
        self.assertIn("- acme/intranet", summary)

    def test_config_file_chooses_public_repos_and_input_wins(self):
        _, listed = self.run_list({"organisation": {"public-repos": "all"}})
        self.assertEqual(listed, ["acme/app", "acme/intranet", "acme/sdk", "acme/site"])
        _, listed = self.run_list(PUBLIC_REPOS="other/lib")
        self.assertEqual(listed, ["acme/app", "acme/intranet", "other/lib"])

    def test_missing_repo_warns_or_fails(self):
        result, listed = self.run_list({"organisation": {"public-repos": ["acme/nope", "acme/sdk"]}})
        self.assertEqual(result.returncode, 0)
        self.assertIn("::warning::Listed but not found: acme/nope.", result.stdout)
        self.assertEqual(listed, ["acme/app", "acme/intranet", "acme/sdk"])
        os.remove(self.output)
        result, listed = self.run_list(MISSING_REPOS="fail")
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::Listed in public-repos but not found: acme/nope", result.stdout)
        self.assertIsNone(listed)

    def test_read_only_warning_follows_notify_and_create_pr(self):
        config = {"organisation": {"public-repos": ["acme/site"]}}
        result, _ = self.run_list(config, NOTIFY="slack")
        self.assertNotIn("only read", result.stdout)
        result, _ = self.run_list(config, NOTIFY="slack, github-issue")
        self.assertIn("::warning::The token's account can only read 1 repo(s)", result.stdout)
        result, _ = self.run_list(config, NOTIFY="slack", CREATE_PR="true")
        self.assertIn("::warning::The token's account can only read 1 repo(s)", result.stdout)

    def test_gh_failure_fails_the_job_with_no_list(self):
        result, listed = self.run_list(list_fails=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::Could not list the private repos of acme: HTTP 401: Bad credentials",
                      result.stdout)
        self.assertIsNone(listed)

    def test_a_list_as_long_as_the_limit_fails_rather_than_dropping_repos(self):
        # gh never returns more than the limit, so exactly the limit means cut off.
        for visibility, limit in (("PRIVATE", lr.LIST_LIMIT), ("INTERNAL", lr.SEARCH_LIMIT)):
            with self.subTest(visibility=visibility):
                result, listed = self.run_list(list_full=[visibility, limit])
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"::error::acme has {limit} or more {visibility.lower()} repos",
                              result.stdout)
                self.assertIsNone(listed)
        result, _ = self.run_list(list_full=["INTERNAL", lr.SEARCH_LIMIT - 1])
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_the_central_config_is_not_loaded_as_scan_settings(self):
        # Importing git_swabbed must not read the central config as if it were
        # a scanned repo's settings (and so set NOTIFY and the rest).
        result, listed = self.run_list({"organisation": {"public-repos": "none"},
                                        "notify": "github-issue"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Loaded settings", result.stdout)

    def test_a_lookup_that_fails_is_not_taken_as_missing(self):
        # Only "not found" counts as a missing repo; a server or token error
        # fails the job rather than quietly dropping the repo.
        result, listed = self.run_list({"organisation": {"public-repos": ["other/lib"]}}, view_fails=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::Could not look up other/lib: HTTP 502: Bad Gateway", result.stdout)
        self.assertIsNone(listed)

    def test_a_config_error_fails_the_job(self):
        result, listed = self.run_list({"organisation": {"public-repos": "every one"}})
        self.assertEqual(result.returncode, 1)
        self.assertIn("'organisation.public-repos': 'every one' is not a repo name", result.stdout)
        self.assertIsNone(listed)

    def test_no_token_fails_naming_the_secret(self):
        result, listed = self.run_list(GH_TOKEN="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::The token is empty: add the secret SWAB_ORG_TOKEN", result.stdout)
        self.assertIsNone(listed)

    def test_no_owner_fails(self):
        result, _ = self.run_list(OWNER="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::OWNER is empty", result.stdout)


class ActionTest(unittest.TestCase):
    def test_action_runs_the_script_with_every_input(self):
        with open(os.path.join(REPO_ROOT, "list-repos", "action.yml")) as f:
            text = f.read()
        self.assertIn('run: python3 "$GITHUB_ACTION_PATH/../list_repos.py"', text)
        for name, var in (("token", "GH_TOKEN"), ("owner", "OWNER"), ("config-file", "CONFIG_FILE"),
                          ("public-repos", "PUBLIC_REPOS"), ("missing-repos", "MISSING_REPOS"),
                          ("notify", "NOTIFY"), ("create-pr", "CREATE_PR")):
            with self.subTest(name=name):
                self.assertIn(f"{var}: ${{{{ inputs.{name} }}}}", text)


if __name__ == "__main__":
    unittest.main()
