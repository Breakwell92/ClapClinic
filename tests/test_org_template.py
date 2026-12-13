"""Checks on the organisation-wide template repo (DEV-216), built by
org-template/build.sh as split-template.yml builds it: its workflow is
example-org-workflow.yml itself, its settings file is read cleanly by the
list step, and its setup check runs that same workflow. (CI runs actionlint
on the built workflows.)"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "vendor"))
sys.path.insert(0, ROOT)

import yaml  # noqa: E402  (the copy bundled with the action)


class TemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dest = tempfile.mkdtemp(prefix="git-swabbed-template-")
        subprocess.run(["bash", os.path.join(ROOT, "org-template", "build.sh"), cls.dest], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dest, ignore_errors=True)

    def read(self, path):
        with open(os.path.join(self.dest, path)) as f:
            return f.read()

    def test_the_built_files(self):
        found = sorted(os.path.relpath(os.path.join(d, f), self.dest)
                       for d, _, files in os.walk(self.dest) for f in files)
        self.assertEqual(found, [".github/git-swabbed.yml", ".github/workflows/check-setup.yml",
                                 ".github/workflows/git-swabbed.yml", "README.md"])

    def test_the_workflow_is_the_example_exactly(self):
        with open(os.path.join(ROOT, "example-org-workflow.yml")) as f:
            self.assertEqual(self.read(".github/workflows/git-swabbed.yml"), f.read())

    def test_the_settings_file_is_read_cleanly_and_public_repos_are_off(self):
        import list_repos
        section = list_repos.read_config(os.path.join(self.dest, ".github", "git-swabbed.yml"))
        self.assertEqual(section, {"public-repos": "none"})
        self.assertEqual(list_repos.public_setting(section["public-repos"], "acme", "x"), "none")

    def test_the_setup_check_runs_the_real_workflow(self):
        check = yaml.safe_load(self.read(".github/workflows/check-setup.yml"))
        job = check["jobs"]["check"]
        # A push (such as a new copy's first commit) checks only once the token is set.
        self.assertEqual(job["needs"], "ready")
        self.assertEqual(job["if"], "github.event_name == 'workflow_dispatch' || needs.ready.outputs.token == 'true'")
        ready = check["jobs"]["ready"]
        self.assertEqual(ready["steps"][0]["env"], {"PAT": "${{ secrets.SWAB_ORG_TOKEN }}"})
        self.assertEqual(job["uses"], "./.github/workflows/git-swabbed.yml")
        self.assertEqual(job["secrets"], "inherit")
        self.assertEqual(job["with"]["check-setup"], "${{ inputs.check-setup || 'live' }}")
        on = check[True]
        self.assertEqual(on["push"]["paths"], [".github/git-swabbed.yml", ".github/workflows/**"])
        self.assertEqual(on["workflow_dispatch"]["inputs"]["check-setup"]["options"], ["live", "true"])
        # The workflow it calls accepts the input.
        workflow = yaml.safe_load(self.read(".github/workflows/git-swabbed.yml"))
        self.assertEqual(workflow[True]["workflow_call"]["inputs"]["check-setup"],
                         {"type": "string", "default": "false"})

    def test_the_readme_token_link_fills_in_the_form(self):
        readme = self.read("README.md")
        start = readme.index("https://github.com/settings/personal-access-tokens/new?")
        url = readme[start:readme.index(")", start)]
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["name"], ["GitSwabbed"])
        self.assertEqual(query["expires_in"], ["90"])
        for permission in ("contents", "issues", "pull_requests"):
            self.assertEqual(query[permission], ["write"])
        for words in ("Use this template", "Private", "gh secret set SWAB_ORG_TOKEN",
                      "gh workflow run check-setup.yml", "256", "Only select repositories"):
            self.assertIn(words, readme)

    def test_the_readme_names_the_secrets_the_workflow_uses(self):
        readme = self.read("README.md")
        workflow = self.read(".github/workflows/git-swabbed.yml")
        for secret in ("SWAB_ORG_TOKEN", "SWAB_SLACK_WEBHOOK_URL", "SWAB_WEBHOOK_URL"):
            self.assertIn(f"secrets.{secret}", workflow)
            self.assertIn(secret, readme)

    def test_the_readme_matches_the_workflow(self):
        readme = self.read("README.md")
        workflow = yaml.safe_load(self.read(".github/workflows/git-swabbed.yml"))
        self.assertEqual(workflow[True]["schedule"], [{"cron": "17 6 * * *"}])
        self.assertIn("06:17 UTC", readme)
        self.assertEqual(workflow["jobs"]["watch"]["strategy"]["max-parallel"], 5)
        self.assertIn("up to 5 at a time", readme)
        # notify appears twice, and the README says to keep both the same.
        notify = [s["with"]["notify"] for job in workflow["jobs"].values()
                  for s in job.get("steps", []) if "notify" in s.get("with", {})]
        self.assertEqual(notify, ["slack,webhook", "slack,webhook"])

    def test_the_readme_channel_lines_are_real_inputs_with_the_table_secrets(self):
        with open(os.path.join(ROOT, "action.yml")) as f:
            inputs = yaml.safe_load(f)["inputs"]
        readme = self.read("README.md")
        snippet = readme[readme.index("          # Jira"):]
        snippet = snippet[:snippet.index("```")]
        lines = [l.strip() for l in snippet.splitlines() if l.strip() and not l.strip().startswith("#")]
        self.assertGreaterEqual(len(lines), 11)
        for line in lines:
            name, value = line.split(":", 1)
            self.assertIn(name, inputs)
            if "secrets." in value:
                secret = value.split("secrets.")[1].split()[0]
                self.assertIn(f"`{secret}`", readme)

    def test_the_workflow_reads_inputs_not_event_inputs(self):
        # Under workflow_call (the setup check), github.event.inputs is empty.
        text = self.read(".github/workflows/git-swabbed.yml")
        self.assertNotIn("github.event.inputs", text)
        self.assertIn("inputs.check-setup", text)

    def test_split_publishes_only_from_main_with_the_build_script(self):
        with open(os.path.join(ROOT, ".github", "workflows", "split-template.yml")) as f:
            text = f.read()
        split = yaml.safe_load(text)
        self.assertEqual(split["jobs"]["split"]["if"],
                         "github.repository == 'Breakwell92/GitSwabbed' && github.ref == 'refs/heads/main'")
        self.assertEqual(split[True]["push"]["paths"],
                         ["org-template/**", "example-org-workflow.yml", ".github/workflows/split-template.yml"])
        self.assertIn('bash "$src/org-template/build.sh" .', text)
        # Its own token only, not the installer's, which can't reach the template repo.
        self.assertEqual(text.count("secrets."), 2)
        self.assertEqual(text.count("secrets.TEMPLATE_REPO_TOKEN"), 2)
        self.assertNotIn("--force", text)
        self.assertNotIn("push -f", text)


if __name__ == "__main__":
    unittest.main()
