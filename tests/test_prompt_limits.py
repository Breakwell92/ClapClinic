"""Offline tests for limited_body(): Jira and GitHub issues cut long messages,
and the agent prompt is sent whole or replaced by a pointer, never cut."""
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase
from test_slack import RUN_ENV, RUN_URL, NOTE, finding

HEADER = "PROMPT FOR A CODING AGENT"
POINTER = ("The prompt for a coding agent is too long for this message: "
           f"see the run summary ({RUN_URL}).")


def findings(n):
    return [finding(f"pkg{i}", "HIGH", i) for i in range(n)]


class LimitedBodyTest(GitSwabbedTestCase):
    env = dict(RUN_ENV)

    def build(self, n, triage=None, pr_url=None, prompt=True):
        fs = findings(n)
        text = self.cc.agent_prompt(fs) if prompt else ""
        body = self.cc.notification_body(fs, triage, pr_url, text)
        ctx = {"findings": fs, "pr_url": pr_url, "triage": triage, "agent_prompt": text}
        return body, ctx, text

    def test_a_body_that_fits_is_unchanged(self):
        body, ctx, text = self.build(10)
        self.assertTrue(body.endswith(text))
        self.assertEqual(self.cc.limited_body(body, ctx, 32000), body)

    def test_just_over_the_limit_the_prompt_moves_above_the_list_whole(self):
        body, ctx, text = self.build(60, triage="Verdict: urgent.", pr_url="https://x/pull/1")
        limit = len(body) - 500
        out = self.cc.limited_body(body, ctx, limit)
        self.assertLessEqual(len(out), limit)
        self.assertIn(text, out)
        self.assertLess(out.index(text), out.index("Matched advisories:"))
        self.assertTrue(out.startswith("Fix pull request: https://x/pull/1\n\nVerdict: urgent."))
        self.assertTrue(out.endswith(NOTE))
        # Without the move, fit() would have cut inside the prompt.
        self.assertNotIn(text, self.cc.fit(body, limit))
        self.assertIn(HEADER, self.cc.fit(body, limit))

    def test_a_large_batch_keeps_the_prompt_whole_above_the_list(self):
        # Like DEV-195's 1,730 advisories: the prompt (capped at 30 advisories)
        # used to be cut off entirely.
        body, ctx, text = self.build(400)
        self.assertNotIn(HEADER, self.cc.fit(body, 32000))
        out = self.cc.limited_body(body, ctx, 32000)
        self.assertLessEqual(len(out), 32000)
        self.assertIn(text, out)
        self.assertLess(out.index(text), out.index("Matched advisories:"))
        self.assertTrue(out.endswith(NOTE))

    def test_a_prompt_that_would_leave_no_room_for_the_list_becomes_a_pointer(self):
        body, ctx, text = self.build(60)
        limit = len(text) + self.cc.PROMPT_LIST_ROOM // 2
        out = self.cc.limited_body(body, ctx, limit)
        self.assertNotIn(HEADER, out)
        self.assertIn(POINTER, out)

    def test_the_prompt_is_never_cut_whatever_the_size(self):
        for n in range(5, 400, 13):
            body, ctx, text = self.build(n)
            for limit in (32000, 65000):
                with self.subTest(n=n, limit=limit):
                    out = self.cc.limited_body(body, ctx, limit)
                    self.assertLessEqual(len(out), limit)
                    self.assertEqual(HEADER in out, text in out)
                    self.assertTrue(text in out or POINTER in out)

    def test_without_a_prompt_it_is_plain_fit(self):
        body, ctx, _ = self.build(400, prompt=False)
        self.assertEqual(self.cc.limited_body(body, ctx, 32000), self.cc.fit(body, 32000))

    def test_the_pointer_has_no_link_outside_actions(self):
        cc = self.cc
        with mock.patch.object(cc, "RUN_URL", ""):
            self.assertEqual(cc.prompt_pointer(),
                             "The prompt for a coding agent is too long for this message: "
                             "see the run summary.")


class ChannelTest(GitSwabbedTestCase):
    env = dict(RUN_ENV, JIRA_BASE_URL="https://jira.example.test", JIRA_PROJECT_KEY="SEC",
               JIRA_EMAIL="a@b.test", JIRA_API_TOKEN="t", ISSUE_MENTION="@coding-agent fix these")

    def ctx(self, n):
        fs = findings(n)
        text = self.cc.agent_prompt(fs)
        return self.cc.notification_body(fs, None, None, text), {
            "findings": fs, "pr_url": None, "triage": None, "agent_prompt": text}, text

    def test_jira_gets_the_prompt_whole(self):
        body, ctx, text = self.ctx(150)
        self.assertGreater(len(body), self.cc.JIRA_LIMIT)
        sent = []
        with mock.patch.object(self.cc, "post_json",
                               lambda url, payload, headers=None: sent.append(payload) or {"key": "SEC-1"}):
            self.cc.notify_jira("t", body, ctx)
        description = sent[0]["fields"]["description"]
        self.assertLessEqual(len(description), self.cc.JIRA_LIMIT)
        self.assertIn(text, description)
        self.assertTrue(description.endswith(NOTE))

    def test_github_issue_gets_the_prompt_whole_and_the_mention_last(self):
        body, ctx, text = self.ctx(300)
        self.assertGreater(len(body), self.cc.GITHUB_ISSUE_LIMIT)
        runs = []
        done = subprocess.CompletedProcess([], 0, "https://github.com/x/y/issues/1\n", "")
        with mock.patch.object(self.cc.subprocess, "run",
                               side_effect=lambda cmd, **kw: runs.append(kw["input"]) or done):
            self.cc.notify_github_issue("t", body, ctx)
        issue = runs[0]
        self.assertLessEqual(len(issue), self.cc.GITHUB_ISSUE_LIMIT)
        self.assertIn(text, issue)
        self.assertTrue(issue.endswith(f"{NOTE}\n\n@coding-agent fix these"))


if __name__ == "__main__":
    unittest.main()
