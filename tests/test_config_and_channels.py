"""Offline tests for the config file rules and notification channel selection."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_config_and_channels), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import load_git_swabbed, write_config


# Credentials, the addresses they are sent to, and settings needed before the
# script runs. None of these may ever come from the config file.
EXPECTED_INPUT_ONLY = {
    "ai-api-key", "claude-code-oauth-token", "github-token", "slack-webhook-url",
    "webhook-url", "webhook-auth-header", "jira-api-token", "smtp-password",
    "google-service-account-json", "ai-base-url", "jira-base-url", "smtp-host",
    "repository", "scan-path", "osv-scanner-version", "config-file", "smtp-tls",
    "check-setup", "linear-api-key", "telemetry-url", "telemetry-key",
}


class ConfigFileTestCase(unittest.TestCase):
    def write_config(self, content):
        """Writes a config file outside the test's working directory and
        returns its path. content is YAML text, or a dict dumped as YAML."""
        folder = tempfile.mkdtemp(prefix="git-swabbed-config-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return write_config(os.path.join(folder, "git-swabbed.yml"), content)

    def load(self, content, env=None):
        config = self.write_config(content)
        return load_git_swabbed(self, {"CONFIG_FILE": config, **(env or {})}), config


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfigLayoutTest(unittest.TestCase):
    def test_every_input_has_exactly_one_place(self):
        with open(os.path.join(ROOT, "action.yml")) as f:
            inputs = f.read().split("\ninputs:\n", 1)[1].split("\noutputs:\n", 1)[0]
        names = re.findall(r"^  ([a-z0-9-]+):\s*$", inputs, re.M)
        cc = load_git_swabbed(self)
        mapped = [name for _, _, name, _ in cc.CONFIG_LAYOUT]
        self.assertEqual(sorted(mapped), sorted(names))
        self.assertEqual(len(set(mapped)), len(mapped))
        places = [(section, key) for section, key, _, _ in cc.CONFIG_LAYOUT]
        self.assertEqual(len(set(places)), len(places))

    def test_sections_drop_the_service_prefix(self):
        cc = load_git_swabbed(self)
        for name, place in {"slack-mention": "slack.mention", "jira-project-key": "jira.project-key",
                            "ai-provider": "ai.provider", "issue-labels": "github-issue.labels",
                            "email-to": "email.to", "google-sheets-tab": "google-sheets.tab",
                            "lookback-days": "scanning.lookback-days", "create-pr": "fixes.create-pr",
                            "upload-sarif": "security-tab.upload-sarif", "notify": "notify",
                            "agent-prompt": "agent-prompt"}.items():
            with self.subTest(name):
                self.assertEqual(cc.config_key(name), place)

    def test_example_config_loads_cleanly_and_covers_every_section(self):
        cc = load_git_swabbed(self, {"CONFIG_FILE": os.path.join(ROOT, "example-config.yml")})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("SLACK_MENTION"), "<@U012ABCDEF>")
        with open(os.path.join(ROOT, "example-config.yml")) as f:
            text = f.read()
        for section in cc.CONFIG_SECTIONS - {"webhook"}:  # webhook has only credentials
            with self.subTest(section):
                self.assertRegex(text, rf"(?m)^(# )?{section}:$")
        # Every setting the file accepts is shown, set or commented out.
        for section, key, name, allowed in cc.CONFIG_LAYOUT:
            if allowed:
                with self.subTest(name):
                    self.assertRegex(text, rf"(?m)^\s*(# )?\s*{re.escape(key)}:")


class LoadConfigFileTest(ConfigFileTestCase):
    def test_input_only_key_is_rejected(self):
        cc, path = self.load({"slack": {"webhook-url": "https://hooks.example.test/x"}})
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'slack.webhook-url' cannot be set in the config file; pass "
            "slack-webhook-url to the action from a secret or variable instead"])
        self.assertNotIn("SLACK_WEBHOOK_URL", os.environ)

    def test_input_only_list_is_unchanged(self):
        # Written out here so that moving a credential out of INPUT_ONLY
        # (letting a committed config file set it) fails a test.
        self.assertEqual(load_git_swabbed(self).INPUT_ONLY, EXPECTED_INPUT_ONLY)

    def test_every_input_only_key_is_rejected_where_it_would_go(self):
        cc = load_git_swabbed(self)
        for name in sorted(EXPECTED_INPUT_ONLY):
            section, _, key = cc.config_key(name).rpartition(".")
            content = {section: {key: "from-the-file"}} if section else {key: "from-the-file"}
            with self.subTest(name=name):
                cc, _ = self.load(content)
                self.assertEqual(len(cc.CONFIG_ERRORS), 1)
                self.assertIn(f"'{cc.config_key(name)}' cannot be set", cc.CONFIG_ERRORS[0])
                self.assertNotEqual(os.environ.get(name.upper().replace("-", "_")), "from-the-file")

    def test_unknown_key_is_named_by_its_path(self):
        cc, path = self.load({"slack": {"mentoin": "@here"}, "scanning": {"lookback-dayz": 3}})
        self.assertEqual(cc.CONFIG_ERRORS, [f"{path}: unknown setting 'slack.mentoin'",
                                            f"{path}: unknown setting 'scanning.lookback-dayz'"])

    def test_an_input_name_or_a_misplaced_key_gets_a_hint(self):
        cc, path = self.load({"slack-mention": "@here", "lookback-days": 3,
                              "jira": {"mention": "x", "to": "y"}})
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: unknown setting 'slack-mention' (did you mean 'slack.mention'?)",
            f"{path}: unknown setting 'lookback-days' (did you mean 'scanning.lookback-days'?)",
            # mention is under slack and github-issue: no single hint.
            f"{path}: unknown setting 'jira.mention'",
            f"{path}: unknown setting 'jira.to' (did you mean 'email.to'?)",
        ])
        self.assertNotIn("SLACK_MENTION", os.environ)

    def test_a_section_needs_settings_under_it(self):
        cc, path = self.load("slack: '@here'\nscanning:\n  lookback-days: 3\n")
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'slack' is a section; put its settings under it, indented"])
        self.assertEqual(os.environ.get("LOOKBACK_DAYS"), "3")

    def test_a_section_with_only_comments_is_fine(self):
        cc, _ = self.load("fixes:\n  # create-pr: true\nscanning:\n  lookback-days: 3\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertNotIn("CREATE_PR", os.environ)

    def test_rejected_keys_do_not_stop_valid_ones(self):
        cc, path = self.load({"slack": {"webhook-url": "x"}, "nope": 1, "ai": {"model": "a-model"}})
        self.assertEqual(len(cc.CONFIG_ERRORS), 2)
        self.assertIn("'slack.webhook-url' cannot be set in the config file", cc.CONFIG_ERRORS[0])
        self.assertEqual(cc.CONFIG_ERRORS[1], f"{path}: unknown setting 'nope'")
        self.assertEqual(os.environ.get("AI_MODEL"), "a-model")

    def test_file_value_is_used_when_input_is_not_set(self):
        cc, _ = self.load({"slack": {"mention": "@here"}})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")

    def test_input_env_var_wins_over_file_value(self):
        cc, _ = self.load({"slack": {"mention": "@here"}}, {"SLACK_MENTION": "@channel"})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@channel")

    def test_empty_input_env_var_falls_back_to_file_value(self):
        # GitHub sets every input, so an input left blank arrives as "".
        cc, _ = self.load({"slack": {"mention": "@here"}}, {"SLACK_MENTION": ""})
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")

    def test_comments_are_allowed_everywhere(self):
        cc, _ = self.load("# heading\nslack:  # the Slack section\n"
                          "  mention: '@here'  # who to ping\n  # max-length: 2500\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")
        self.assertNotIn("SLACK_MAX_LENGTH", os.environ)

    def test_bool_values_are_converted(self):
        cc, _ = self.load("scanning:\n  fail-on-findings: true\nfixes:\n  create-pr: False\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("FAIL_ON_FINDINGS"), "true")
        self.assertEqual(os.environ.get("CREATE_PR"), "false")

    def test_yaml_1_1_surprises_stay_text(self):
        # YAML 1.1 reads NO as false, 0123 as 83, 1:30 as 90 and 1e3 as a float.
        cc, _ = self.load("jira:\n  project-key: NO\n  assignee-account-id: 0123\n"
                          "google-sheets:\n  tab: 1:30\n  id: 1e3\n"
                          "email:\n  smtp-port: 0587\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual([os.environ.get(v) for v in (
            "JIRA_PROJECT_KEY", "JIRA_ASSIGNEE_ACCOUNT_ID", "GOOGLE_SHEETS_TAB", "GOOGLE_SHEETS_ID",
            "SMTP_PORT")], ["NO", "0123", "1:30", "1e3", "0587"])

    def test_list_values_become_a_comma_list(self):
        cc, _ = self.load("notify: [slack, jira]\ngithub-issue:\n  labels:\n    - security\n    - 7\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ.get("NOTIFY"), "slack,jira")
        self.assertEqual(os.environ.get("ISSUE_LABELS"), "security,7")
        self.assertEqual(cc.csv("NOTIFY"), ["slack", "jira"])

    def test_a_comma_string_works_as_a_list_too(self):
        cc, _ = self.load("notify: slack, jira\n")
        self.assertEqual(cc.csv("NOTIFY"), ["slack", "jira"])

    def test_nested_values_are_rejected(self):
        cc, path = self.load("notify: [[slack]]\nslack:\n  mention:\n    who: '@here'\n")
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'notify': a list here can only hold single values",
            f"{path}: 'slack.mention': expected a single value or a list, not a section"])
        self.assertNotIn("NOTIFY", os.environ)
        self.assertNotIn("SLACK_MENTION", os.environ)

    def test_an_empty_value_leaves_the_setting_unset(self):
        cc, _ = self.load("slack:\n  mention:\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertNotIn("SLACK_MENTION", os.environ)

    def test_numbers_become_strings(self):
        cc, _ = self.load({"email": {"smtp-port": 2525}})
        self.assertEqual(os.environ.get("SMTP_PORT"), "2525")

    def test_config_file_none_ignores_the_file(self):
        cc = load_git_swabbed(self)
        os.makedirs(".github")
        write_config(os.path.join(".github", "git-swabbed.yml"),
                     {"slack": {"mention": "@here"}, "bogus": 1})

        # Control: without CONFIG_FILE the default path is read.
        del os.environ["CONFIG_FILE"]
        cc.CONFIG_ERRORS.clear()
        cc.load_config_file()
        self.assertEqual(os.environ.get("SLACK_MENTION"), "@here")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)

        for value in ("none", "None", "NONE"):
            # A file named like the value too, so "none" is not ignored only
            # because no such file exists.
            write_config(value, {"slack": {"mention": "@here"}, "bogus": 1})
            with self.subTest(value=value):
                os.environ.pop("SLACK_MENTION", None)
                cc.CONFIG_ERRORS.clear()
                os.environ["CONFIG_FILE"] = value
                cc.load_config_file()
                self.assertNotIn("SLACK_MENTION", os.environ)
                self.assertEqual(cc.CONFIG_ERRORS, [])

    def test_invalid_yaml_is_reported_with_its_line(self):
        cc, path = self.load("slack:\n  mention: '@here\nscanning: [\n")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertTrue(cc.CONFIG_ERRORS[0].startswith(f"{path}, line 4, column 1: not valid YAML: "),
                        cc.CONFIG_ERRORS[0])
        self.assertIn("while scanning a quoted scalar", cc.CONFIG_ERRORS[0])
        self.assertTrue(cc.CONFIG_ERRORS[0].endswith("(started at line 2)"), cc.CONFIG_ERRORS[0])
        self.assertEqual(cc.CONFIG_ERRORS[0].count(path), 1)
        self.assertNotIn("\n", cc.CONFIG_ERRORS[0])
        self.assertNotIn("SLACK_MENTION", os.environ)

    def test_unsafe_tags_are_refused(self):
        cc, path = self.load("notify: !!python/object/apply:os.system ['echo hi']\n")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}, line 1, column 9: unsupported tag '!!python/object/apply:os.system'; "
            "write plain values"])
        self.assertNotIn("NOTIFY", os.environ)

    def test_repeated_keys_are_reported(self):
        for content, key, line, column in (
            ("slack:\n  mention: a\nscanning:\n  lookback-days: 3\nslack:\n  max-length: 300\n", "slack", 5, 1),
            ("slack:\n  mention: a\n  mention: b\n", "mention", 3, 3),
            ("notify: slack\nnotify: jira\n", "notify", 2, 1),
        ):
            with self.subTest(content=content):
                cc, path = self.load(content)
                self.assertEqual(len(cc.CONFIG_ERRORS), 1, cc.CONFIG_ERRORS)
                self.assertTrue(cc.CONFIG_ERRORS[0].startswith(f"{path}, line {line}, column {column}: "),
                                cc.CONFIG_ERRORS[0])
                self.assertTrue(cc.CONFIG_ERRORS[0].endswith(f"'{key}' is set more than once; keep one"))
                self.assertNotIn("SLACK_MENTION", os.environ)
                self.assertNotIn("NOTIFY", os.environ)

    def test_the_organisation_section_is_ignored_by_a_scan(self):
        # It's for the organisation-wide workflow's repo list (list_repos.py).
        cc, path = self.load("organisation:\n  public-repos: all\n  anything: x\nslack:\n  mention: hi\n")
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(os.environ["SLACK_MENTION"], "hi")

    def test_an_unhashable_key_is_reported_not_raised(self):
        cc, path = self.load("? [a]\n: x\n")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertIn("found unhashable key", cc.CONFIG_ERRORS[0])

    def test_a_credential_by_its_input_name_is_refused_at_once(self):
        cc, path = self.load({"slack-webhook-url": "https://hooks.example.test/x"})
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'slack-webhook-url' cannot be set in the config file; pass "
            "slack-webhook-url to the action from a secret or variable instead"])

    def test_on_off_settings_take_only_true_or_false(self):
        cc, path = self.load("scanning:\n  fail-on-findings: yes\nfixes:\n  create-pr: 'true'\n"
                             "security-tab:\n  upload-sarif: true\n")
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'scanning.fail-on-findings' must be true or false, not 'yes'",
            f"{path}: 'fixes.create-pr' must be true or false, not 'true'"])
        self.assertNotIn("FAIL_ON_FINDINGS", os.environ)
        self.assertNotIn("CREATE_PR", os.environ)
        self.assertEqual(os.environ["UPLOAD_SARIF"], "true")

    def test_every_on_off_input_is_in_the_layout(self):
        cc, _ = self.load({})
        inputs = {name for _, _, name, allowed in cc.CONFIG_LAYOUT if allowed}
        self.assertLessEqual(cc.BOOLEAN_INPUTS, inputs)

    def test_tagged_values_are_refused(self):
        for value in ("!!binary aGVsbG8=", "!!set {a, b}", "!!int 0x10", "!!float .inf", "!!omap [a: 1]"):
            with self.subTest(value=value):
                cc, path = self.load(f"slack:\n  mention: {value}\n")
                self.assertEqual(cc.CONFIG_ERRORS, [
                    f"{path}: 'slack.mention': expected text, true or false, or a list, "
                    "not a tagged value"])
                self.assertNotIn("SLACK_MENTION", os.environ)

    def test_null_in_a_list_is_refused(self):
        cc, path = self.load("notify: [slack, ~]\n")
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'notify': a list here can only hold single values"])
        self.assertNotIn("NOTIFY", os.environ)

    def test_setting_names_must_be_text(self):
        cc, path = self.load("~: x\nslack:\n  true: y\n")
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: a setting name must be text, not None",
            f"{path}: in 'slack', a setting name must be text, not True"])

    def test_deep_nesting_is_reported_not_raised(self):
        cc, path = self.load("notify: " + "[" * 5000 + "]" * 5000 + "\n")
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertTrue(cc.CONFIG_ERRORS[0].startswith(path), cc.CONFIG_ERRORS[0])

    def test_a_bad_lookback_names_the_setting(self):
        cc, path = self.load("scanning:\n  lookback-days: 7 days\n")
        self.assertEqual(cc.CONFIG_ERRORS, [
            "lookback-days (scanning.lookback-days in the config file) must be a whole "
            "number of days, not '7 days'; using 7"])
        self.assertEqual(cc.LOOKBACK_DAYS, 7)

    def test_a_file_that_is_not_utf8_is_reported(self):
        cc, path = self.load("x")
        with open(path, "wb") as f:
            f.write(b"slack:\n  mention: \xff\xfe\n")
        cc = load_git_swabbed(self, {"CONFIG_FILE": path})
        self.assertEqual(len(cc.CONFIG_ERRORS), 1)
        self.assertTrue(cc.CONFIG_ERRORS[0].startswith(f"Could not read {path}: "))

    def test_non_mapping_top_level_is_reported(self):
        for content in ("- slack: '@here'\n", "a string\n", "3\n"):
            with self.subTest(content=content):
                cc, path = self.load(content)
                self.assertEqual(cc.CONFIG_ERRORS, [
                    f"{path}: the top level must be settings (key: value), not a list or a value"])

    def test_an_empty_file_is_fine(self):
        for content in ("", "# nothing yet\n"):
            with self.subTest(content=content):
                cc, _ = self.load(content)
                self.assertEqual(cc.CONFIG_ERRORS, [])

    def test_missing_default_file_is_not_an_error(self):
        cc = load_git_swabbed(self)
        del os.environ["CONFIG_FILE"]
        cc.CONFIG_ERRORS.clear()
        cc.load_config_file()
        self.assertEqual(cc.CONFIG_ERRORS, [])

    def test_yaml_is_not_imported_without_a_config_file(self):
        # Take out the yaml package and its submodules, and put them back
        # after: popping only "yaml" would leave a later import of it without
        # attributes such as yaml.constructor.
        saved = {name: module for name, module in sys.modules.items()
                 if name == "yaml" or name.startswith("yaml.")}
        for name in saved:
            del sys.modules[name]
        self.addCleanup(sys.modules.update, saved)
        load_git_swabbed(self)
        self.assertNotIn("yaml", sys.modules)

    def test_the_bundled_yaml_is_used(self):
        # In a fresh, isolated interpreter (-I: no user site-packages, no
        # PYTHONPATH), as on a runner: the tests here put vendor/ on sys.path
        # themselves, so only a separate process shows the action does too.
        config = self.write_config("slack:\n  mention: '@here'\n")
        # A yaml package already on the path (as a runner's system PyYAML
        # would be) must not win over the bundled one.
        fake = tempfile.mkdtemp(prefix="git-swabbed-fake-yaml-")
        self.addCleanup(shutil.rmtree, fake, True)
        os.makedirs(os.path.join(fake, "yaml"))
        with open(os.path.join(fake, "yaml", "__init__.py"), "w") as f:
            f.write("raise ImportError('the fake yaml was imported')\n")
        script = (f"import os, sys; sys.argv = ['x']; sys.path.insert(0, {fake!r}); "
                  f"sys.path.insert(0, {ROOT!r}); import git_swabbed;"
                  "print(sys.modules['yaml'].__file__); print(os.environ['SLACK_MENTION'])")
        result = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True,
                                timeout=60, cwd=tempfile.gettempdir(),
                                env={"PATH": os.environ.get("PATH", ""), "CONFIG_FILE": config})
        self.assertEqual(result.returncode, 0, result.stderr)
        yaml_file, mention = result.stdout.strip().splitlines()[-2:]
        self.assertEqual(os.path.dirname(os.path.dirname(yaml_file)), os.path.join(ROOT, "vendor"))
        self.assertEqual(mention, "@here")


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
             "jira-api-token. Set them as action inputs; jira.email can also go in the "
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
