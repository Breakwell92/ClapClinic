"""Runs installer/gh-clap-clinic with piped answers and stub git and gh, and
checks the files it writes: valid JSON, and workflow values that survive
quotes, colons and backslashes. Uses the local bash: 3.2 on macOS, 5 on the
Ubuntu CI runners, so CI also runs the installer in a bash:3.2 container and
lints the workflow with actionlint."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLER = os.path.join(ROOT, "installer", "gh-clap-clinic")
RUNNER = os.path.join(ROOT, "tests", "run_installer.sh")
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


@unittest.skipUnless(BASH, "needs bash")
class InstallerTest(unittest.TestCase):
    def run_installer(self, answers):
        out = tempfile.mkdtemp(prefix="clap-clinic-installer-")
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        result = subprocess.run(
            [BASH, RUNNER, INSTALLER, out], input="\n".join(answers) + "\n",
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        github = os.path.join(out, "repo", ".github")
        with open(os.path.join(github, "workflows", "clap-clinic.yml")) as f:
            workflow = f.read()
        with open(os.path.join(github, "clap-clinic.json")) as f:
            config = json.load(f)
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
        # channels, AI, fix PRs, agent prompt, set secrets now
        workflow, config = self.run_installer(["slack", "none", "n", "n", "n"])
        self.assertEqual(config, {"lookback-days": 7, "notify": ["slack"]})
        self.assertIn("slack-webhook-url: ${{ secrets.SLACK_WEBHOOK_URL }}", workflow)
        self.assertIn("permissions:\n  contents: read\n", workflow)

    def test_defaults_only(self):
        # Enter for every question but the last (setting secrets, default
        # yes, would call gh): slack is the default channel.
        workflow, config = self.run_installer([""] * 4 + ["n"])
        self.assertEqual(config["notify"], ["slack"])

    def test_answers_with_quotes_and_colons_break_neither_file(self):
        t = TRICKY
        workflow, config = self.run_installer([
            "jira, email", t["jira-base-url"], t["jira-project-key"], t["smtp-host"],
            t["email-to"], "anthropic", t["ai-model"], "y", "y", "n",
        ])
        self.assertEqual(config["notify"], ["jira", "email"])
        self.assertEqual(config["jira-project-key"], t["jira-project-key"])
        self.assertEqual(config["ai-model"], t["ai-model"])
        # read strips the trailing tab; nothing else is lost.
        self.assertEqual(config["email-to"], t["email-to"].rstrip("\t"))
        self.assertIs(config["create-pr"], True)
        self.assertIs(config["agent-prompt"], True)
        values = self.with_values(workflow)
        self.assertEqual(yaml_single_quoted(values["jira-base-url"]), t["jira-base-url"])
        self.assertEqual(yaml_single_quoted(values["smtp-host"]), t["smtp-host"])
        self.assertIn("permissions:\n  contents: write\n  pull-requests: write\n", workflow)

    def test_no_channel_and_no_settings(self):
        # Every list the installer expands can be empty here: no channel, so
        # no inputs, settings or secrets. bash 3.2 aborted on that.
        workflow, config = self.run_installer([",", "none", "n", "n"])
        self.assertEqual(config, {"lookback-days": 7})
        self.assertNotIn("        with:\n          ", workflow.split("uses: ", 2)[-1])

    def test_control_characters_are_dropped_from_both_files(self):
        # An arrow key pressed while typing adds ESC [ D.
        workflow, config = self.run_installer(
            ["jira, email", "https://x\x1b[D", "KEY\x1b[D", "smtp\tx\x7f", "a@b", "none",
             "n", "n", "n"])
        values = self.with_values(workflow)
        self.assertEqual(yaml_single_quoted(values["jira-base-url"]), "https://x[D")
        self.assertEqual(yaml_single_quoted(values["smtp-host"]), "smtpx")
        self.assertEqual(config["jira-project-key"], "KEY[D")

    def test_unusual_output_path(self):
        # The stub git must hand back any path unchanged.
        parent = tempfile.mkdtemp(prefix="clap-clinic-installer-")
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        out = os.path.join(parent, 'we"ird $x `y`')
        result = subprocess.run([BASH, RUNNER, INSTALLER, out], input="slack\nnone\nn\nn\nn\n",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(os.path.join(out, "repo", ".github", "clap-clinic.json")))

    def test_tab_inside_an_answer_is_escaped_in_json(self):
        _, config = self.run_installer(["jira", "https://x", "A\tB", "none", "n", "n", "n"])
        self.assertEqual(config["jira-project-key"], "A\tB")

    def test_answer_that_looks_like_an_echo_option_is_kept(self):
        _, config = self.run_installer(["jira", "https://x", "-n", "none", "n", "n", "n"])
        self.assertEqual(config["jira-project-key"], "-n")

    def test_github_issue_only_adds_the_issues_permission(self):
        workflow, config = self.run_installer(["github-issue", "none", "n", "n", "n"])
        self.assertEqual(config["notify"], ["github-issue"])
        self.assertIn("  issues: write\n", workflow)
        # No inputs, so no with: block under the action step.
        self.assertNotIn("        with:\n          ", workflow.split("uses: ", 2)[-1])


if __name__ == "__main__":
    unittest.main()
