"""Offline tests for fit() and the notifiers that cut messages to size."""
import os
import subprocess
import sys
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_fit), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import ClapClinicTestCase

RUN_URL = "https://github.com/example/repo/actions/runs/123"
RUN_ENV = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "example/repo",
    "GITHUB_RUN_ID": "123",
}
NOTE = f"... truncated. Full list: {RUN_URL}"


def long_body(size=100_000):
    """A body of exactly size characters made of numbered lines."""
    lines, total, n = [], 0, 0
    while total < size:
        line = f"- finding {n:06d}: " + "x" * 60
        lines.append(line)
        total += len(line) + 1
        n += 1
    return "\n".join(lines)[:size]


class FitTest(ClapClinicTestCase):
    env = RUN_ENV

    def test_run_url_comes_from_the_environment(self):
        self.assertEqual(self.cc.RUN_URL, RUN_URL)

    def test_short_body_is_unchanged(self):
        body = "line one\nline two"
        self.assertIs(self.cc.fit(body, 100), body)

    def test_body_exactly_at_the_limit_is_unchanged(self):
        body = "a" * 50
        self.assertEqual(self.cc.fit(body, 50), body)

    def test_long_body_is_cut_at_a_line_boundary_with_the_run_link(self):
        body = long_body()
        result = self.cc.fit(body, 5000)
        self.assertLessEqual(len(result), 5000)
        self.assertTrue(result.endswith(NOTE))
        kept = result[: -len(NOTE)].rstrip("\n")
        # Everything kept is whole lines from the start of the body.
        self.assertTrue(body.startswith(kept))
        self.assertEqual(body[len(kept)], "\n")
        # And it keeps as much as fits, not just a little.
        self.assertGreater(len(kept), 5000 - len(NOTE) - 100)

    def test_without_a_run_url_the_note_has_no_link(self):
        self.cc.RUN_URL = ""
        result = self.cc.fit(long_body(), 5000)
        self.assertLessEqual(len(result), 5000)
        self.assertTrue(result.endswith("\n\n... truncated."))

    def test_one_long_line_is_cut_mid_line(self):
        result = self.cc.fit("y" * 10_000, 1000)
        self.assertEqual(len(result), 1000)
        self.assertTrue(result.startswith("y" * 100))
        self.assertTrue(result.endswith(NOTE))

    def test_early_line_break_does_not_throw_away_the_rest(self):
        # The only line break is near the start; cutting there would keep
        # almost nothing, so cut mid-line instead.
        body = "Header\n" + "y" * 10_000
        result = self.cc.fit(body, 1000)
        self.assertEqual(len(result), 1000)
        self.assertTrue(result.startswith("Header\nyyy"))
        self.assertTrue(result.endswith(NOTE))

    def test_limit_smaller_than_the_note_still_fits(self):
        self.assertLessEqual(len(self.cc.fit(long_body(), 10)), 10)


class NotifierSizeTest(ClapClinicTestCase):
    env = dict(
        RUN_ENV,
        SLACK_WEBHOOK_URL="https://hooks.example.test/slack",
        SLACK_MENTION="<!here>",
        JIRA_BASE_URL="https://jira.example.test",
        JIRA_EMAIL="bot@example.test",
        JIRA_API_TOKEN="token",
        JIRA_PROJECT_KEY="SEC",
    )

    def setUp(self):
        super().setUp()
        self.posted = []
        patcher = mock.patch.object(
            self.cc, "post_json",
            side_effect=lambda url, payload, headers=None: self.posted.append(payload) or {"key": "SEC-1"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.issue_cmds = []

        def fake_run(cmd, **kwargs):
            self.issue_cmds.append((cmd, kwargs.get("input")))
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/example/repo/issues/7\n", stderr="")

        patcher = mock.patch.object(self.cc.subprocess, "run", side_effect=fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def slack_text(self, body):
        self.cc.notify_slack("Clap Clinic: 500 new advisories", body, {})
        return self.posted[-1]["text"]

    def jira_description(self, body):
        self.cc.notify_jira("Clap Clinic: 500 new advisories", body, {})
        return self.posted[-1]["fields"]["description"]

    def issue_body(self, body):
        self.cc.notify_github_issue("Clap Clinic: 500 new advisories", body, {})
        cmd, stdin = self.issue_cmds[-1]
        self.assertEqual(cmd[cmd.index("--body-file") + 1], "-")
        self.assertNotIn("--body", cmd)
        return stdin

    def test_large_body_fits_each_channel_and_ends_with_the_run_link(self):
        body = long_body()
        for name, send, limit in (
            ("slack", self.slack_text, 39_000),
            ("jira", self.jira_description, 32_000),
            ("github-issue", self.issue_body, 65_000),
        ):
            with self.subTest(channel=name):
                sent = send(body)
                self.assertLessEqual(len(sent), limit)
                # Cut close to the limit, not far short of it.
                self.assertGreater(len(sent), limit - 200)
                self.assertTrue(sent.endswith(NOTE), sent[-120:])

    def test_slack_prefix_counts_towards_the_limit(self):
        # No line breaks in the body, so the cut is exact and leaves no slack
        # for a prefix that was not counted.
        text = self.slack_text("z" * 100_000)
        self.assertTrue(text.startswith("<!here> *Clap Clinic: 500 new advisories*\n\nzzz"))
        self.assertEqual(len(text), 39_000)
        self.assertTrue(text.endswith(NOTE))

    def test_short_body_is_sent_unchanged(self):
        body = "1 new advisory\n- left-pad: Fresh advisory"
        self.assertEqual(
            self.slack_text(body), f"<!here> *Clap Clinic: 500 new advisories*\n\n{body}"
        )
        self.assertEqual(self.jira_description(body), body)
        self.assertEqual(self.issue_body(body), body)

    def test_issue_mention_survives_the_cut(self):
        os.environ["ISSUE_MENTION"] = "@copilot please fix"
        sent = self.issue_body(long_body())
        self.assertLessEqual(len(sent), 65_000)
        self.assertTrue(sent.endswith(f"{NOTE}\n\n@copilot please fix"))

    def test_issue_mention_is_counted_towards_the_limit(self):
        # No line breaks, so the cut is exact and leaves no slack for the mention.
        os.environ["ISSUE_MENTION"] = "@copilot please fix"
        sent = self.issue_body("z" * 100_000)
        self.assertEqual(len(sent), 65_000)
        self.assertTrue(sent.endswith("\n\n@copilot please fix"))

    def test_short_issue_body_keeps_its_mention(self):
        os.environ["ISSUE_MENTION"] = "@copilot"
        self.assertEqual(self.issue_body("short"), "short\n\n@copilot")


class NotificationBodyTest(ClapClinicTestCase):
    env = RUN_ENV

    def finding(self, n):
        return {
            "id": f"GHSA-test-{n:04d}-0001", "package": f"pkg-{n}", "ecosystem": "npm",
            "installed_version": "1.0.0", "fixed_versions": ["1.0.1"], "severity": "HIGH",
            "lockfile": "package-lock.json", "summary": "x" * 200, "published": "2026-12-09",
            "url": f"https://osv.dev/vulnerability/GHSA-test-{n:04d}-0001",
        }

    def test_fix_pr_link_survives_truncation(self):
        findings = [self.finding(n) for n in range(1000)]
        pr = "https://github.com/example/repo/pull/9"
        body = self.cc.notification_body(findings, "Triage notes", pr, "Agent prompt " * 500)
        self.assertGreater(len(body), 100_000)
        for limit in (self.cc.SLACK_LIMIT, self.cc.JIRA_LIMIT, self.cc.GITHUB_ISSUE_LIMIT):
            with self.subTest(limit=limit):
                sent = self.cc.fit(body, limit)
                self.assertIn(f"Fix pull request: {pr}", sent)
                self.assertTrue(sent.endswith(NOTE))

    def test_parts_and_their_order(self):
        body = self.cc.notification_body([self.finding(1)], " Triage ", "PR-URL", "PROMPT")
        parts = body.split("\n\n")
        self.assertEqual(parts[0], "Fix pull request: PR-URL")
        self.assertEqual(parts[1:3], ["Triage", "Matched advisories:"])
        self.assertIn("pkg-1", parts[3])
        self.assertEqual(parts[4:], [f"Workflow run: {RUN_URL}", "PROMPT"])

    def test_optional_parts_are_left_out(self):
        self.cc.RUN_URL = ""
        body = self.cc.notification_body([self.finding(1)], None, None, "")
        self.assertEqual(body, self.cc.plain_summary([self.finding(1)]))


if __name__ == "__main__":
    unittest.main()
