"""The split-installer workflow publishes installer/ as the GitHub CLI
extension repo Breakwell92/gh-git-swabbed. gh installs an extension only from
a repo named gh-<name> with an executable of that name at its root. The
workflow's shell steps are run here against local repos."""
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTENSION = "gh-git-swabbed"


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


WORKFLOW = read(".github", "workflows", "split-installer.yml")


def step(name):
    """The text of the step called name, up to the next step."""
    after = WORKFLOW.split(f"\n      - name: {name}\n", 1)[1]
    return after.split("\n      - ", 1)[0]


def step_env(name):
    block = step(name).split("\n        env:\n", 1)[1].split("\n        run: |", 1)[0]
    return dict(re.findall(r"^          ([A-Z_]+): (.+)$", block, re.M))


def step_script(name):
    body = step(name).split("\n        run: |\n", 1)[1]
    return textwrap.dedent(body)


def git(*args, cwd=None, **kw):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          **kw).stdout


class WorkflowSettingsTest(unittest.TestCase):
    def test_runs_on_pushes_to_main_that_touch_the_installer(self):
        on = WORKFLOW.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertRegex(on, r"push:\n\s+branches: \[main\]\n\s+paths:\n(\s+- .+\n)*\s+- \"installer/\*\*\"")
        self.assertIn("workflow_dispatch:", on)

    def test_publishes_only_main_of_the_published_repo(self):
        self.assertIn("if: github.repository == 'Breakwell92/GitSwabbed' && "
                      "github.ref == 'refs/heads/main'", WORKFLOW)

    def test_reads_only_and_pushes_with_the_installer_token(self):
        self.assertRegex(WORKFLOW, r"\npermissions:\n  contents: read\n")
        secret = "${{ secrets.INSTALLER_REPO_TOKEN }}"
        self.assertEqual(step_env("Check the token is set"), {"PAT": secret})
        env = step_env("Copy installer/ to gh-git-swabbed")
        self.assertEqual(env["PAT"], secret)
        self.assertEqual(env["EXTENSION_REPO_URL"], f"https://github.com/Breakwell92/{EXTENSION}.git")
        self.assertEqual(WORKFLOW.count("secrets."), 2)

    def test_later_steps_run_only_with_the_token(self):
        steps = WORKFLOW.split("\n    steps:\n", 1)[1].split("\n      - ")
        self.assertEqual(len(steps), 3)
        for later in steps[1:]:
            with self.subTest(step=later.splitlines()[0]):
                self.assertIn("if: steps.token.outputs.set == 'true'", later)

    def check_token(self, pat):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "output")
            open(out, "w").close()
            env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": out, "PAT": pat}
            run = subprocess.run(["bash", "-c", step_script("Check the token is set")],
                                 env=env, capture_output=True, text=True, check=True)
            with open(out) as f:
                return f.read().strip(), run.stdout

    def test_token_check_says_whether_the_secret_is_set(self):
        self.assertEqual(self.check_token("github_pat_x")[0], "set=true")
        output, stdout = self.check_token("")
        self.assertEqual(output, "set=false")
        self.assertIn("::warning::INSTALLER_REPO_TOKEN is not set", stdout)


class CopyStepTest(unittest.TestCase):
    """Runs the copy step against a local bare repo standing in for
    gh-git-swabbed, from a stand-in GitSwabbed checkout."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.remote = os.path.join(self.tmp, "remote.git")
        git("init", "-q", "--bare", "-b", "main", self.remote)
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(os.path.join(self.src, "installer"))
        git("init", "-q", "-b", "main", self.src)
        for k, v in [("user.name", "t"), ("user.email", "t@example.test")]:
            git("config", k, v, cwd=self.src)
        self.write("installer/gh-git-swabbed", "#!/bin/sh\necho hi\n", mode=0o755)
        self.write("installer/README.md", "# gh-git-swabbed\n")
        self.write("action.yml", "not published\n")

    def write(self, path, text, mode=0o644):
        full = os.path.join(self.src, path)
        with open(full, "w") as f:
            f.write(text)
        os.chmod(full, mode)

    def commit_and_copy(self, message):
        git("add", "-A", cwd=self.src)
        git("commit", "-q", "--allow-empty", "-m", message, cwd=self.src)
        sha = git("rev-parse", "HEAD", cwd=self.src).strip()
        runner = os.path.join(self.tmp, "runner")
        os.makedirs(runner, exist_ok=True)
        env = {"PATH": os.environ["PATH"], "HOME": self.tmp, "GIT_CONFIG_NOSYSTEM": "1",
               "PAT": "unused", "EXTENSION_REPO_URL": self.remote, "GITHUB_WORKSPACE": self.src,
               "GITHUB_SHA": sha, "RUNNER_TEMP": runner}
        return subprocess.run(["bash", "-c", step_script("Copy installer/ to gh-git-swabbed")],
                              env=env, capture_output=True, text=True), sha

    def published(self):
        return git("ls-tree", "main", cwd=self.remote)

    def test_first_copy_into_an_empty_repo(self):
        run, sha = self.commit_and_copy("Add the installer\n\nWith a body.")
        self.assertEqual(run.returncode, 0, run.stderr)
        tree = self.published()
        self.assertRegex(tree, r"100755 blob \w+\tgh-git-swabbed")
        self.assertRegex(tree, r"100644 blob \w+\tREADME.md")
        self.assertNotIn("action.yml", tree)
        message = git("log", "-1", "--format=%B", "main", cwd=self.remote)
        self.assertIn("Add the installer\n\nWith a body.", message)
        self.assertIn(f"Copied from Breakwell92/GitSwabbed@{sha}", message)

    def test_later_copies_add_a_commit_and_delete_removed_files(self):
        self.commit_and_copy("First")
        self.write("installer/README.md", "# changed\n")
        self.write("installer/extra.txt", "x\n")
        self.commit_and_copy("Second")
        os.remove(os.path.join(self.src, "installer", "extra.txt"))
        run, _ = self.commit_and_copy("Third")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(git("rev-list", "--count", "main", cwd=self.remote).strip(), "3")
        self.assertNotIn("extra.txt", self.published())
        self.assertEqual(git("show", "main:README.md", cwd=self.remote), "# changed\n")

    def test_no_commit_when_nothing_changed(self):
        self.commit_and_copy("First")
        run, _ = self.commit_and_copy("Only action.yml changed")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("already matches", run.stdout)
        self.assertEqual(git("rev-list", "--count", "main", cwd=self.remote).strip(), "1")

    def test_never_force_pushes(self):
        script = step_script("Copy installer/ to gh-git-swabbed")
        self.assertIn("git push -q origin HEAD:main", script)
        self.assertNotRegex(script, r"git push.*(\s-f\b|--force|\+)")

    def test_git_gets_the_token_from_the_environment_only(self):
        script = step_script("Copy installer/ to gh-git-swabbed")
        setup = script.split("git remote add", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.environ["PATH"], "HOME": tmp, "GIT_CONFIG_NOSYSTEM": "1",
                   "PAT": "token-from-env", "RUNNER_TEMP": tmp, "GITHUB_WORKSPACE": tmp,
                   "GIT_TERMINAL_PROMPT": "0"}
            # A helper outside the repo, like a developer's keychain, must not answer.
            with open(os.path.join(tmp, ".gitconfig"), "w") as f:
                f.write('[credential]\n\thelper = "!f() { echo username=other; echo password=wrong; }; f"\n')
            subprocess.run(["bash", "-c", setup], env=env, check=True, capture_output=True)
            filled = subprocess.run(["git", "-C", os.path.join(tmp, "gh-git-swabbed"), "credential", "fill"],
                                    input="protocol=https\nhost=github.com\n\n", env=env,
                                    capture_output=True, text=True, check=True).stdout
            self.assertIn("username=x-access-token\npassword=token-from-env\n", filled)
            with open(os.path.join(tmp, "gh-git-swabbed", ".git", "config")) as f:
                self.assertNotIn("token-from-env", f.read())

    def test_fails_when_the_repo_cannot_be_read(self):
        shutil.rmtree(self.remote)
        run, _ = self.commit_and_copy("First")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("::error::Could not read Breakwell92/gh-git-swabbed", run.stdout)


class InstallerFolderTest(unittest.TestCase):
    def test_only_the_extension_its_readme_and_licence_are_published(self):
        # Everything in installer/ is copied to the public extension repo.
        self.assertEqual(sorted(os.listdir(os.path.join(ROOT, "installer"))),
                         ["LICENSE", "README.md", EXTENSION])

    def test_the_published_licence_matches_the_repo_licence(self):
        # The extension repo is published on its own, so it carries a copy of
        # the licence, which must not drift from the one at the root.
        with open(os.path.join(ROOT, "LICENSE")) as f:
            root = f.read()
        with open(os.path.join(ROOT, "installer", "LICENSE")) as f:
            self.assertEqual(f.read(), root)
        self.assertTrue(root.startswith("MIT License\n"))

    def test_the_extension_is_executable_in_git(self):
        try:
            out = git("-C", ROOT, "ls-files", "-s", f"installer/{EXTENSION}")
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        if not out:
            self.skipTest("installer not tracked yet")
        self.assertTrue(out.startswith("100755 "), out)

    def test_readme_gives_the_install_commands(self):
        text = read("installer", "README.md")
        self.assertIn(f"gh extension install Breakwell92/{EXTENSION}", text)
        self.assertIn("gh git-swabbed init", text)
        self.assertIn("https://github.com/Breakwell92/GitSwabbed", text)


if __name__ == "__main__":
    unittest.main()
