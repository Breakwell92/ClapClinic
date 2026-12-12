"""Offline tests for notify_slack(): classic incoming webhooks, Workflow
Builder webhook triggers, and the slack-max-length setting."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import ClapClinicTestCase, load_clap_clinic

CLASSIC = "https://hooks.slack.com/services/T000/B000/xyz"
WORKFLOW = "https://hooks.slack.com/triggers/T000/123/abc"
RUN_ENV = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "example/repo",
    "GITHUB_RUN_ID": "123",
}
RUN_URL = "https://github.com/example/repo/actions/runs/123"
TITLE = "Clap Clinic: 89 new advisories affecting example/repo"
BODY = "\n".join(f"- finding {n:03d}: " + "x" * 180 for n in range(89))  # ~17,600 characters
CTX = {"findings": [{}] * 89, "pr_url": "https://github.com/example/repo/pull/5"}


class SlackTestCase(ClapClinicTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=CLASSIC)

    def send(self, ctx=CTX, body=BODY):
        posted = []
        with mock.patch.object(self.cc, "post_json",
                               side_effect=lambda url, payload, headers=None: posted.append((url, payload))):
            self.cc.notify_slack(TITLE, body, ctx)
        self.assertEqual(len(posted), 1)
        return posted[0]


class ClassicWebhookTest(SlackTestCase):
    def test_payload_is_text_only_and_keeps_the_large_limit(self):
        url, payload = self.send()
        self.assertEqual(url, CLASSIC)
        self.assertEqual(set(payload), {"text"})
        self.assertIn("finding 088", payload["text"])  # 17,600 characters fit


class ClassicWebhookMaxLengthTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=CLASSIC, SLACK_MAX_LENGTH="1000")

    def test_slack_max_length_applies_to_classic_webhooks_too(self):
        _, payload = self.send()
        self.assertLessEqual(len(payload["text"]), 1000)
        self.assertIn(RUN_URL, payload["text"])


class WorkflowTriggerTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=WORKFLOW, SLACK_MENTION="<!here>")

    def test_text_is_cut_to_the_workflow_limit_with_the_run_link(self):
        _, payload = self.send()
        text = payload["text"]
        self.assertLessEqual(len(text), self.cc.SLACK_WORKFLOW_LIMIT)
        self.assertTrue(text.startswith(f"<!here> *{TITLE}*"))
        self.assertTrue(text.endswith(f"... truncated. Full list: {RUN_URL}"))
        self.assertNotIn("finding 088", text)

    def test_short_messages_are_not_cut(self):
        _, payload = self.send(body="- one finding")
        self.assertEqual(payload["text"], f"<!here> *{TITLE}*\n\n- one finding")

    def test_variables_are_sent_as_top_level_text(self):
        _, payload = self.send()
        self.assertEqual(payload["title"], TITLE)
        self.assertEqual(payload["repository"], "example/repo")
        self.assertEqual(payload["count"], "89")
        self.assertEqual(payload["run_url"], RUN_URL)
        self.assertEqual(payload["pull_request_url"], "https://github.com/example/repo/pull/5")
        self.assertTrue(all(isinstance(v, str) for v in payload.values()))

    def test_missing_values_are_empty_strings_not_null(self):
        _, payload = self.send(ctx={"findings": [], "pr_url": None})
        self.assertEqual(payload["pull_request_url"], "")
        self.assertEqual(payload["count"], "0")
        _, payload = self.send(ctx={})
        self.assertEqual(payload["pull_request_url"], "")


class WorkflowTriggerMaxLengthTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=WORKFLOW, SLACK_MAX_LENGTH="5000")

    def test_slack_max_length_overrides_the_workflow_default(self):
        _, payload = self.send()
        self.assertGreater(len(payload["text"]), self.cc.SLACK_WORKFLOW_LIMIT)
        self.assertLessEqual(len(payload["text"]), 5000)


class SlackUrlTest(ClapClinicTestCase):
    def test_workflow_urls_are_recognised(self):
        for url, expected in [
            (WORKFLOW, True),
            ("https://hooks.slack.com/workflows/T000/A000/123/abc", True),
            ("https://HOOKS.slack.com/triggers/T000/1/x", True),
            (CLASSIC, False),
            ("https://example.test/triggers/x", False),
            ("https://hooks.slack.com.evil.test/triggers/x", False),
            ("", False),
        ]:
            with self.subTest(url=url):
                self.assertIs(self.cc.is_slack_workflow(url), expected)


class SlackMaxLengthSettingTest(ClapClinicTestCase):
    def test_a_bad_value_at_startup_is_a_config_error(self):
        cc = load_clap_clinic(self, {"SLACK_MAX_LENGTH": "lots"})
        self.assertIsNone(cc.SLACK_MAX_LENGTH)
        self.assertTrue(any("slack-max-length" in e for e in cc.CONFIG_ERRORS))

    def test_valid_values(self):
        os.environ["SLACK_MAX_LENGTH"] = "2500"
        self.assertEqual(self.cc.slack_max_length(), 2500)
        os.environ["SLACK_MAX_LENGTH"] = ""
        self.assertIsNone(self.cc.slack_max_length())

    def test_bad_values_are_config_errors_and_fall_back(self):
        for value in ("abc", "50", "100000", "-1"):
            with self.subTest(value=value):
                os.environ["SLACK_MAX_LENGTH"] = value
                del self.cc.CONFIG_ERRORS[:]
                self.assertIsNone(self.cc.slack_max_length())
                self.assertIn("slack-max-length must be a number", self.cc.CONFIG_ERRORS[0])

    def test_setting_can_come_from_the_config_file(self):
        self.assertIn("slack-max-length", self.cc.FILE_SETTINGS)


if __name__ == "__main__":
    unittest.main()
