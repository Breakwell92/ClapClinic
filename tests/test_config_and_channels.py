"""Offline tests for the config file rules and notification channel selection."""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_config_and_channels), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import load_git_swabbed


# Credentials, the addresses they are sent to, and settings needed before the
# script runs. None of these may ever come from the config file.
EXPECTED_INPUT_ONLY = {
    "ai-api-key", "claude-code-oauth-token", "github-token", "slack-webhook-url",
    "webhook-url", "webhook-auth-header", "jira-api-token", "smtp-password",
    "google-service-account-json", "ai-base-url", "jira-base-url", "smtp-host",
    "repository", "scan-path", "osv-scanner-version", "config-file", "smtp-tls",
}


class ConfigFileTestCase(unittest.TestCase):
    def write_config(self, content):
        """Writes a config file outside the test's working directory and
        returns its path. content is dumped as JSON unless it is a string."""
        folder = tempfile.mkdtemp(prefix="git-swabbed-config-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "git-swabbed.json")
        with open(path, "w") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def load(self, content, env=None):
        config = self.write_config(content)
        return load_git_swabbed(self, {"CONFIG_FILE": config, **(env or {})}), config


class LoadConfigFileTest(ConfigFileTestCase):
    def test_input_only_key_is_rejected(self):
        cc, path = self.load({"slack-webhook-url": "https://hooks.example.test/x"})
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertIn("'slack-webhook-url' cannot be set in the config file", cc.CONFIG_ERRORS[0])
        self.assertIn(path, cc.CONFIG_ERRORS[0])
        self.assertNotIn("SLACK_WEBHOOK_URL", os.environ)

    def test_input_only_list_is_unchanged(self):
        # Written out here so that moving a credential out of INPUT_ONLY
        # (letting a committed config file set it) fails a test.
        self.assertEqual(load_git_swabbed(self).INPUT_ONLY, EXPECTED_INPUT_ONLY)

    def test_every_input_only_key_is_rejected(self):
        for key in sorted(EXPECTED_INPUT_ONLY):
            with self.subTest(key=key):
                cc, _ = self.load({key: "from-the-file"})
                self.assertEqual(len(cc.CONFIG_ERRORS), 1)
                self.assertIn(f"'{key}' cannot be set", cc.CONFIG_ERRORS[0])
                self.assertNotEqual(os.environ.get(key.upper().replace("-", "_")), "from-the-file")

    def test_unknown_key_is_rejected(self):
        cc, path = self.load({"lookback-dayz": 3})
        self.assertEqual(cc.CONFIG_ERRORS, [f"{path}: unknown setting 'lookback-dayz'"])
        self.assertNotIn("LOOKBACK_DAYZ", os.environ)

    def test_rejected_keys_do_not_stop_valid_ones(self):
        cc, path = self.load({"slack-webhook-url": "x", "nope": 1, "ai-model": "a-model"})
        self.assertEqual(len(cc.CONFIG_ERRORS), 2)
        self.assertIn("'slack-webhook-url' cannot be set in the config file", cc.CONFIG_ERRORS[0])
        self.assertEqual(cc.CONFIG_ERRORS[1], f"{path}: unknown setting 'nope'")
        self.assertEqual(os.environ.get("AI_MODEL"), "a-model")

    def test_file_value_is_used_when_input_is_not_set(self):
        cc, _ = self.load({"slack-mention": "@here"})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")

    def test_input_env_var_wins_over_file_value(self):
        cc, _ = self.load({"slack-mention": "@here"}, {"SLACK_MENTION": "@channel"})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@channel")

    def test_empty_input_env_var_falls_back_to_file_value(self):
        # GitHub sets every input, so an input left blank arrives as "".
        cc, _ = self.load({"slack-mention": "@here"}, {"SLACK_MENTION": ""})
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")

    def test_bool_values_are_converted(self):
        cc, _ = self.load({"fail-on-findings": True, "create-pr": False})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("FAIL_ON_FINDINGS"), "true")
        self.assertEqual(os.environ.get("CREATE_PR"), "false")

    def test_list_values_become_a_comma_list(self):
        cc, _ = self.load({"notify": ["slack", "jira"], "issue-labels": ["security", 7]})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("NOTIFY"), "slack,jira")
        self.assertEqual(os.environ.get("ISSUE_LABELS"), "security,7")
        self.assertEqual(cc.csv("NOTIFY"), ["slack", "jira"])

    def test_numbers_become_strings(self):
        cc, _ = self.load({"smtp-port": 2525})
        self.assertEqual(os.environ.get("SMTP_PORT"), "2525")

    def test_config_file_none_ignores_the_file(self):
        cc = load_git_swabbed(self)
        os.makedirs(".github")
        with open(os.path.join(".github", "git-swabbed.json"), "w") as f:
            json.dump({"slack-mention": "@here", "bogus": 1}, f)

        # Control: without CONFIG_FILE the default path is read.
        del os.environ["CONFIG_FILE"]
        cc.CONFIG_ERRORS.clear()
        cc.load_config_file()
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)

        for value in ("none", "None", "NONE"):
            # A file named like the value too, so "none" is not ignored only
            # because no such file exists.
            with open(value, "w") as f:
                json.dump({"slack-mention": "@here", "bogus": 1}, f)
            with self.subTest(value=value):
                os.environ.pop("SLACK_MENTION", None)
                cc.CONFIG_ERRORS.clear()
                os.environ["CONFIG_FILE"] = value
                cc.load_config_file()
                self.assertNotIn("SLACK_MENTION", os.environ)
                self.assertEqual(cc.CONFIG_ERRORS, [])

    def test_invalid_json_is_reported(self):
        cc, path = self.load('{"slack-mention": "@here",')
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertTrue(cc.CONFIG_ERRORS[0].startswith(f"Could not read {path}: "))
        self.assertNotIn("SLACK_MENTION", os.environ)

    def test_non_object_top_level_is_reported(self):
        for content in ([{"slack-mention": "@here"}], "a string", 3, None):
            with self.subTest(content=content):
                cc, path = self.load(json.dumps(content))
                self.assertEqual(
                    cc.CONFIG_ERRORS,
                    [f"Could not read {path}: the top level must be an object"],
                )
                self.assertNotIn("SLACK_MENTION", os.environ)

    def test_missing_default_file_is_not_an_error(self):
        cc = load_git_swabbed(self)
        del os.environ["CONFIG_FILE"]
        cc.CONFIG_ERRORS.clear()
        cc.load_config_file()
        self.assertEqual(cc.CONFIG_ERRORS, [])


# Every channel's settings, so a test can set them all and remove some.
ALL_CHANNEL_SETTINGS = {
    "SLACK_WEBHOOK_URL": "https://hooks.example.test/slack",
    "JIRA_BASE_URL": "https://jira.example.test",
    "JIRA_EMAIL": "bot@example.test",
    "JIRA_API_TOKEN": "token",
    "JIRA_PROJECT_KEY": "SEC",
    "SMTP_HOST": "smtp.example.test",
    "EMAIL_TO": "team@example.test",
    "WEBHOOK_URL": "https://hooks.example.test/generic",
    "GH_TOKEN": "gh-token",
    "GOOGLE_SHEETS_ID": "sheet-id",
    "GOOGLE_SERVICE_ACCOUNT_JSON": "{}",
}


class SelectChannelsTest(unittest.TestCase):
    def select(self, notify=None, **settings):
        env = dict(settings)
        if notify is not None:
            env["NOTIFY"] = notify
        return load_git_swabbed(self, env).select_channels()

    def test_auto_picks_every_fully_configured_channel_but_github_issue(self):
        chosen, errors = self.select("auto", **ALL_CHANNEL_SETTINGS)
        self.assertEqual(errors, [])
        self.assertEqual(chosen, ["slack", "jira", "email", "webhook", "google-sheets"])

    def test_auto_skips_channels_with_any_setting_missing(self):
        settings = dict(ALL_CHANNEL_SETTINGS)
        del settings["JIRA_API_TOKEN"]
        settings["EMAIL_TO"] = ""  # a blank input counts as not set
        del settings["GOOGLE_SERVICE_ACCOUNT_JSON"]
        chosen, errors = self.select("auto", **settings)
        self.assertEqual(errors, [])
        self.assertEqual(chosen, ["slack", "webhook"])

    def test_auto_never_picks_github_issue(self):
        chosen, errors = self.select("auto", GH_TOKEN="gh-token")
        self.assertEqual((chosen, errors), ([], []))

    def test_notify_unset_or_blank_means_auto(self):
        for notify in (None, "", " , "):
            with self.subTest(notify=notify):
                chosen, errors = self.select(notify, SLACK_WEBHOOK_URL="x", GH_TOKEN="t")
                self.assertEqual((chosen, errors), (["slack"], []))

    def test_explicit_list_uses_exactly_those_channels(self):
        chosen, errors = self.select("webhook, github-issue", **ALL_CHANNEL_SETTINGS)
        self.assertEqual((chosen, errors), (["webhook", "github-issue"], []))

    def test_explicit_list_errors_on_missing_settings(self):
        chosen, errors = self.select(
            "slack,jira", SLACK_WEBHOOK_URL="x", JIRA_BASE_URL="https://jira.example.test",
            JIRA_EMAIL="", JIRA_PROJECT_KEY="SEC",
        )
        self.assertEqual(chosen, ["slack"])
        self.assertEqual(
            errors,
            ["Channel 'jira' is selected but these settings are not set: jira-email, "
             "jira-api-token. Set them as action inputs; jira-email can also go in the "
             "config file."],
        )

    def test_input_only_settings_do_not_mention_the_config_file(self):
        _, errors = self.select("slack")
        self.assertEqual(errors, ["Channel 'slack' is selected but these settings are not set: "
                                  "slack-webhook-url. Set them as action inputs."])

    def test_missing_settings_are_named_by_inputs_that_set_them(self):
        # action.yml maps each input to the env var the script reads, in the
        # env of the step that runs it; the error must name an input that
        # really sets that var there.
        from test_rename_compat import action_step
        step = action_step("Triage with AI and notify")
        env = step.split("\n      env:\n", 1)[1].split("\n      run:", 1)[0]
        pairs = re.findall(r"^        ([A-Z][A-Z0-9_]*): \$\{\{ inputs\.([a-z0-9-]+) \}\}$", env, re.M)
        mapped = dict(pairs)
        self.assertEqual(len(mapped), len(pairs))  # no name mapped twice
        cc = load_git_swabbed(self, {})
        names = [v for required, _ in cc.CHANNELS.values() for v in required]
        self.assertIn("GH_TOKEN", names)
        for var in names:
            with self.subTest(var):
                self.assertEqual(cc.input_name(var), mapped.get(var))

    def test_explicit_list_errors_on_unknown_names(self):
        chosen, errors = self.select("slack,teams", SLACK_WEBHOOK_URL="x")
        self.assertEqual(chosen, ["slack"])
        self.assertEqual(len(errors), 1)
        self.assertIn("Unknown notification channel 'teams'", errors[0])

    def test_duplicates_are_removed(self):
        chosen, errors = self.select("slack, SLACK,webhook,slack", SLACK_WEBHOOK_URL="x", WEBHOOK_URL="y")
        self.assertEqual((chosen, errors), (["slack", "webhook"], []))


if __name__ == "__main__":
    unittest.main()
