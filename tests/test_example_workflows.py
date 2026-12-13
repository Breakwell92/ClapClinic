"""Checks on example-org-workflow.yml that actionlint cannot make: the watch
job is skipped when the repo list is empty, so an empty matrix does not
fail the run, and the repos come from the list-repos action. (CI's
workflow-lint job runs actionlint on both examples.)"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def job_block(text, job):
    """The lines of one top-level job under jobs:, up to the next job."""
    match = re.search(rf"^  {job}:\n((?:    .*\n|\n)*)", text, re.M)
    assert match, f"no job {job!r}"
    return match.group(1)


class OrgWorkflowTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "example-org-workflow.yml")) as f:
            self.text = f.read()

    def test_watch_job_is_skipped_for_an_empty_list(self):
        watch = job_block(self.text, "watch")
        conditions = re.findall(r"^    if: (.+)$", watch, re.M)
        # Exactly this: both checks joined by &&, and no status function
        # such as always(), so a failed repos job still skips watch.
        self.assertEqual(conditions, [
            "needs.repos.outputs.list != '[]' && needs.repos.outputs.list != ''"])
        self.assertIn("fromJSON(needs.repos.outputs.list)", watch)

    def test_repos_come_from_the_list_repos_action(self):
        # list_repos.py fails the job when gh fails, so a missing or expired
        # token can't produce an empty list that quietly skips every repo
        # (tested in test_list_repos). It reads this repo's config file, so
        # the job checks this repo out first.
        repos = job_block(self.text, "repos")
        self.assertIn("uses: Breakwell92/GitSwabbed/list-repos@v1", repos)
        self.assertIn("token: ${{ secrets.SWAB_ORG_TOKEN }}", repos)
        self.assertLess(repos.index("uses: actions/checkout@"), repos.index("list-repos@v1"))
        self.assertNotIn("gh repo list", repos)

    def test_list_step_is_given_the_scans_notify(self):
        notify = re.findall(r"^\s+notify: (.+)$", self.text, re.M)
        self.assertEqual(len(notify), 2, notify)
        self.assertEqual(notify[0], notify[1])

    def test_header_says_public_repos_are_opt_in(self):
        header = self.text.split("\nname:", 1)[0]
        self.assertIn("no public repos unless", header)
        self.assertIn("public-repos: all", header)

    def test_says_personal_accounts_work_but_templates_need_an_org(self):
        header = self.text.split("\nname:", 1)[0]
        self.assertIn("personal account", header)
        self.assertIn("username", header)
        self.assertIn("workflow template", header)



class SetupCheckTest(unittest.TestCase):
    def test_both_examples_offer_the_setup_check_when_run_by_hand(self):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "vendor"))
        import yaml
        for name in ("example-workflow.yml", "example-org-workflow.yml"):
            with self.subTest(name=name):
                with open(os.path.join(ROOT, name)) as f:
                    text = f.read()
                dispatch = yaml.safe_load(text)[True]["workflow_dispatch"]
                self.assertEqual(dispatch["inputs"]["check-setup"]["options"], ["false", "true", "live"])
                self.assertEqual(dispatch["inputs"]["check-setup"]["default"], "false")
                # On a schedule inputs is empty, so the || keeps it a real scan.
                self.assertIn("check-setup: ${{ inputs.check-setup || 'false' }}", text)


if __name__ == "__main__":
    unittest.main()
