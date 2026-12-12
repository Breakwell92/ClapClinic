"""The split-installer workflow publishes installer/ as the GitHub CLI
extension repo Breakwell92/gh-git-swabbed. gh installs an extension only from
a repo named gh-<name> with an executable of that name at its root, and the
split copies installer/ as it is, file modes included."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "split-installer.yml")
EXTENSION = "gh-git-swabbed"


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as f:
        return f.read()


def setting(text, key):
    match = re.search(rf"^\s+{key}:\s*(.+?)\s*$", text, re.M)
    return match and match.group(1)


class SplitWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.text = read(".github", "workflows", "split-installer.yml")
        self.split = self.text.split("uses: danharrin/monorepo-split-github-action@", 1)[1]

    def test_splits_installer_into_the_extension_repo(self):
        self.assertEqual(setting(self.split, "package_directory"), "installer")
        self.assertEqual(setting(self.split, "repository_organization"), "Breakwell92")
        self.assertEqual(setting(self.split, "repository_name"), EXTENSION)
        self.assertEqual(setting(self.split, "branch"), "main")

    def test_runs_on_pushes_to_main_that_touch_the_installer(self):
        on = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertRegex(on, r"push:\n\s+branches: \[main\]\n\s+paths:\n(\s+- .+\n)*\s+- \"installer/\*\*\"")
        self.assertIn("workflow_dispatch:", on)

    def test_pushes_with_the_installer_token_only_and_reads_otherwise(self):
        self.assertRegex(self.text, r"\npermissions:\n  contents: read\n")
        self.assertEqual(setting(self.split, "PAT"), "${{ secrets.INSTALLER_REPO_TOKEN }}")
        self.assertNotIn("GITHUB_TOKEN", self.text)  # the action would use it instead

    def test_skips_with_a_warning_when_the_token_is_not_set(self):
        steps = self.text.split("\n    steps:\n", 1)[1].split("\n      - ")
        steps[0] = steps[0].removeprefix("      - ")
        self.assertEqual(len(steps), 3)
        self.assertIn("::warning::INSTALLER_REPO_TOKEN is not set", steps[0])
        for step in steps[1:]:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn("if: steps.token.outputs.set == 'true'", step)

    def test_runs_only_in_the_published_repo(self):
        self.assertIn("if: github.repository == 'Breakwell92/GitSwabbed'", self.text)


class InstallerFolderTest(unittest.TestCase):
    def test_only_the_extension_and_its_readme_are_published(self):
        # Everything in installer/ is copied to the public extension repo.
        self.assertEqual(sorted(os.listdir(os.path.join(ROOT, "installer"))),
                         ["README.md", EXTENSION])

    def test_the_extension_is_executable_in_git(self):
        try:
            out = subprocess.run(["git", "-C", ROOT, "ls-files", "-s", f"installer/{EXTENSION}"],
                                 capture_output=True, text=True, check=True).stdout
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
