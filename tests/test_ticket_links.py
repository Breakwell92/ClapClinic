"""Offline tests for DEV-219: the ticket channels (Jira, Linear, GitHub
issues) send first, and Slack, email, the webhook and the run summary link
to what they opened. Nothing is contacted."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, load_git_swabbed
from test_baseline import write_report
from test_linear import FakeLinear
from test_slack import CLASSIC, PR_URL, RUN_ENV, finding

JIRA_URL = "https://acme.atlassian.net"
LINEAR_URL = "https://linear.app/x/issue/SEC-42"
WEBHOOK = "https://example.invalid/hook"
LINEAR_LINE = f"Linear ticket: SEC-42 {LINEAR_URL}"
JIRA_LINE = f"Jira ticket: SEC-12 {JIRA_URL}/browse/SEC-12"
GITHUB_ISSUE = "https://github.com/example/repo/issues/7"


class RunTest(unittest.TestCase):
    """Whole runs through main(), with every channel's sending captured."""

    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="git-swabbed-tickets-")
        self.addCleanup(shutil.rmtree, self.state, ignore_errors=True)
        write_report(os.path.join(self.state, "osv-results.json"))

    def run_main(self, notify, linear=None, jira=None, **settings):
        cc = load_git_swabbed(self, {
            **RUN_ENV, "LOOKBACK_DAYS": "7", "EXPLOIT_SIGNALS": "false", "NOTIFY": notify,
            "SCAN_FILE": os.path.join(self.state, "osv-results.json"),
            "SEEN_FILE": os.path.join(self.state, "seen.json"),
            "GITHUB_STEP_SUMMARY": os.path.join(self.state, "summary.md"),
            "GITHUB_OUTPUT": os.path.join(self.state, "output"),
            "WEBHOOK_URL": WEBHOOK, "LINEAR_API_KEY": "k", "LINEAR_TEAM": "SEC",
            "JIRA_BASE_URL": JIRA_URL + "/", "JIRA_EMAIL": "a@b.test", "JIRA_API_TOKEN": "t",
            "JIRA_PROJECT_KEY": "SEC", **settings,
        })
        self.order, self.webhook = [], None
        linear = linear or FakeLinear()

        def post(url, payload, headers=None):
            if url == "https://other.invalid/x":
                raise RuntimeError("HTTP 500")
            if url == WEBHOOK:
                self.order.append("webhook")
                self.webhook = json.loads(json.dumps(payload))
                return ""
            if url.startswith(JIRA_URL):
                self.order.append("jira")
                if isinstance(jira, Exception):
                    raise jira
                return jira if jira is not None else {"key": "SEC-12"}
            if "issueCreate" in payload["query"]:
                self.order.append("linear")
            return linear(url, payload, headers)
        out = io.StringIO()
        with mock.patch.object(cc, "post_json", side_effect=post), \
                mock.patch.object(cc.urllib.request, "urlopen", side_effect=AssertionError("network")), \
                contextlib.redirect_stdout(out):
            code = cc.main()
        self.stdout = out.getvalue()
        with open(os.path.join(self.state, "summary.md")) as f:
            self.summary = f.read()
        return code

    def test_ticket_channels_send_first_and_the_others_link_to_them(self):
        self.assertEqual(self.run_main("webhook,linear,jira"), 0)
        self.assertEqual(self.order, ["linear", "jira", "webhook"])
        self.assertEqual(self.webhook["tickets"], [
            {"channel": "linear", "key": "SEC-42", "url": LINEAR_URL},
            {"channel": "jira", "key": "SEC-12", "url": f"{JIRA_URL}/browse/SEC-12"}])
        self.assertTrue(self.webhook["text"].startswith(f"{LINEAR_LINE}\n{JIRA_LINE}\n\n"))
        title = self.webhook["title"]
        self.assertTrue(self.summary.startswith(f"## {title}\n\n{LINEAR_LINE}\n{JIRA_LINE}\n\n"))

    def test_without_a_ticket_there_is_no_line_and_an_empty_list(self):
        self.assertEqual(self.run_main("webhook"), 0)
        self.assertEqual(self.webhook["tickets"], [])
        self.assertNotIn("ticket:", self.webhook["text"])
        self.assertNotIn("ticket:", self.summary)
        self.assertIn(self.webhook["text"], self.summary)

    def test_a_failed_ticket_channel_leaves_its_link_out_and_fails_the_run(self):
        self.assertEqual(self.run_main("jira,linear,webhook", jira=RuntimeError("HTTP 400: no")), 1)
        self.assertEqual(self.order, ["jira", "linear", "webhook"])
        self.assertEqual([t["key"] for t in self.webhook["tickets"]], ["SEC-42"])
        self.assertNotIn("Jira ticket", self.webhook["text"])
        self.assertIn("::error::jira notification failed: HTTP 400: no", self.stdout)

    def test_a_ticket_with_no_key_or_url_adds_no_link(self):
        linear = FakeLinear(created={"success": True, "issue": {"identifier": "SEC-42", "url": None}})
        self.assertEqual(self.run_main("linear,webhook", linear=linear), 0)
        self.assertEqual(self.webhook["tickets"], [])
        # A new state, so the same advisories are new again.
        self.setUp()
        self.assertEqual(self.run_main("jira,webhook", jira="not json"), 0)
        self.assertEqual(self.webhook["tickets"], [])

    def test_the_summary_is_written_even_when_a_channel_fails(self):
        self.assertEqual(self.run_main("webhook", WEBHOOK_URL="https://other.invalid/x"), 1)
        self.assertTrue(self.summary.startswith("## GitSwabbed"))

    def test_the_summary_is_written_when_the_job_is_cancelled_while_sending(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_main("linear,webhook", linear=mock.Mock(side_effect=KeyboardInterrupt))
        with open(os.path.join(self.state, "summary.md")) as f:
            self.assertTrue(f.read().startswith("## GitSwabbed"))

    def test_a_github_issue_link_reaches_the_others_and_auto_puts_tickets_first(self):
        def run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{GITHUB_ISSUE}\n", stderr="")
        with mock.patch.object(subprocess, "run", side_effect=run):
            self.assertEqual(self.run_main("webhook,github-issue", GH_TOKEN="t"), 0)
        self.assertTrue(self.webhook["text"].startswith(f"GitHub issue: #7 {GITHUB_ISSUE}\n\n"))
        self.setUp()
        self.assertEqual(self.run_main("auto", SLACK_WEBHOOK_URL=""), 0)
        self.assertEqual(self.order, ["jira", "linear", "webhook"])


class ChannelTest(GitSwabbedTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=CLASSIC, SMTP_HOST="smtp.example.test",
               EMAIL_TO="sec@example.test", GH_TOKEN="t")
    tickets = [{"channel": "linear", "key": "SEC-42", "url": LINEAR_URL}]

    def ctx(self, tickets=None, **extra):
        return {"findings": [finding("lodash", "HIGH", 0)], "triage": None, "pr_url": PR_URL,
                "agent_prompt": "", "tickets": self.tickets if tickets is None else tickets, **extra}

    def slack(self, ctx, url=CLASSIC):
        os.environ["SLACK_WEBHOOK_URL"] = url
        sent = []
        with mock.patch.object(self.cc, "post_json", lambda u, p, h=None: sent.append(p)):
            self.cc.notify_slack("T", "body", ctx)
        return sent[0]

    def test_slack_puts_the_ticket_after_the_fix_pr(self):
        text = self.slack(self.ctx())["text"]
        self.assertIn(f"Fix pull request: {PR_URL}\n\n{LINEAR_LINE}\n\n", text)
        self.assertNotIn("ticket:", self.slack(self.ctx(tickets=[]))["text"])

    def test_a_cut_slack_message_keeps_the_ticket(self):
        self.cc.SLACK_MAX_LENGTH = 400
        fs = [finding(f"pkg{i}", "HIGH", i) for i in range(30)]
        text = self.slack(self.ctx(findings=fs))["text"]
        self.assertLessEqual(len(text), 400)
        self.assertIn("... truncated", text)
        self.assertIn(LINEAR_LINE, text)

    def test_workflow_builder_gets_ticket_url(self):
        trigger = "https://hooks.slack.com/triggers/T0/1/abc"
        self.assertEqual(self.slack(self.ctx(), trigger)["ticket_url"], LINEAR_URL)
        self.assertEqual(self.slack(self.ctx(tickets=[]), trigger)["ticket_url"], "")

    def test_email_gets_the_body_it_is_given(self):
        sent = []

        @contextlib.contextmanager
        def smtp():
            yield mock.Mock(send_message=sent.append)
        with mock.patch.object(self.cc, "smtp_open", smtp):
            self.cc.notify_email("T", self.cc.with_tickets("body", self.tickets), self.ctx())
        self.assertEqual(sent[0].get_content(), f"{LINEAR_LINE}\n\nbody\n")

    def test_github_issue_returns_its_link(self):
        def run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{GITHUB_ISSUE}\n", stderr="")
        with mock.patch.object(self.cc.subprocess, "run", side_effect=run), \
                contextlib.redirect_stdout(io.StringIO()):
            ticket = self.cc.notify_github_issue("T", "b", self.ctx())
        self.assertEqual(ticket, {"channel": "github-issue", "key": "#7", "url": GITHUB_ISSUE})
        self.assertEqual(self.cc.ticket_lines([ticket]), f"GitHub issue: #7 {GITHUB_ISSUE}")

    def test_github_issue_output_that_is_not_an_issue_url_adds_no_link(self):
        def run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="created\n", stderr="")
        with mock.patch.object(self.cc.subprocess, "run", side_effect=run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(self.cc.notify_github_issue("T", "b", self.ctx()))


if __name__ == "__main__":
    unittest.main()
