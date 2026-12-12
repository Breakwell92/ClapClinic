"""The examples, installer and README point at the published action and
installer, Breakwell92/GitSwabbed@v1 and Breakwell92/gh-git-swabbed, not the
old your-org placeholders (other your-org examples, such as image names, can
stay)."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTION = "Breakwell92/GitSwabbed@v1"


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


class PublishedNamesTest(unittest.TestCase):
    def test_no_placeholder_action_or_installer_names_are_left(self):
        # Only the files git tracks: a checkout can hold untracked or ignored
        # copies (other worktrees, build output) that are not part of the repo.
        try:
            listed = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"],
                                    capture_output=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("needs git and a git checkout")
        names = [n for n in listed.decode().split("\0") if n]
        self.assertIn("README.md", names)
        pattern = re.compile(r"your-org/(gh-)?(git-swabbed|clap-clinic)", re.I)
        for name in names:
            path = os.path.join(ROOT, name)
            if os.path.abspath(path) == os.path.abspath(__file__):
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
            except (UnicodeDecodeError, OSError):
                continue
            with self.subTest(path=name):
                self.assertIsNone(pattern.search(text))

    def test_examples_use_the_published_action(self):
        for name in ["example-workflow.yml", "example-org-workflow.yml"]:
            with self.subTest(name=name):
                self.assertIn(f"- uses: {ACTION}\n", read(name))

    def test_installer_defaults_to_the_published_action(self):
        text = read("installer/gh-git-swabbed")
        self.assertIn(f'ACTION="${{GIT_SWABBED_ACTION:-${{CLAP_CLINIC_ACTION:-{ACTION}}}}}"', text)
        self.assertIn("gh extension install Breakwell92/gh-git-swabbed", text)

    def test_readme_names_both(self):
        text = read("README.md")
        self.assertIn(ACTION, text)
        self.assertIn("gh extension install Breakwell92/gh-git-swabbed", text)


if __name__ == "__main__":
    unittest.main()
