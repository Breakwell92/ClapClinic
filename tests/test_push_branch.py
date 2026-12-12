"""Offline tests for push_branch(): the fix PR branch is pushed with the
github-token input, never with a credential stored in .git/config."""
import base64
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_push_branch), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase

TOKEN = "ghp_s3cretTokenValue123"
BASIC = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()


class PushBranchTest(GitSwabbedTestCase):
    env = {"GH_TOKEN": TOKEN, "GITHUB_REPOSITORY": "example/repo"}

    def push(self, returncode=0, stderr=""):
        """Runs push_branch() with a fake git. Returns (argv, result, printed)."""
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, returncode, stdout="", stderr=stderr)

        printed = io.StringIO()
        with mock.patch.object(self.cc.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            result = self.cc.push_branch("git-swabbed/fix-1")
        self.assertEqual(len(calls), 1)
        return calls[0], result, printed.getvalue()

    def config(self, argv):
        """The -c settings, in order, as (key, value) pairs."""
        pairs = []
        for i, arg in enumerate(argv):
            if arg == "-c":
                key, _, value = argv[i + 1].partition("=")
                pairs.append((key, value))
        return pairs

    def test_pushes_to_the_repo_url_not_origin(self):
        argv, _, _ = self.push()
        self.assertEqual(argv[0], "git")
        self.assertNotIn("origin", argv)
        i = argv.index("push")
        self.assertEqual(argv[i + 1:], [
            "https://github.com/example/repo.git", "HEAD:refs/heads/git-swabbed/fix-1",
        ])

    def test_sends_the_token_as_an_auth_header(self):
        argv, _, _ = self.push()
        self.assertIn(
            ("http.https://github.com/example/repo.git.extraheader", f"AUTHORIZATION: basic {BASIC}"),
            self.config(argv),
        )

    def test_stored_headers_and_helpers_are_cleared_first(self):
        pairs = self.config(self.push()[0])
        key = "http.https://github.com/example/repo.git.extraheader"
        ours = pairs.index((key, f"AUTHORIZATION: basic {BASIC}"))
        cleared = pairs[:ours]
        # The key actions/checkout writes, the unscoped one and our own key
        # are reset to empty before ours is set.
        self.assertIn(("http.https://github.com/.extraheader", ""), cleared)
        self.assertIn(("http.extraheader", ""), cleared)
        self.assertIn((key, ""), cleared)
        self.assertIn(("credential.helper", ""), pairs)

    def test_token_is_never_in_the_url_or_printed(self):
        argv, _, printed = self.push()
        self.assertFalse(any(TOKEN in arg for arg in argv))
        self.assertNotIn("@", argv[argv.index("push") + 1])
        self.assertNotIn(TOKEN, printed)
        self.assertNotIn(BASIC, printed)

    def test_token_is_not_written_to_git_config(self):
        # Only -c (this command only) is used, never `git config`.
        argv, _, _ = self.push()
        self.assertNotIn("config", argv)

    def test_failure_is_returned_for_the_caller_without_the_token(self):
        _, result, printed = self.push(returncode=128, stderr="remote: Permission denied")
        self.assertEqual(result.returncode, 128)
        self.assertNotIn(TOKEN, printed)

    def test_watched_repository_and_server_are_used(self):
        os.environ["WATCH_REPOSITORY"] = "other-org/api"
        os.environ["GITHUB_SERVER_URL"] = "https://ghe.example.test/"
        self.cc.REPO = "other-org/api"  # REPO is read when the module loads
        argv, _, _ = self.push()
        self.assertEqual(argv[argv.index("push") + 1], "https://ghe.example.test/other-org/api.git")
        self.assertIn(
            ("http.https://ghe.example.test/other-org/api.git.extraheader",
             f"AUTHORIZATION: basic {BASIC}"),
            self.config(argv),
        )

    def test_empty_token_is_an_error_and_nothing_runs(self):
        os.environ["GH_TOKEN"] = ""
        with mock.patch.object(self.cc.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "github-token is empty"):
                self.cc.push_branch("git-swabbed/fix-1")
        run.assert_not_called()


class GitEnvironmentTest(GitSwabbedTestCase):
    env = {
        "GH_TOKEN": TOKEN, "GITHUB_TOKEN": "gh-2", "AI_API_KEY": "ai-key",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth", "SLACK_WEBHOOK_URL": "https://hooks.example.test/x",
        "JIRA_API_TOKEN": "jira", "SMTP_PASSWORD": "smtp", "ACTIONS_RUNTIME_TOKEN": "rt",
        "SCAN_PATH": "app",
    }

    def test_git_runs_without_the_secrets(self):
        with mock.patch.object(self.cc.subprocess, "run") as run:
            self.cc.git("diff", "--name-only")
        child_env = run.call_args.kwargs["env"]
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "AI_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                     "SLACK_WEBHOOK_URL", "JIRA_API_TOKEN", "SMTP_PASSWORD",
                     "ACTIONS_RUNTIME_TOKEN"):
            self.assertNotIn(name, child_env)
        self.assertEqual(child_env.get("PATH"), os.environ["PATH"])
        self.assertEqual(child_env.get("SCAN_PATH"), "app")
        # The caller's environment is untouched.
        self.assertEqual(os.environ["GH_TOKEN"], TOKEN)

    def test_git_runs_with_hooks_turned_off(self):
        with mock.patch.object(self.cc.subprocess, "run") as run:
            self.cc.git("commit", "-m", "x")
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["git", "-c", "core.hooksPath=/dev/null"])
        self.assertEqual(argv[3:], ["commit", "-m", "x"])

    def test_push_runs_with_hooks_turned_off(self):
        with mock.patch.object(self.cc.subprocess, "run") as run:
            self.cc.push_branch("b")
        argv = run.call_args.args[0]
        self.assertIn("core.hooksPath=/dev/null", argv[:argv.index("push")])

    def test_push_still_sends_the_token_without_it_in_gits_environment(self):
        with mock.patch.object(self.cc.subprocess, "run") as run:
            self.cc.push_branch("b")
        self.assertNotIn("GH_TOKEN", run.call_args.kwargs["env"])
        self.assertTrue(any(BASIC in arg for arg in run.call_args.args[0]))


class GitSettingsPathsTest(GitSwabbedTestCase):
    def paths(self, git_dir, common_dir, **env):
        os.environ.update(env)

        def fake_git(*args):
            out = {"--git-dir": git_dir, "--git-common-dir": common_dir}[args[1]]
            return subprocess.CompletedProcess(args, 0, stdout=out + "\n", stderr="")

        with mock.patch.object(self.cc, "git", side_effect=fake_git):
            return self.cc.git_settings_paths()

    def test_worktree_watches_both_its_own_and_the_common_git_dir(self):
        paths = self.paths("/repo/.git/worktrees/wt", "/repo/.git", HOME="/home/u")
        for d in ("/repo/.git/worktrees/wt", "/repo/.git"):
            for name in ("config", "config.worktree", "hooks", "info"):
                self.assertIn(os.path.join(d, name), paths)

    def test_user_config_follows_xdg_config_home(self):
        paths = self.paths(".git", ".git", HOME="/home/u", XDG_CONFIG_HOME="/xdg")
        self.assertIn("/home/u/.gitconfig", paths)
        self.assertIn("/xdg/git/config", paths)
        self.assertIn("/xdg/git/attributes", paths)

    def test_user_config_defaults_to_home_config(self):
        paths = self.paths(".git", ".git", HOME="/home/u")
        self.assertIn("/home/u/.config/git/config", paths)


if __name__ == "__main__":
    unittest.main()
