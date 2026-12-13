"""Offline tests for DEV-220: the run's AI tokens and cost in every
notification, and ai-usage-in-notifications to turn them off. Nothing is
contacted."""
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

from helpers import load_git_swabbed, write_config
from test_fix_pr import FixPrTestCase
from test_linear import BASE as LINEAR_ENV
from test_linear import FakeLinear
from test_slack import CLASSIC, PR_URL, RUN_ENV, WORKFLOW, finding

LINE = "AI: 13.9k tokens, about $0.03 (claude-sonnet-5-5)"  # triage and fix
ENV = dict(RUN_ENV, **LINEAR_ENV, SLACK_WEBHOOK_URL=CLASSIC, JIRA_BASE_URL="https://acme.atlassian.net", JIRA_EMAIL="a@b.test",
           JIRA_API_TOKEN="t", JIRA_PROJECT_KEY="SEC", WEBHOOK_URL="https://example.invalid/hook",
           SMTP_HOST="smtp.example.test", EMAIL_TO="sec@example.test", GH_TOKEN="t",
           GOOGLE_SHEETS_ID="sheet-id")


def use_ai(cc, use="triage", model="claude-sonnet-5-5", tokens=(5120, 610, 1000, 200),
           provider="anthropic"):
    """Records AI calls as the real code does after an API call."""
    cc.record_ai_usage(use, "api", provider, model, tokens, 1.0)


class LineTestCase(unittest.TestCase):
    def load(self, **settings):
        self.cc = load_git_swabbed(self, {**ENV, **settings})
        return self.cc

    def ctx(self, findings=None):
        return {"findings": findings or [finding("lodash", "HIGH", 0)], "triage": None,
                "pr_url": PR_URL, "agent_prompt": "", "tickets": []}


class LineTest(LineTestCase):
    def setUp(self):
        self.load()

    def test_the_line_sums_tokens_and_cost(self):
        use_ai(self.cc)
        # 5120 + 610 + 1000 + 200 tokens; Sonnet 5.5 prices: about $0.0189.
        self.assertEqual(self.cc.ai_usage_line(), "AI: 6.9k tokens, about $0.02 (claude-sonnet-5-5)")
        use_ai(self.cc, use="fix")
        self.assertEqual(self.cc.ai_usage_line(), LINE)

    def test_it_names_each_model_once(self):
        use_ai(self.cc)
        use_ai(self.cc, use="fix", model="claude-opus-5-5")
        use_ai(self.cc, use="fix")
        self.assertTrue(self.cc.ai_usage_line().endswith("(claude-sonnet-5-5, claude-opus-5-5)"))

    def test_an_unknown_cost_says_so(self):
        use_ai(self.cc, provider="openai", model="gpt-x", tokens=(3000, 400, 0, 0))
        self.assertEqual(self.cc.ai_usage_line(), "AI: 3.4k tokens, cost unknown (gpt-x)")
        # One unknown cost makes the total unknown too.
        use_ai(self.cc, use="fix")
        self.assertIn("cost unknown", self.cc.ai_usage_line())

    def test_a_tiny_cost_is_under_a_cent(self):
        use_ai(self.cc, model="claude-haiku-5-5", tokens=(850, 0, 0, 0))
        self.assertEqual(self.cc.ai_usage_line(), "AI: 850 tokens, under $0.01 (claude-haiku-5-5)")

    def test_token_counts_are_short(self):
        for n, text in ((0, "0"), (999, "999"), (1000, "1k"), (5700, "5.7k"), (12_000, "12k"),
                        (999_949, "999.9k"), (999_950, "1M"), (999_999, "1M"), (1_000_000, "1M"),
                        (1_250_000, "1.2M")):
            with self.subTest(n):
                self.assertEqual(self.cc.short_count(n), text)

    def test_no_ai_means_no_line(self):
        self.assertEqual(self.cc.ai_usage_line(), "")
        self.assertIsNone(self.cc.ai_usage_field())
        self.assertNotIn("AI:", self.cc.notification_body([finding("x", "HIGH", 0)], None, None, ""))

    def test_false_turns_it_off(self):
        for value in ("false", "FALSE"):
            with self.subTest(value), mock.patch.dict(os.environ,
                                                      {"AI_USAGE_IN_NOTIFICATIONS": value}):
                use_ai(self.cc)
                self.assertEqual(self.cc.ai_usage_line(), "")
                self.assertIsNone(self.cc.ai_usage_field())

    def test_any_other_value_turns_it_off_and_warns_once(self):
        use_ai(self.cc)
        for value in ("no", "off", "0", "flase"):
            with self.subTest(value), mock.patch.dict(os.environ,
                                                      {"AI_USAGE_IN_NOTIFICATIONS": value}):
                self.cc.AI_USAGE_WARNED.clear()
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(self.cc.ai_usage_line(), "")
                    self.assertIsNone(self.cc.ai_usage_field())
                self.assertEqual(out.getvalue().count(
                    f"::warning::ai-usage-in-notifications is '{value}', not true or false"), 1)
        for value in ("", "true", " TRUE "):
            with self.subTest(value), mock.patch.dict(os.environ,
                                                      {"AI_USAGE_IN_NOTIFICATIONS": value}):
                self.assertNotEqual(self.cc.ai_usage_line(), "")

    def test_the_webhook_cost_is_rounded(self):
        # 0.1 + 0.2 is 0.30000000000000004 in floating point.
        for use, cost in (("triage", 0.1), ("fix", 0.2)):
            self.cc.record_ai_usage(use, "claude-code", "anthropic", "m", (1, 1, 0, 0), 1.0,
                                    cost=cost, cost_source="claude-code")
        self.assertEqual(self.cc.ai_usage_field()["cost_usd"], 0.3)

    def test_the_fix_line_counts_only_the_fix(self):
        use_ai(self.cc)
        self.assertEqual(self.cc.ai_usage_line(uses=("fix",), label="AI for this fix"), "")
        use_ai(self.cc, use="fix", model="claude-opus-5-5", tokens=(100, 10, 0, 0))
        self.assertEqual(self.cc.ai_usage_line(uses=("fix",), label="AI for this fix"),
                         "AI for this fix: 110 tokens, under $0.01 (claude-opus-5-5)")


class ChannelTest(LineTestCase):
    """Each channel, with AI used (on by default) and with the setting off."""

    def channels(self, ctx=None, ai=True, **settings):
        """What each channel sends, by name, for one run's AI use."""
        cc = self.load(**settings)
        if ai:
            use_ai(cc)
            use_ai(cc, use="fix")
        ctx = ctx or self.ctx()
        body = cc.notification_body(ctx["findings"], None, PR_URL, "")
        sent = {}

        def post(url, payload, headers=None):
            if url.startswith("https://hooks.slack.com"):
                sent["slack"] = payload
            elif url.startswith("https://acme.atlassian.net"):
                sent["jira"] = payload["fields"]["description"]
                return {"key": "SEC-12"}
            elif url == ENV["WEBHOOK_URL"]:
                sent["webhook"] = json.loads(json.dumps(payload))
            elif "sheets" in url:
                sent["sheets"] = payload["values"]
            else:
                if "issueCreate" in payload["query"]:
                    sent["linear"] = payload["variables"]["input"]["description"]
                return FakeLinear()(url, payload, headers)
            return ""

        def run(cmd, **kwargs):
            sent["github-issue"] = kwargs["input"]
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/e/r/issues/7\n",
                                               stderr="")

        @contextlib.contextmanager
        def smtp():
            yield mock.Mock(send_message=lambda msg: sent.__setitem__("email", msg.get_content()))

        class Empty:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"{}"

        with mock.patch.object(cc, "post_json", side_effect=post), \
                mock.patch.object(cc.subprocess, "run", side_effect=run), \
                mock.patch.object(cc, "smtp_open", smtp), \
                mock.patch.object(cc, "google_access_token", return_value="token"), \
                mock.patch.object(cc.urllib.request, "urlopen", return_value=Empty()), \
                contextlib.redirect_stdout(io.StringIO()):
            for name in ("slack", "jira", "linear", "email", "webhook", "github-issue",
                         "google-sheets"):
                cc.CHANNELS[name][1]("T", body, ctx)
        sent["body"] = body
        return sent

    def test_every_channel_ends_with_the_line_by_default(self):
        sent = self.channels(ISSUE_MENTION="@copilot")
        self.assertTrue(sent["body"].endswith(f"\n\n{LINE}"))
        self.assertTrue(sent["slack"]["text"].endswith(f"\n\n{LINE}"))
        self.assertTrue(sent["jira"].endswith(f"\n\n{LINE}"))
        self.assertTrue(sent["linear"].endswith(f"\n\n{LINE}"))
        self.assertTrue(sent["email"].endswith(f"\n\n{LINE}\n"))
        self.assertTrue(sent["webhook"]["text"].endswith(f"\n\n{LINE}"))
        # The mention stays last: it is what triggers a bot.
        self.assertTrue(sent["github-issue"].endswith(f"\n\n{LINE}\n\n@copilot"))

    def test_the_webhook_gets_a_structured_field(self):
        usage = self.channels()["webhook"]["ai_usage"]
        self.assertEqual(usage["tokens"], 2 * 6930)
        self.assertAlmostEqual(usage["cost_usd"], self.cc.ai_totals()[1])
        self.assertEqual([u["use"] for u in usage["uses"]], ["triage", "fix"])
        self.assertEqual(usage["uses"][0]["model"], "claude-sonnet-5-5")

    def test_the_sheet_gets_two_columns_at_the_end(self):
        header, row = self.channels()["sheets"]
        self.assertEqual(header[-3:], ["New dependency", "AI tokens for this run",
                                       "AI cost for this run (USD)"])
        self.assertEqual(len(row), len(header))
        self.assertEqual(row[-2:], ["13860", f"{self.cc.ai_totals()[1]:.4f}"])

    def test_an_unknown_cost_in_the_sheet(self):
        cc = self.load()
        use_ai(cc, provider="openai", model="gpt-x")
        sent = []
        with mock.patch.object(cc, "google_access_token", return_value="token"), \
                mock.patch.object(cc.urllib.request, "urlopen",
                                  side_effect=lambda *a, **k: io.BytesIO(b'{"values": [["Date"]]}')), \
                mock.patch.object(cc, "post_json", lambda url, data, headers: sent.append(data)):
            cc.notify_google_sheets("T", "b", self.ctx())
        self.assertEqual(sent[0]["values"][0][-1], "unknown")

    def test_false_leaves_it_out_of_every_channel(self):
        sent = self.channels(AI_USAGE_IN_NOTIFICATIONS="false")
        for name in ("body", "jira", "linear", "email", "github-issue"):
            with self.subTest(name):
                self.assertNotIn("tokens", sent[name])
        self.assertNotIn("tokens", sent["slack"]["text"])
        self.assertIsNone(sent["webhook"]["ai_usage"])
        self.assertNotIn("tokens", sent["webhook"]["text"])
        self.assertEqual(sent["sheets"][1][-2:], ["", ""])

    def test_no_ai_leaves_it_out_of_every_channel(self):
        sent = self.channels(ai=False)
        for name in ("body", "jira", "linear", "email", "github-issue"):
            with self.subTest(name):
                self.assertNotIn("tokens", sent[name])
        self.assertNotIn("tokens", sent["slack"]["text"])
        self.assertIsNone(sent["webhook"]["ai_usage"])
        self.assertEqual(sent["sheets"][1][-2:], ["", ""])

    def test_workflow_builder_summary_has_it(self):
        sent = self.channels(SLACK_WEBHOOK_URL=WORKFLOW)
        self.assertTrue(sent["slack"]["summary"].endswith(f"\n\n{LINE}"))
        sent = self.channels(SLACK_WEBHOOK_URL=WORKFLOW, AI_USAGE_IN_NOTIFICATIONS="false")
        self.assertNotIn("tokens", sent["slack"]["summary"])


class CutTest(LineTestCase):
    """A message cut to fit a channel keeps the line."""

    def setUp(self):
        self.load(SLACK_WEBHOOK_URL=CLASSIC)
        use_ai(self.cc)
        self.line = self.cc.ai_usage_line()
        self.many = [finding(f"pkg{i}", "HIGH", i) for i in range(60)]

    def test_slack(self):
        self.cc.SLACK_MAX_LENGTH = 400
        sent = []
        with mock.patch.object(self.cc, "post_json", lambda u, p, h=None: sent.append(p)):
            self.cc.notify_slack("T", "body", self.ctx(self.many))
        text = sent[0]["text"]
        self.assertLessEqual(len(text), 400)
        self.assertIn("... truncated", text)
        self.assertTrue(text.endswith(f"\n\n{self.line}"))

    def slack_with_prompt(self, url, limit):
        """A message whose agent prompt fits the limit only without the line."""
        self.cc.SLACK_MAX_LENGTH = limit
        sent = []
        ctx = dict(self.ctx(), agent_prompt="PROMPT START\n" + "p" * 200 + "\nPROMPT END")
        os.environ["SLACK_WEBHOOK_URL"] = url
        with mock.patch.object(self.cc, "post_json", lambda u, p, h=None: sent.append(p)):
            self.cc.notify_slack("T", "body", ctx)
        return sent[0]

    def test_slack_keeps_the_prompt_whole_or_points_to_it(self):
        with mock.patch.dict(os.environ, {"AI_USAGE_IN_NOTIFICATIONS": "false"}):
            sent = []
            ctx = dict(self.ctx(), agent_prompt="PROMPT START\n" + "p" * 200 + "\nPROMPT END")
            with mock.patch.object(self.cc, "post_json", lambda u, p, h=None: sent.append(p)):
                self.cc.notify_slack("T", "body", ctx)
            whole = len(sent[0]["text"])
        # Room for the prompt, but not for the prompt and the line.
        text = self.slack_with_prompt(CLASSIC, whole + 10)["text"]
        self.assertNotIn("PROMPT START", text)
        self.assertIn("too long for this message", text)
        self.assertTrue(text.endswith(f"\n\n{self.line}"))
        # With room for both, the prompt is whole.
        text = self.slack_with_prompt(CLASSIC, whole + len(self.line) + 2)["text"]
        self.assertIn("PROMPT END", text)
        self.assertTrue(text.endswith(f"\n\n{self.line}"))

    def test_a_cut_workflow_builder_summary_keeps_it(self):
        self.cc.SLACK_MAX_LENGTH = 400
        sent = []
        os.environ["SLACK_WEBHOOK_URL"] = WORKFLOW
        with mock.patch.object(self.cc, "post_json", lambda u, p, h=None: sent.append(p)):
            self.cc.notify_slack("T", "body", self.ctx(self.many))
        summary = sent[0]["summary"]
        self.assertLessEqual(len(summary), 400)
        self.assertIn("... truncated", summary)
        self.assertTrue(summary.endswith(f"\n\n{self.line}"))

    def test_issue_prompt_is_whole_or_a_pointer(self):
        prompt = "PROMPT START\n" + "p" * 200 + "\nPROMPT END"
        ctx = dict(self.ctx(), agent_prompt=prompt)
        with mock.patch.dict(os.environ, {"AI_USAGE_IN_NOTIFICATIONS": "false"}):
            whole = len(self.cc.issue_body(ctx, 10_000))
        body = self.cc.issue_body(ctx, whole + 10)
        self.assertNotIn("PROMPT START", body)
        self.assertIn("too long for this message", body)
        self.assertTrue(body.endswith(f"\n\n{self.line}"))
        body = self.cc.issue_body(ctx, whole + len(self.line) + 2)
        self.assertIn(prompt, body)
        self.assertTrue(body.endswith(f"\n\n{self.line}"))

    def test_a_limit_too_small_for_the_line_leaves_it_out(self):
        for limit in (20, 2 * len(self.line) + 3):
            with self.subTest(limit):
                body = self.cc.issue_body(self.ctx(self.many), limit)
                self.assertLessEqual(len(body), limit)
                self.assertNotIn("tokens", body)
                self.assertLessEqual(len(self.cc.with_ai_line("x" * 500, limit)), limit)
        body = self.cc.issue_body(self.ctx(self.many), 2 * len(self.line) + 4)
        self.assertTrue(body.endswith(self.line))

    def test_issues(self):
        for limit in (300, 1000):
            with self.subTest(limit):
                body = self.cc.issue_body(self.ctx(self.many), limit)
                self.assertLessEqual(len(body), limit)
                self.assertTrue(body.endswith(f"\n\n{self.line}"))

    def test_a_github_issue_keeps_line_and_mention(self):
        self.cc.GITHUB_ISSUE_LIMIT = 500
        sent = []

        def run(cmd, **kwargs):
            sent.append(kwargs["input"])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        with mock.patch.dict(os.environ, {"ISSUE_MENTION": "@copilot", "GH_TOKEN": "t"}), \
                mock.patch.object(self.cc.subprocess, "run", side_effect=run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.cc.notify_github_issue("T", "b", self.ctx(self.many))
        self.assertLessEqual(len(sent[0]), 500)
        self.assertTrue(sent[0].endswith(f"\n\n{self.line}\n\n@copilot"))

    def test_without_ai_a_cut_is_unchanged(self):
        # What issue_body made before DEV-220, step by step.
        cc = self.load()
        ctx = self.ctx(self.many)
        args = (ctx["findings"], None, PR_URL, "")
        rest = len(cc.issue_overview(*args, prompt_fits=False, list_room=0))
        before = cc.fit(cc.issue_overview(*args, prompt_fits=False, list_room=300 - rest), 300)
        self.assertEqual(cc.issue_body(ctx, 300), before)


class FixPrLineTest(FixPrTestCase):
    def test_the_fix_pr_names_what_its_ai_fix_used(self):
        use_ai(self.cc)
        use_ai(self.cc, use="fix", model="claude-opus-5-5")
        with mock.patch.object(self.cc, "remaining_keys", return_value=set()):
            self.cc.create_fix_pr([self.lock_finding], None)
        self.assertTrue(self.body().endswith(
            "\n\nAI for this fix: 6.9k tokens, about $0.03 (claude-opus-5-5)"))

    def test_no_ai_fix_means_no_line(self):
        use_ai(self.cc)  # triage only
        with mock.patch.object(self.cc, "remaining_keys", return_value=set()):
            self.cc.create_fix_pr([self.lock_finding], None)
        self.assertNotIn("AI for this fix", self.body())

    def test_false_leaves_it_out(self):
        os.environ["AI_USAGE_IN_NOTIFICATIONS"] = "false"
        use_ai(self.cc, use="fix")
        with mock.patch.object(self.cc, "remaining_keys", return_value=set()):
            self.cc.create_fix_pr([self.lock_finding], None)
        self.assertNotIn("AI for this fix", self.body())


class ConfigTest(unittest.TestCase):
    def load(self, settings):
        folder = tempfile.mkdtemp(prefix="git-swabbed-config-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = write_config(os.path.join(folder, "c.yml"), settings)
        with contextlib.redirect_stdout(io.StringIO()):
            return load_git_swabbed(self, {**ENV, "CONFIG_FILE": path})

    def test_the_file_can_turn_it_off(self):
        cc = self.load({"ai": {"usage-in-notifications": False}})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        use_ai(cc)
        self.assertEqual(cc.ai_usage_line(), "")

    def test_the_file_takes_only_true_or_false(self):
        cc = self.load({"ai": {"usage-in-notifications": "no"}})
        self.assertTrue(any("usage-in-notifications" in e for e in cc.CONFIG_ERRORS),
                        cc.CONFIG_ERRORS)


class WiringTest(unittest.TestCase):
    def test_action_yml_passes_the_input(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "action.yml")) as f:
            text = f.read()
        self.assertIn("  ai-usage-in-notifications:\n", text)
        self.assertIn("AI_USAGE_IN_NOTIFICATIONS: ${{ inputs.ai-usage-in-notifications }}", text)


if __name__ == "__main__":
    unittest.main()
