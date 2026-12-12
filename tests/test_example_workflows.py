"""Checks on example-org-workflow.yml that actionlint cannot make: the watch
job is skipped when the repo list is empty, so an empty matrix does not
fail the run. (CI's workflow-lint job runs actionlint on both examples.)"""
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

    def test_list_step_fails_when_gh_fails(self):
        # The default shell has no pipefail, so a failing gh piped into jq
        # would write an empty list and the run would stay green.
        repos = job_block(self.text, "repos")
        self.assertRegex(repos, re.compile(r"^        shell: bash$", re.M))

    def test_says_personal_accounts_work_but_templates_need_an_org(self):
        header = self.text.split("\nname:", 1)[0]
        self.assertIn("personal account", header)
        self.assertIn("username", header)
        self.assertIn("workflow template", header)


if __name__ == "__main__":
    unittest.main()
