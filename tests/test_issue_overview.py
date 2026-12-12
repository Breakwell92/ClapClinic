"""Offline tests for the short body Jira and GitHub issues get: counts, the
fix PR, the AI triage, the 5 most urgent advisories, the run link, and the
agent prompt whole or as a pointer, never cut. Nothing is contacted."""
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase
from test_slack import RUN_ENV, RUN_URL, finding

HEADER = "PROMPT FOR A CODING AGENT"
POINTER = ("The prompt for a coding agent is too long for this message: "
           f"see the run summary ({RUN_URL}).")
TITLE = "GitSwabbed: 500 new advisories"


def findings(n, severity="HIGH"):
    return [finding(f"pkg{i}", severity, i) for i in range(n)]


class IssueTestCase(GitSwabbedTestCase):
    env = dict(RUN_ENV, JIRA_BASE_URL="https://jira.example.test", JIRA_PROJECT_KEY="SEC",
               JIRA_EMAIL="bot@example.test", JIRA_API_TOKEN="token")

    def setUp(self):
        super().setUp()
        self.posted, self.issues = [], []

        def post(url, payload, headers=None):
            self.posted.append(payload)
            return {"key": "SEC-1"}

        def run(cmd, **kwargs):
            self.issues.append((cmd, kwargs.get("input")))
            return subprocess.CompletedProcess(
                cmd, 0, stdout="https://github.com/example/repo/issues/7\n", stderr="")

        for patcher in (
            mock.patch.object(self.cc, "post_json", side_effect=post),
            mock.patch.object(self.cc.subprocess, "run", side_effect=run),
            mock.patch.object(self.cc.urllib.request, "urlopen",
                              side_effect=AssertionError("network used")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ctx(self, fs, triage=None, pr_url=None, prompt=False):
        return {"findings": fs, "triage": triage, "pr_url": pr_url,
                "agent_prompt": self.cc.agent_prompt(fs) if prompt else ""}

    def jira(self, ctx):
        self.cc.notify_jira(TITLE, "the full list, which issues no longer get", ctx)
        return self.posted[-1]["fields"]["description"]

    def github(self, ctx):
        self.cc.notify_github_issue(TITLE, "the full list, which issues no longer get", ctx)
        cmd, stdin = self.issues[-1]
        self.assertEqual(cmd[cmd.index("--body-file") + 1], "-")
        return stdin

    def both(self, ctx):
        return {"jira": self.jira(ctx), "github-issue": self.github(ctx)}


class OverviewTest(IssueTestCase):
    def test_a_large_batch_gets_the_top_five_counts_and_the_run_link(self):
        fs = findings(1730)
        for name, sent in self.both(self.ctx(fs, triage="Verdict: urgent.",
                                             pr_url="https://x/pull/1", prompt=True)).items():
            with self.subTest(channel=name):
                parts = sent.split("\n\n")
                self.assertEqual(parts[0], "1730 advisories: 1730 high")
                self.assertEqual(parts[1:3], ["Fix pull request: https://x/pull/1", "Verdict: urgent."])
                listed = parts[3].splitlines()
                self.assertEqual(listed[0], "Most urgent 5 of 1730:")
                self.assertEqual([l.split()[1] for l in listed[1:]], [f"pkg{i}" for i in range(5)])
                self.assertEqual(parts[4], f"…and 1725 more. Full list and details: {RUN_URL}")
                self.assertTrue(sent.endswith(self.cc.agent_prompt(fs)))
                self.assertLess(len(sent), 8000)

    def test_the_most_urgent_come_first(self):
        fs = findings(8, "MODERATE")
        fs[6]["severity"] = "CRITICAL"
        fs[7]["known_exploited"] = True
        fs[5]["malicious"] = True
        sent = self.jira(self.ctx(fs))
        listed = [l.split()[1] for l in sent.split("\n\n")[1].splitlines()[1:]]
        self.assertEqual(listed, ["pkg5", "pkg7", "pkg6", "pkg0", "pkg1"])
        self.assertTrue(sent.split("\n\n")[0].startswith("8 advisories: 1 malicious · 1 critical · 6 moderate. 1 actively exploited."))

    def test_five_or_fewer_are_all_listed_with_no_more_line(self):
        sent = self.jira(self.ctx(findings(1)))
        self.assertEqual(sent.split("\n\n"), [
            "1 advisory: 1 high", "Advisories:\n" + self.cc.plain_summary(findings(1)),
            f"Full list and details: {RUN_URL}"])

    def test_without_a_run_link_every_advisory_is_listed_and_cut(self):
        self.cc.RUN_URL = ""
        for name, sent in self.both(self.ctx(findings(400))).items():
            with self.subTest(channel=name):
                self.assertIn("Advisories:\n- pkg0 ", sent)
                self.assertTrue(sent.endswith("\n\n... truncated."))
                limit = {"jira": 32000, "github-issue": 65000}[name]
                self.assertLessEqual(len(sent), limit)
                self.assertGreater(len(sent), limit - 400)


class PromptTest(IssueTestCase):
    def test_a_prompt_that_does_not_fit_becomes_a_pointer_never_cut(self):
        fs = findings(40)
        prompt = self.cc.agent_prompt(fs)
        triage = "y" * (32000 - len(prompt) // 2)
        sent = self.jira(self.ctx(fs, triage=triage, prompt=True))
        self.assertLessEqual(len(sent), 32000)
        self.assertNotIn(HEADER, sent)
        self.assertTrue(sent.endswith(POINTER))
        # It fits whole in the larger GitHub issue.
        self.assertTrue(self.github(self.ctx(fs, triage=triage, prompt=True)).endswith(prompt))

    def test_the_prompt_is_never_cut_whatever_the_size(self):
        fs = findings(40)
        prompt = self.cc.agent_prompt(fs)
        for extra in range(25000, 34000, 250):
            ctx = self.ctx(fs, triage="y" * extra, prompt=True)
            for name, sent in self.both(ctx).items():
                with self.subTest(extra=extra, channel=name):
                    self.assertEqual(HEADER in sent, prompt in sent)

    def test_the_pointer_has_no_link_outside_actions(self):
        self.cc.RUN_URL = ""
        self.assertEqual(self.cc.prompt_pointer(),
                         "The prompt for a coding agent is too long for this message: "
                         "see the run summary.")


class MentionTest(IssueTestCase):
    def test_the_mention_stays_last_after_a_cut(self):
        os.environ["ISSUE_MENTION"] = "@copilot please fix"
        self.cc.RUN_URL = ""
        sent = self.github(self.ctx(findings(800)))
        self.assertLessEqual(len(sent), 65000)
        self.assertTrue(sent.endswith("... truncated.\n\n@copilot please fix"))

    def test_the_mention_counts_towards_the_limit(self):
        # No line breaks, so the cut is exact and leaves no slack for the mention.
        os.environ["ISSUE_MENTION"] = "@copilot please fix"
        sent = self.github(self.ctx(findings(1), triage="z" * 100_000))
        self.assertEqual(len(sent), 65000)
        self.assertTrue(sent.endswith("\n\n@copilot please fix"))

    def test_a_short_issue_keeps_its_mention(self):
        os.environ["ISSUE_MENTION"] = "@copilot"
        sent = self.github(self.ctx(findings(1)))
        self.assertTrue(sent.endswith(f"Full list and details: {RUN_URL}\n\n@copilot"))


if __name__ == "__main__":
    unittest.main()
