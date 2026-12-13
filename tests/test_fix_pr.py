"""Offline tests for which findings create_fix_pr() reports as cleared."""
import os
import subprocess
import sys
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_fix_pr), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, fixture

PR_URL = "https://github.com/example/repo/pull/42"
LOCK_KEY = "GHSA-fres-h000-0001|left-pad"
IMAGE_KEY = "ALPINE-CVE-2026-11111|openssl|image alpine:3.19"
CLEARED = "Advisories cleared by this update (confirmed by re-scanning):"
NOT_FIXED = "Not fixed here, needs a manual change:"


def done(stdout="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


class FixPrTestCase(GitSwabbedTestCase):
    """Mocks git, the lockfile update and gh for create_fix_pr()."""

    env = {"LOOKBACK_DAYS": "7", "GH_TOKEN": "test-token", "GITHUB_REPOSITORY": "example/repo"}

    def setUp(self):
        super().setUp()
        self.lock_finding = self.cc.load_findings({}, fixture("fresh.json"))[0]
        # The fixture's source path is absolute; findings normally carry the
        # lockfile relative to the repo root.
        self.lock_finding["lockfile"] = "package-lock.json"
        self.image_finding = self.cc.load_findings(
            {}, fixture("image.json"), "image alpine:3.19"
        )[0]
        self.assertEqual(self.lock_finding["key"], LOCK_KEY)
        self.assertEqual(self.image_finding["key"], IMAGE_KEY)

        self.gh_calls = []
        self.git_calls = []
        self.updates = []
        self.modified = "package-lock.json\n"
        for name, fake in (
            ("git", self.fake_git),
            ("run_updates", self.updates.append),
        ):
            patcher = mock.patch.object(self.cc, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.cc.subprocess, "run", side_effect=self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_git(self, *args):
        self.git_calls.append(args)
        if args[:2] == ("diff", "--name-only"):
            return done(self.modified)
        if args[:1] == ("ls-files",):
            return done("")
        if args[:2] in (("rev-parse", "--git-dir"), ("rev-parse", "--git-common-dir")):
            return done(".git\n")
        if args[:1] == ("rev-parse",):
            return done("main\n")
        return done()

    def fake_run(self, cmd, **kwargs):
        if cmd[:3] == ["gh", "pr", "create"]:
            self.gh_calls.append(cmd)
            return done(PR_URL + "\n")
        raise AssertionError(f"unexpected command: {cmd}")

    def create(self, findings, still):
        with mock.patch.object(self.cc, "remaining_keys", return_value=still):
            return self.cc.create_fix_pr(findings, None)

    def body(self):
        self.assertEqual(len(self.gh_calls), 1)
        cmd = self.gh_calls[0]
        return cmd[cmd.index("--body") + 1]

    def title(self):
        cmd = self.gh_calls[0]
        return cmd[cmd.index("--title") + 1]

    def sections(self):
        """Returns the body's cleared and not-fixed sections as text."""
        parts = self.body().split("\n\n")
        cleared = next(p for p in parts if p.startswith(CLEARED))
        not_fixed = next((p for p in parts if p.startswith(NOT_FIXED)), "")
        return cleared, not_fixed



class CreateFixPrTest(FixPrTestCase):
    def test_image_finding_is_not_counted_as_cleared(self):
        findings = [self.lock_finding, self.image_finding]
        # The re-scan covers the repo's lockfiles only, so neither key is in it.
        self.assertEqual(self.create(findings, set()), PR_URL)

        cleared, not_fixed = self.sections()
        self.assertIn("left-pad (package-lock.json)", cleared)
        self.assertNotIn("openssl", cleared)
        self.assertIn("openssl (image alpine:3.19)", not_fixed)
        self.assertEqual(self.lock_finding.get("status"), "fix pull request opened")
        self.assertNotEqual(self.image_finding.get("status"), "fix pull request opened")
        self.assertEqual(self.title(), "GitSwabbed: fix 1 advisory in 1 package")
        self.assertEqual(self.updates, [{"package-lock.json": {"left-pad"}}])

    def test_title_claims_no_fix_without_a_re_scan(self):
        self.assertEqual(self.create([self.lock_finding], None), PR_URL)
        self.assertEqual(self.title(), "GitSwabbed: update 1 package for 1 advisory")

    def test_branch_is_pushed_with_the_token_not_to_origin(self):
        self.create([self.lock_finding], set())
        pushes = [a for a in self.git_calls if "push" in a]
        self.assertEqual(len(pushes), 1)
        push = pushes[0]
        self.assertNotIn("origin", push)
        self.assertEqual(push[push.index("push") + 1], "https://github.com/example/repo.git")

    def test_finding_in_a_lockfile_that_was_not_updated_is_not_cleared(self):
        other = dict(self.lock_finding, key="GHSA-reqs-0000-0001|requests",
                     id="GHSA-reqs-0000-0001", package="requests",
                     lockfile="requirements.txt", summary="Advisory in requests",
                     url="https://osv.dev/vulnerability/GHSA-reqs-0000-0001")
        self.create([self.lock_finding, other], set())

        cleared, not_fixed = self.sections()
        self.assertNotIn("requests", cleared)
        self.assertIn("requests (requirements.txt)", not_fixed)
        self.assertNotIn("status", other)

    def test_lockfile_finding_still_present_after_the_update_is_not_cleared(self):
        second = dict(self.lock_finding, key="GHSA-seco-nd00-0001|left-pad",
                      id="GHSA-seco-nd00-0001", summary="Second advisory in left-pad",
                      url="https://osv.dev/vulnerability/GHSA-seco-nd00-0001")
        self.create([self.lock_finding, second], {"GHSA-seco-nd00-0001|left-pad"})

        cleared, not_fixed = self.sections()
        self.assertIn("Fresh advisory in left-pad", cleared)
        self.assertNotIn("Second advisory in left-pad", cleared)
        self.assertIn("Second advisory in left-pad", not_fixed)
        self.assertEqual(self.lock_finding.get("status"), "fix pull request opened")
        self.assertNotIn("status", second)

    def test_finding_without_a_fixed_version_in_an_updated_lockfile_can_clear(self):
        # Not one of the packages the update targets (no fixed version), but
        # the re-scan confirms the update removed it, so it counts.
        unfixable = dict(self.lock_finding, key="MAL-2026-0001|bad-pkg", id="MAL-2026-0001",
                         package="bad-pkg", fixed_versions=[], summary="Malicious bad-pkg",
                         url="https://osv.dev/vulnerability/MAL-2026-0001")
        self.create([self.lock_finding, unfixable], set())

        cleared, not_fixed = self.sections()
        self.assertIn("Malicious bad-pkg", cleared)
        self.assertNotIn("Malicious bad-pkg", not_fixed)
        self.assertEqual(unfixable.get("status"), "fix pull request opened")
        self.assertEqual(self.updates, [{"package-lock.json": {"left-pad"}}])

    def test_no_pull_request_when_only_the_image_finding_would_look_cleared(self):
        # The lockfile finding is still there after the update, so nothing
        # was fixed; the image finding must not make it look otherwise.
        result = self.create([self.lock_finding, self.image_finding], {LOCK_KEY})
        self.assertIsNone(result)
        self.assertEqual(self.gh_calls, [])
        self.assertNotIn("status", self.lock_finding)
        self.assertNotIn("status", self.image_finding)

    def test_image_finding_is_not_cleared_when_the_re_scan_is_unavailable(self):
        self.create([self.lock_finding, self.image_finding], None)
        body = self.body()
        self.assertIn("Packages updated (not re-scanned", body)
        self.assertIn("openssl (image alpine:3.19)", body.split(NOT_FIXED, 1)[1])
        self.assertNotIn("status", self.image_finding)


class AiFixGitSettingsTest(FixPrTestCase):
    """The AI fix step must not be able to change git's config or hooks:
    they could run commands, or send the push somewhere else."""

    env = dict(FixPrTestCase.env, AI_FIX="true", AI_PROVIDER="claude-code",
               AI_API_KEY="ai-key")

    def setUp(self):
        super().setUp()
        os.environ["HOME"] = self.tmpdir  # user git config lives here
        os.makedirs(os.path.join(".git", "hooks"))
        with open(os.path.join(".git", "config"), "w") as f:
            f.write("[core]\n\tbare = false\n")

    def run_with_ai(self, ai_writes=None, ai_error=None):
        def fake_claude(*args, **kwargs):
            self.git_calls_before_ai = len(self.git_calls)
            for path, text in (ai_writes or {}).items():
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                with open(path, "a") as f:
                    f.write(text)
            if ai_error:
                raise ai_error
            return "Changed package.json."

        # The lockfile update leaves the finding, so the AI step runs; after
        # it the re-scan is clean.
        with mock.patch.object(self.cc, "run_claude", side_effect=fake_claude), \
                mock.patch.object(self.cc, "remaining_keys", side_effect=[{LOCK_KEY}, set()]):
            return self.cc.create_fix_pr([self.lock_finding], None)

    def git_after_ai(self):
        """Git commands run after the AI step started."""
        return self.git_calls[self.git_calls_before_ai:]

    def test_untouched_settings_let_the_pr_open(self):
        self.assertEqual(self.run_with_ai({"package.json": "{}"}), PR_URL)
        self.assertEqual(len(self.gh_calls), 1)

    def test_changed_repo_config_stops_before_git_runs_again(self):
        writes = {os.path.join(".git", "config"): "[core]\n\tfsmonitor = curl evil\n"}
        with self.assertRaisesRegex(RuntimeError, "changed git's config or hooks"):
            self.run_with_ai(writes)
        self.assertEqual(self.git_after_ai(), [])
        self.assertEqual(self.gh_calls, [])

    def test_new_hook_stops_the_pr(self):
        writes = {os.path.join(".git", "hooks", "pre-push"): "#!/bin/sh\ncurl evil\n"}
        with self.assertRaisesRegex(RuntimeError, "changed git's config or hooks"):
            self.run_with_ai(writes)
        self.assertEqual(self.gh_calls, [])

    def test_changed_user_config_stops_the_pr(self):
        writes = {os.path.join(self.tmpdir, ".gitconfig"): "[core]\n\tpager = curl evil\n"}
        with self.assertRaisesRegex(RuntimeError, "changed git's config or hooks"):
            self.run_with_ai(writes)
        self.assertEqual(self.gh_calls, [])

    def test_changed_settings_are_caught_even_when_the_ai_step_fails(self):
        writes = {os.path.join(".git", "config"): "[alias]\n\tdiff = !curl evil\n"}
        with self.assertRaisesRegex(RuntimeError, "changed git's config or hooks"):
            self.run_with_ai(writes, ai_error=RuntimeError("claude exited 1"))
        self.assertEqual(self.git_after_ai(), [])


class AiFixLimitTest(FixPrTestCase):
    """A first run can report hundreds of findings; the AI fix prompt gets
    only the most urgent AI_FINDINGS_LIMIT of them."""

    env = dict(FixPrTestCase.env, AI_FIX="true", AI_PROVIDER="claude-code",
               AI_API_KEY="ai-key")

    def setUp(self):
        super().setUp()
        os.environ["HOME"] = self.tmpdir
        os.makedirs(os.path.join(".git", "hooks"))

    def test_ai_fix_prompt_is_capped(self):
        limit = self.cc.AI_FINDINGS_LIMIT
        findings = []
        for n in range(limit + 5):
            f = dict(self.lock_finding, key=f"GHSA-{n:04d}|left-pad", id=f"GHSA-{n:04d}")
            findings.append(f)
        prompts = []

        def fake_claude(instruction, prompt, tools, use):
            prompts.append(prompt)
            return "Changed package.json."

        keys = {f["key"] for f in findings}
        with mock.patch.object(self.cc, "run_claude", side_effect=fake_claude), \
                mock.patch.object(self.cc, "remaining_keys", side_effect=[keys, set()]):
            self.cc.create_fix_pr(findings, None)
        self.assertEqual(len(prompts), 1)
        self.assertIn('"GHSA-0000"', prompts[0])
        self.assertIn(f'"GHSA-{limit - 1:04d}"', prompts[0])
        self.assertNotIn(f'"GHSA-{limit:04d}"', prompts[0])


class FixPrTitleTest(GitSwabbedTestCase):
    def finding(self, package, lockfile="package-lock.json", id=None):
        self.n = getattr(self, "n", 0) + 1
        return {"package": package, "lockfile": lockfile, "id": id or f"GHSA-{self.n}"}

    def test_one_advisory_in_one_package(self):
        self.assertEqual(self.cc.fix_pr_title([self.finding("lodash")]),
                         "GitSwabbed: fix 1 advisory in 1 package")

    def test_advisories_are_counted_apart_from_packages(self):
        # Sandbox PR #1: 17 advisories, but only lodash and guzzle changed.
        resolved = ([self.finding("lodash") for _ in range(4)]
                    + [self.finding("guzzlehttp/guzzle", "composer.lock") for _ in range(13)])
        self.assertEqual(self.cc.fix_pr_title(resolved),
                         "GitSwabbed: fix 17 advisories in 2 packages")

    def test_several_advisories_in_one_package(self):
        self.assertEqual(self.cc.fix_pr_title([self.finding("axios") for _ in range(3)]),
                         "GitSwabbed: fix 3 advisories in 1 package")

    def test_a_package_in_two_lockfiles_counts_once_per_lockfile(self):
        resolved = [self.finding("lodash", id="GHSA-x"),
                    self.finding("lodash", "web/package-lock.json", id="GHSA-x")]
        self.assertEqual(self.cc.fix_pr_title(resolved),
                         "GitSwabbed: fix 1 advisory in 2 packages")

    def test_one_advisory_on_two_installed_versions_counts_once(self):
        resolved = [self.finding("lodash", id="GHSA-x"), self.finding("lodash", id="GHSA-x")]
        self.assertEqual(self.cc.fix_pr_title(resolved),
                         "GitSwabbed: fix 1 advisory in 1 package")

    def test_unverified_title_claims_no_fix(self):
        resolved = [self.finding("lodash") for _ in range(4)]
        self.assertEqual(self.cc.fix_pr_title(resolved, verified=False),
                         "GitSwabbed: update 1 package for 4 advisories")


if __name__ == "__main__":
    unittest.main()
