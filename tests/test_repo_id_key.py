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


NOT_FOUND = "echo '{\"message\":\"Not Found\"}'; echo 'gh: Not Found (HTTP 404)' >&2; exit 1"
SERVER_ERROR = "echo 'gh: HTTP 502: Bad Gateway' >&2; exit 1"
RATE_LIMIT = "echo 'gh: API rate limit exceeded for installation. (HTTP 403)' >&2; exit 1"


class RepoIdStepTest(unittest.TestCase):
    def run_step(self, repo, this_repo="me/app", this_id="111", gh=None, token="t",
                 server="https://github.com", expect_code=0):
        """Runs the "Find the repository's ID" step and returns (key, stdout);
        key is None when the step fails. gh is the fake gh's script body, or
        a list of bodies for successive calls; None leaves gh off the PATH.
        A fake sleep records its delays in self.sleeps."""
        tmp = tempfile.mkdtemp(prefix="git-swabbed-repo-id-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(bin_dir)
        for tool in ("tr", "grep", "printf", "mktemp", "tail", "cat"):
            path = shutil.which(tool)
            if path:
                os.symlink(path, os.path.join(bin_dir, tool))

        def script(name, body):
            path = os.path.join(bin_dir, name)
            write(path, f"#!{BASH}\n{body}\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

        script("sleep", f"echo \"$1\" >> {tmp}/sleeps")
        if gh is not None:
            bodies = gh if isinstance(gh, list) else [gh]
            for n, body in enumerate(bodies, 1):
                write(os.path.join(tmp, f"gh-{n}"), body)
            # Call n runs body n; calls after the last repeat it.
            script("gh", f"""echo "$@" >> {tmp}/gh-calls
n=$(grep -c . {tmp}/gh-calls)
[ -f {tmp}/gh-$n ] || n={len(bodies)}
. {tmp}/gh-$n""")
        output = os.path.join(tmp, "out")
        open(output, "w").close()
        text = action_step("Find the repository's ID").split("run: |\n", 1)[1]
        lines = []
        for line in text.splitlines():
            if line.strip() and not line.startswith(" " * 8):
                break  # the comments above the next step
            lines.append(line[8:])
        env = {"PATH": bin_dir, "GITHUB_OUTPUT": output, "REPO": repo, "THIS_REPO": this_repo,
               "THIS_REPO_ID": this_id, "GH_TOKEN": token, "GH_ENTERPRISE_TOKEN": token,
               "GITHUB_SERVER_URL": server, "TMPDIR": tmp}
        done = subprocess.run([BASH, "-eo", "pipefail", "-c", "\n".join(lines)], env=env, cwd=tmp,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, expect_code, done.stdout + done.stderr)

        def read(name):
            path = os.path.join(tmp, name)
            return open(path).read().splitlines() if os.path.exists(path) else []
        self.gh_calls, self.sleeps = read("gh-calls"), read("sleeps")
        out = read("out")
        self.assertLessEqual(len(out), 2, out)
        if not out:
            return None, done.stdout
        self.assertTrue(out[0].startswith("key="))
        key = out[0][4:]
        # The ID goes with every key made from one (the usage counts hash
        # it), and with no key made from the name.
        if key.startswith("git-swabbed-repo-"):
            self.assertEqual(out[1:], [f"id={key[len('git-swabbed-repo-'):-1]}"])
        else:
            self.assertEqual(out[1:], [])
        return key, done.stdout

    def test_the_workflows_own_repo_uses_the_context_id_without_gh(self):
        key, out = self.run_step("me/app", gh="exit 1")
        self.assertEqual(key, "git-swabbed-repo-111/")
        self.assertEqual((self.gh_calls, out), ([], ""))

    def test_the_name_is_compared_ignoring_case(self):
        key, _ = self.run_step("Me/App", gh="exit 1")
        self.assertEqual(key, "git-swabbed-repo-111/")

    def test_no_id_in_the_context_falls_back_to_the_name(self):
        key, out = self.run_step("me/app", this_id="", gh="echo 5")
        self.assertEqual(key, "git-swabbed-seen-me/app/")
        self.assertTrue(out.startswith("::warning::This server gives no repository ID"))
        self.assertEqual(self.gh_calls, [])

    def test_another_repo_is_looked_up_with_gh_on_this_server(self):
        key, out = self.run_step("org/web", gh="echo 98765")
        self.assertEqual(key, "git-swabbed-repo-98765/")
        self.assertEqual(self.gh_calls, ["api --hostname github.com repos/org/web --jq .id"])
        self.assertEqual((out, self.sleeps), ("", []))
        self.run_step("org/web", gh="echo 7", server="https://ghe.example.test")
        self.assertEqual(self.gh_calls, ["api --hostname ghe.example.test repos/org/web --jq .id"])

    def test_a_lookup_that_cannot_work_falls_back_to_the_name_at_once(self):
        cases = [
            ("not found", NOT_FOUND, "t", "Could not look up the ID of org/web (gh: Not Found (HTTP 404))"),
            ("no access", "echo 'gh: Resource not accessible (HTTP 403)' >&2; exit 1", "t",
             "Could not look up the ID of org/web"),
            ("bad token", "echo 'gh: Bad credentials (HTTP 401)' >&2; exit 1", "t",
             "Could not look up the ID of org/web"),
            ("no gh", None, "t", "gh is not installed on this runner"),
            ("no token", "echo 5", "", "github-token is empty"),
        ]
        for name, gh, token, warning in cases:
            with self.subTest(name):
                key, out = self.run_step("org/web", gh=gh, token=token)
                self.assertEqual(key, "git-swabbed-seen-org/web/")
                self.assertTrue(out.startswith(f"::warning::{warning}"), out)
                self.assertEqual(self.sleeps, [])
                self.assertLessEqual(len(self.gh_calls), 1)

    def test_a_temporary_failure_is_retried(self):
        for name, first in (("server error", SERVER_ERROR), ("rate limit", RATE_LIMIT),
                            ("no reply", "exit 1"), ("not a number", "echo 12abc"),
                            ("two lines", "printf '12\\nabc\\n'")):
            with self.subTest(name):
                key, out = self.run_step("org/web", gh=[first, "echo 42"])
                self.assertEqual(key, "git-swabbed-repo-42/")
                self.assertEqual((len(self.gh_calls), self.sleeps, out), (2, ["10"], ""))

    def test_a_failure_that_persists_fails_the_job(self):
        key, out = self.run_step("org/web", gh=SERVER_ERROR, expect_code=1)
        self.assertIsNone(key)
        self.assertEqual((len(self.gh_calls), self.sleeps), (3, ["10", "20"]))
        self.assertTrue(out.startswith("::error::Could not look up the ID of org/web after 3 tries "
                                       "(gh: HTTP 502: Bad Gateway)"), out)

    def test_a_malformed_repository_fails_before_anything_is_written(self):
        for repo in ("org/web\nkey=x", "org", "org/web/extra", "", "org/we b"):
            with self.subTest(repr(repo)):
                key, out = self.run_step(repo, gh="echo 5", expect_code=1)
                self.assertIsNone(key)
                self.assertEqual(out, "::error::repository must be owner/name.\n")
                self.assertEqual(self.gh_calls, [])

    def test_the_step_comes_first_and_uses_the_input_token(self):
        step = action_step("Find the repository's ID")
        self.assertIn("    - name: Find the repository's ID\n      id: repo\n"
                      "      if: steps.mode.outputs.check == ''\n", step)
        self.assertIn("GH_TOKEN: ${{ inputs.github-token }}\n", step)
        self.assertIn("GH_ENTERPRISE_TOKEN: ${{ inputs.github-token }}\n", step)
        self.assertIn("THIS_REPO_ID: ${{ github.repository_id }}\n", step)
        with open(os.path.join(ROOT, "action.yml")) as f:
            text = f.read()
        steps = text.split("\n  steps:\n", 1)[1]
        # Only the check-setup step, which runs nothing else, comes before it.
        names = [s.split("\n")[0] for s in steps.split("    - name: ")[1:3]]
        self.assertEqual(names, ["Check the check-setup input", "Find the repository's ID"])


class NameKeyMigrationTest(unittest.TestCase):
    def test_the_name_keyed_list_is_restored_only_when_there_is_none(self):
        step = action_step("Restore the list saved under the repository's name")
        self.assertIn("if: steps.mode.outputs.check == '' && hashFiles('.git-swabbed/**') == ''\n", step)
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
