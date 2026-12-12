"""The list of reported advisories is cached under the repository's numeric
ID, so renaming the repo keeps it. Lists cached under the name before v1.1.3
are picked up once. The ID step is run here with bash and a fake gh."""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from test_installer import BASH
from test_rename_compat import ROOT, action_step, write


class RepoIdStepTest(unittest.TestCase):
    def run_step(self, repo, this_repo="me/app", this_id="111", gh=None):
        """Runs the "Find the repository's ID" step; returns (key, stdout).
        gh is the fake gh's script body; None leaves gh off the PATH."""
        tmp = tempfile.mkdtemp(prefix="git-swabbed-repo-id-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        for tool in ("tr", "grep", "printf"):
            path = shutil.which(tool)
            if path:
                os.symlink(path, os.path.join(bin_dir, tool))
        if gh is not None:
            fake = os.path.join(bin_dir, "gh")
            write(fake, f"#!{BASH}\necho \"$@\" >> {tmp}/gh-calls\n{gh}\n")
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        output = os.path.join(tmp, "out")
        open(output, "w").close()
        script = action_step("Find the repository's ID").split("run: |\n", 1)[1]
        lines = []
        for line in script.splitlines():
            if line.strip() and not line.startswith(" " * 8):
                break  # the comments above the next step
            lines.append(line[8:])
        script = "\n".join(lines)
        env = {"PATH": bin_dir, "GITHUB_OUTPUT": output, "REPO": repo,
               "THIS_REPO": this_repo, "THIS_REPO_ID": this_id, "GH_TOKEN": "t"}
        done = subprocess.run([BASH, "-eo", "pipefail", "-c", script], env=env, cwd=tmp,
                              capture_output=True, text=True, check=True)
        with open(output) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("key="))
        calls = os.path.join(tmp, "gh-calls")
        self.gh_calls = open(calls).read().splitlines() if os.path.exists(calls) else []
        return lines[0][4:], done.stdout

    def test_the_workflows_own_repo_uses_the_context_id_without_gh(self):
        key, out = self.run_step("me/app", gh="exit 1")
        self.assertEqual(key, "git-swabbed-repo-111/")
        self.assertEqual(self.gh_calls, [])
        self.assertEqual(out, "")

    def test_the_name_is_compared_ignoring_case(self):
        key, _ = self.run_step("Me/App", gh="exit 1")
        self.assertEqual(key, "git-swabbed-repo-111/")

    def test_another_repo_is_looked_up_with_gh(self):
        key, out = self.run_step("org/web", gh="echo 98765")
        self.assertEqual(key, "git-swabbed-repo-98765/")
        self.assertEqual(self.gh_calls, ["api repos/org/web --jq .id"])
        self.assertEqual(out, "")

    def test_a_failed_lookup_warns_and_falls_back_to_the_name(self):
        for gh in ("echo 'HTTP 404: Not Found' >&2; exit 1", "echo not-a-number", None):
            with self.subTest(gh=gh):
                key, out = self.run_step("org/web", gh=gh)
                self.assertEqual(key, "git-swabbed-seen-org/web/")
                self.assertTrue(out.startswith("::warning::Could not look up the ID of org/web"))

    def test_the_step_comes_first_and_uses_the_input_token(self):
        step = action_step("Find the repository's ID")
        self.assertIn("    - name: Find the repository's ID\n      id: repo\n", step)
        self.assertIn("GH_TOKEN: ${{ inputs.github-token }}\n", step)
        self.assertIn("THIS_REPO_ID: ${{ github.repository_id }}\n", step)
        with open(os.path.join(ROOT, "action.yml")) as f:
            text = f.read()
        steps = text.split("\n  steps:\n", 1)[1]
        self.assertTrue(steps.lstrip("\n").split("\n    - name: ", 1)[0].strip().startswith("#"))
        self.assertEqual(steps.split("    - name: ")[1].split("\n")[0], "Find the repository's ID")


class NameKeyMigrationTest(unittest.TestCase):
    def test_the_name_keyed_list_is_restored_only_when_there_is_none(self):
        step = action_step("Restore the list saved under the repository's name")
        self.assertIn("if: hashFiles('.git-swabbed/**') == ''\n", step)
        self.assertRegex(step, r"uses: actions/cache/restore@[0-9a-f]{40} # v")
        # Same path as the main cache, so the main step saves it under the ID.
        self.assertIn("path: .git-swabbed\n", step)
        self.assertIn("key: git-swabbed-seen-${{ inputs.repository }}/${{ github.run_id }}\n", step)
        self.assertIn("restore-keys: git-swabbed-seen-${{ inputs.repository }}/\n", step)

    def test_id_and_name_keys_cannot_match_each_other(self):
        # A name key's prefix is git-swabbed-seen-<owner>/<name>/; an ID key's
        # is git-swabbed-repo-<digits>/. Neither starts with the other.
        self.assertFalse("git-swabbed-repo-1/".startswith("git-swabbed-seen-"))
        self.assertFalse("git-swabbed-seen-x/y/".startswith("git-swabbed-repo-"))


if __name__ == "__main__":
    unittest.main()
