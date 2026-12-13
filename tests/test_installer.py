"""Runs installer/gh-git-swabbed with piped answers and stub git and gh, and
checks the files it writes: a config file the action reads back, and workflow
values that survive quotes, colons and backslashes. Uses the local bash: 3.2 on macOS, 5 on the
Ubuntu CI runners, so CI also runs the installer in a bash:3.2 container and
lints the workflow with actionlint."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "vendor"))
import yaml  # noqa: E402  (the copy bundled with the action)
INSTALLER = os.path.join(ROOT, "installer", "gh-git-swabbed")
RUNNER = os.path.join(ROOT, "tests", "run_installer.sh")
# The with: block when no other input is chosen: only the setup check switch.
ONLY_CHECK_SETUP = (
    "        with:\n          check-setup: ${{ inputs.check-setup || 'false' }}\n"
    "          # Usage counts: set the variable SWAB_TELEMETRY to false (here or\n"
    "          # for the whole organisation) to turn them off.\n"
    "          telemetry: ${{ vars.SWAB_TELEMETRY }}\n"
)
BASH = shutil.which("bash")

# The installer's questions, in order, for jira + email + anthropic.
TRICKY = {
    "jira-base-url": 'https://x.atlassian.net/a"b: c\'d',
    "jira-project-key": 'K"E: Y\\',
    "smtp-host": 'smtp: "x" # not a comment',
    "email-to": 'a"b:c@example.com\t',
    "ai-model": 'm"o: d\\el {x}',
}


def yaml_single_quoted(value):
    """Reads back a single-quoted YAML scalar written by the installer."""
    assert value.startswith("'") and value.endswith("'"), value
    inner = value[1:-1]
    assert "'" not in inner.replace("''", ""), value
    return inner.replace("''", "'")


def flatten(config):
    """The config file's settings as {"section.key": value}, top-level ones
    as {"key": value}; empty sections (only comments under them) left out."""
    flat = {}
    for key, value in (config or {}).items():
        if isinstance(value, dict):
            flat.update({f"{key}.{k}": v for k, v in value.items()})
        elif value is not None:
            flat[key] = value
    return flat


@unittest.skipUnless(BASH, "needs bash")
class InstallerTest(unittest.TestCase):
    def run_installer(self, answers, env=None):
        """Returns the workflow text and the config file's settings, flattened
        (see flatten). Also sets self.config_path, self.gh_calls
        (the stub gh's arguments, one string per call) and self.result."""
        out = tempfile.mkdtemp(prefix="git-swabbed-installer-")
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        result = subprocess.run(
            [BASH, RUNNER, INSTALLER, out], input="\n".join(answers) + "\n",
            capture_output=True, text=True, timeout=60, env={**os.environ, **(env or {})},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.result = result
        with open(os.path.join(out, "gh-calls")) as f:
            self.gh_calls = f.read().splitlines()
        github = os.path.join(out, "repo", ".github")
        with open(os.path.join(github, "workflows", "git-swabbed.yml")) as f:
            workflow = f.read()
        self.config_path = os.path.join(github, "git-swabbed.yml")
        with open(self.config_path) as f:
            config = flatten(yaml.safe_load(f))
        return workflow, config

    def with_values(self, workflow):
        """The key: value lines under the action's with: block."""
        lines = workflow.split("        with:\n", 2)[-1].splitlines()
        values = {}
        for line in lines:
            if line.startswith("          ") and ": " in line:
                key, value = line.strip().split(": ", 1)
                values[key] = value
        return values

    def test_slack_only(self):
        # channels, AI, fix PRs, agent prompt, Security tab, set secrets now
        workflow, config = self.run_installer(["slack", "none", "n", "n", "n", "n"])
        self.assertEqual(config, {"scanning.lookback-days": 7, "notify": ["slack"]})
        self.assertIn("slack-webhook-url: ${{ secrets.SWAB_SLACK_WEBHOOK_URL }}", workflow)
        self.assertIn("permissions:\n  contents: read\n", workflow)
        self.assertEqual(self.gh_calls, [])

    def test_usage_counts_stay_on_by_default(self):
        # The question comes last, after setting secrets; Enter means yes.
        workflow, config = self.run_installer(["slack", "none", "n", "n", "n", "n", ""])
        self.assertNotIn("telemetry", config)
        with open(self.config_path) as f:
            self.assertIn("\n# telemetry: false\n", f.read())
        self.assertIn("never its name", self.result.stdout)
        self.assertEqual(self.with_values(workflow)["telemetry"], "${{ vars.SWAB_TELEMETRY }}")

    def test_answering_no_turns_usage_counts_off_in_the_config(self):
        _, config = self.run_installer(["slack", "none", "n", "n", "n", "n", "n"])
        self.assertIs(config["telemetry"], False)
        self.assertIn("Usage counts are off", self.result.stdout)
        # Everything else in the file is unchanged.
        self.assertEqual(config, {"scanning.lookback-days": 7, "notify": ["slack"],
                                  "telemetry": False})

    def test_the_workflow_offers_the_setup_check(self):
        workflow, _ = self.run_installer(["slack", "none", "n", "n", "n", "n"])
        dispatch = yaml.safe_load(workflow)[True]["workflow_dispatch"]
        self.assertEqual(dispatch["inputs"]["check-setup"]["options"], ["false", "true", "live"])
        self.assertEqual(self.with_values(workflow)["check-setup"],
                         "${{ inputs.check-setup || 'false' }}")
        self.assertIn("gh workflow run git-swabbed.yml -f check-setup=true", self.result.stdout)

    def test_defaults_only(self):
        # Enter for every question but the last (setting secrets, default
        # yes, would call gh): slack is the default channel.
        workflow, config = self.run_installer([""] * 5 + ["n"])
        self.assertEqual(config["notify"], ["slack"])

    def test_answers_with_quotes_and_colons_break_neither_file(self):
        t = TRICKY
        workflow, config = self.run_installer([
            "jira, email", t["jira-base-url"], t["jira-project-key"], t["smtp-host"],
            t["email-to"], "anthropic", t["ai-model"], "y", "n", "y", "n", "n",
        ])
        self.assertEqual(config["notify"], ["jira", "email"])
        self.assertEqual(config["jira.project-key"], t["jira-project-key"])
        self.assertEqual(config["ai.model"], t["ai-model"])
        # read strips the trailing tab; nothing else is lost.
        self.assertEqual(config["email.to"], t["email-to"].rstrip("\t"))
        self.assertEqual(config["ai.provider"], "anthropic")
        self.assertIs(config["fixes.create-pr"], True)
        self.assertIs(config["agent-prompt"], True)
        values = self.with_values(workflow)
        self.assertEqual(yaml_single_quoted(values["jira-base-url"]), t["jira-base-url"])
        self.assertEqual(yaml_single_quoted(values["smtp-host"]), t["smtp-host"])
        self.assertIn("permissions:\n  contents: write\n  pull-requests: write\n", workflow)
        # The repo setting was declined, so only the repo was looked up.
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL])

    def test_no_channel_and_no_settings(self):
        # Every list the installer expands can be empty here: no channel, so
        # no inputs, settings or secrets. bash 3.2 aborted on that.
        workflow, config = self.run_installer([",", "none", "n", "n", "n"])
        self.assertEqual(config, {"scanning.lookback-days": 7})
        self.assertEqual(workflow.split("uses: ", 2)[-1].split("\n", 1)[1], ONLY_CHECK_SETUP)

    def test_control_characters_are_dropped_from_both_files(self):
        # An arrow key pressed while typing adds ESC [ D.
        workflow, config = self.run_installer(
            ["jira, email", "https://x\x1b[D", "KEY\x1b[D", "smtp\tx\x7f", "a@b", "none",
             "n", "n", "n", "n"])
        values = self.with_values(workflow)
        self.assertEqual(yaml_single_quoted(values["jira-base-url"]), "https://x[D")
        self.assertEqual(yaml_single_quoted(values["smtp-host"]), "smtpx")
        self.assertEqual(config["jira.project-key"], "KEY[D")

    def test_unusual_output_path(self):
        # The stub git must hand back any path unchanged.
        parent = tempfile.mkdtemp(prefix="git-swabbed-installer-")
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        out = os.path.join(parent, 'we"ird $x `y`')
        result = subprocess.run([BASH, RUNNER, INSTALLER, out], input="slack\nnone\nn\nn\nn\nn\n",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(os.path.join(out, "repo", ".github", "git-swabbed.yml")))

    def test_tab_inside_an_answer_is_dropped(self):
        # YAML allows no control characters in a single-quoted scalar.
        _, config = self.run_installer(["jira", "https://x", "A\tB", "none", "n", "n", "n", "n"])
        self.assertEqual(config["jira.project-key"], "AB")

    def test_the_action_reads_back_every_answer(self):
        t = TRICKY
        self.run_installer([
            "jira, email, google-sheets", t["jira-base-url"], t["jira-project-key"], t["smtp-host"],
            t["email-to"], "1AbC", "Log: #1 'a' \"b\"", "anthropic", t["ai-model"],
            "y", "n", "y", "y", "n",
        ])
        from helpers import load_git_swabbed
        cc = load_git_swabbed(self, {"CONFIG_FILE": self.config_path})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual({name: cc.env(name) for name in (
            "NOTIFY", "JIRA_PROJECT_KEY", "EMAIL_TO", "GOOGLE_SHEETS_ID", "GOOGLE_SHEETS_TAB",
            "AI_PROVIDER", "AI_MODEL", "CREATE_PR", "AGENT_PROMPT", "UPLOAD_SARIF", "LOOKBACK_DAYS")}, {
            "NOTIFY": "jira,email,google-sheets", "JIRA_PROJECT_KEY": t["jira-project-key"],
            "EMAIL_TO": t["email-to"].rstrip("\t"), "GOOGLE_SHEETS_ID": "1AbC",
            "GOOGLE_SHEETS_TAB": "Log: #1 'a' \"b\"", "AI_PROVIDER": "anthropic",
            "AI_MODEL": t["ai-model"], "CREATE_PR": "true", "AGENT_PROMPT": "true",
            "UPLOAD_SARIF": "true", "LOOKBACK_DAYS": "7"})

    def test_unchosen_options_are_left_commented_out(self):
        self.run_installer(["slack", "none", "n", "n", "n", "n"])
        with open(self.config_path) as f:
            text = f.read()
        for line in ("# agent-prompt: true", "  # create-pr: true", "  # upload-sarif: true",
                     "  # fail-on-findings: true", "# ai:"):
            self.assertIn(line + "\n", text)

    def test_answer_that_looks_like_an_echo_option_is_kept(self):
        _, config = self.run_installer(["jira", "https://x", "-n", "none", "n", "n", "n", "n"])
        self.assertEqual(config["jira.project-key"], "-n")

    def test_security_tab_adds_the_setting_and_its_permission(self):
        # channels, AI, fix PRs, agent prompt, Security tab, set secrets now
        workflow, config = self.run_installer(["slack", "none", "n", "n", "y", "n"])
        self.assertIs(config["security-tab.upload-sarif"], True)
        self.assertIn("permissions:\n  contents: read\n  security-events: write\n", workflow)

    def test_security_tab_with_fix_prs_keeps_every_permission(self):
        workflow, config = self.run_installer(["slack", "none", "y", "n", "n", "y", "n"])
        self.assertIs(config["security-tab.upload-sarif"], True)
        self.assertIn("permissions:\n  contents: write\n  pull-requests: write\n"
                      "  security-events: write\n", workflow)

    def test_security_tab_is_off_by_default(self):
        workflow, config = self.run_installer(["slack", "none", "n", "n", "", "n"])
        self.assertNotIn("security-tab.upload-sarif", config)
        self.assertNotIn("security-events", workflow)

    def test_github_issue_only_adds_the_issues_permission(self):
        workflow, config = self.run_installer(["github-issue", "none", "n", "n", "n", "n"])
        self.assertEqual(config["notify"], ["github-issue"])
        self.assertIn("  issues: write\n", workflow)
        # No inputs, so no with: block under the action step.
        self.assertEqual(workflow.split("uses: ", 2)[-1].split("\n", 1)[1], ONLY_CHECK_SETUP)


REPO_VIEW_CALL = "[repo][view][--json][nameWithOwner][-q][.nameWithOwner]"
PR_PERMISSION_CALL = (
    "[api][-X][PUT][repos/octo/demo/actions/permissions/workflow]"
    "[-F][can_approve_pull_request_reviews=true]"
)


@unittest.skipUnless(BASH, "needs bash")
class GoogleSheetsAndPrPermissionTest(unittest.TestCase):
    run_installer = InstallerTest.run_installer

    def test_google_sheets_settings_input_and_secret(self):
        # channels, sheet ID, tab, AI, fix PRs, agent prompt, Security tab, set secrets now
        workflow, config = self.run_installer(
            ["google-sheets", "1AbC-sheet_id", "Security log", "none", "n", "n", "n", "n"])
        self.assertEqual(config, {
            "scanning.lookback-days": 7, "google-sheets.id": "1AbC-sheet_id",
            "google-sheets.tab": "Security log", "notify": ["google-sheets"],
        })
        self.assertIn(
            "google-service-account-json: ${{ secrets.SWAB_GOOGLE_SERVICE_ACCOUNT_JSON }}", workflow)
        self.assertIn("needs these repository secrets:\n  SWAB_GOOGLE_SERVICE_ACCOUNT_JSON\n",
                      self.result.stdout)

    def test_linear_team_project_and_secret(self):
        # channels, team, project, AI, fix PRs, agent prompt, Security tab, set secrets now
        workflow, config = self.run_installer(
            ["linear", "", "Security: app's", "none", "n", "n", "n", "n"])
        self.assertEqual(config, {
            "scanning.lookback-days": 7, "linear.team": "SEC",
            "linear.project": "Security: app's", "notify": ["linear"],
        })
        self.assertIn("          linear-api-key: ${{ secrets.SWAB_LINEAR_API_KEY }}\n", workflow)
        self.assertIn("needs these repository secrets:\n  SWAB_LINEAR_API_KEY\n", self.result.stdout)
        with open(self.config_path) as f:
            self.assertIn("  # priority: auto", f.read())

    def test_linear_project_can_be_skipped(self):
        _, config = self.run_installer(["linear", "ENG", "", "none", "n", "n", "n", "n"])
        self.assertEqual((config["linear.team"], "linear.project" in config), ("ENG", False))
        # The skipped project is offered, commented out.
        with open(self.config_path) as f:
            self.assertIn("  # project: Security\n", f.read())

    def test_google_sheets_tab_defaults_to_sheet1(self):
        _, config = self.run_installer(["google-sheets", "id", "", "none", "n", "n", "n", "n"])
        self.assertEqual(config["google-sheets.tab"], "Sheet1")

    def test_pr_permission_is_set_after_a_yes(self):
        # channels, AI, fix PRs, allow Actions to open PRs, agent prompt, Security tab, secrets
        workflow, config = self.run_installer(["slack", "none", "y", "y", "n", "n", "n"])
        self.assertIs(config["fixes.create-pr"], True)
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL, PR_PERMISSION_CALL])
        self.assertIn("Allowed GitHub Actions to create pull requests in octo/demo.",
                      self.result.stdout)

    def test_pr_permission_defaults_to_yes(self):
        self.run_installer(["slack", "none", "y", "", "n", "n", "n"])
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL, PR_PERMISSION_CALL])

    def test_question_names_the_repo_and_the_call_uses_it(self):
        self.run_installer(["slack", "none", "y", "y", "n", "n", "n"],
                           env={"STUB_GH_REPO": "me/my-fork"})
        self.assertEqual(self.gh_calls[-1], PR_PERMISSION_CALL.replace("octo/demo", "me/my-fork"))

    def test_default_token_permissions_are_left_alone(self):
        self.run_installer(["slack", "none", "y", "y", "n", "n", "n"])
        self.assertNotIn("default_workflow_permissions", "".join(self.gh_calls))

    def test_unknown_repo_skips_the_question(self):
        # gh repo view fails (no GitHub remote): no question, no change, a
        # pointer instead.
        _, config = self.run_installer(["slack", "none", "y", "y", "n", "n"],
                                       env={"STUB_GH_REPO_FAILS": "1"})
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL])
        self.assertIn("Could not tell which GitHub repo this is", self.result.stdout)
        # The "y" meant for the setting went to the agent prompt question.
        self.assertIs(config["agent-prompt"], True)

    def test_fork_clone_without_a_default_skips_the_question(self):
        # origin = a fork, upstream = the org repo, no gh repo set-default:
        # gh would quietly pick upstream, so nothing is asked or changed.
        _, config = self.run_installer(["slack", "none", "y", "y", "n", "n"],
                                       env={"STUB_GIT_REMOTES": "origin upstream"})
        self.assertEqual(self.gh_calls, [])
        self.assertIn("several git remotes and no default set", self.result.stdout)
        self.assertIs(config["agent-prompt"], True)

    def test_fork_clone_with_a_default_is_asked(self):
        self.run_installer(["slack", "none", "y", "y", "n", "n", "n"],
                           env={"STUB_GIT_REMOTES": "origin upstream",
                                "STUB_GIT_GH_DEFAULT": "1"})
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL, PR_PERMISSION_CALL])

    def test_empty_repo_name_skips_the_question(self):
        self.run_installer(["slack", "none", "y", "y", "n", "n"], env={"STUB_GH_REPO": ""})
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL])
        self.assertIn("Could not tell which GitHub repo this is", self.result.stdout)

    def test_pr_permission_is_not_set_after_a_no(self):
        self.run_installer(["slack", "none", "y", "n", "n", "n", "n"])
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL])
        self.assertIn("Settings > Actions > General", self.result.stdout)

    def test_empty_sheet_id_stops_the_installer(self):
        out = tempfile.mkdtemp(prefix="git-swabbed-installer-")
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        result = subprocess.run([BASH, RUNNER, INSTALLER, out],
                                input="google-sheets\n\nSheet1\nnone\nn\nn\nn\n",
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Google Sheets needs the sheet ID", result.stderr)

    def test_no_permission_question_without_fix_prs(self):
        # Without fix PRs the next answer is the agent prompt, not the setting.
        _, config = self.run_installer(["slack", "none", "n", "y", "n", "n"])
        self.assertIs(config["agent-prompt"], True)
        self.assertEqual(self.gh_calls, [])

    def test_failed_permission_call_does_not_stop_the_installer(self):
        _, config = self.run_installer(["slack", "none", "y", "y", "n", "n", "n"],
                                       env={"STUB_GH_API_FAILS": "1"})
        self.assertIs(config["fixes.create-pr"], True)
        self.assertEqual(self.gh_calls, [REPO_VIEW_CALL, PR_PERMISSION_CALL])
        self.assertIn("Could not change it", self.result.stderr)


if __name__ == "__main__":
    unittest.main()
