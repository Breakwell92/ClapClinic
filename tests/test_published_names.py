"""The examples, installer and README point at the published action and
installer, Breakwell92/ClapClinic@v1 and Breakwell92/gh-clap-clinic, not the
old your-org placeholders (other your-org examples, such as image names, can
stay)."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTION = "Breakwell92/ClapClinic@v1"


def read(name):
    with open(os.path.join(ROOT, name)) as f:
        return f.read()


class PublishedNamesTest(unittest.TestCase):
    def test_no_placeholder_action_or_installer_names_are_left(self):
        pattern = re.compile(r"your-org/(gh-)?clap-clinic", re.I)
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
            for filename in filenames:
                path = os.path.join(dirpath, filename)
                if os.path.abspath(path) == os.path.abspath(__file__):
                    continue
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except (UnicodeDecodeError, OSError):
                    continue
                with self.subTest(path=os.path.relpath(path, ROOT)):
                    self.assertIsNone(pattern.search(text))

    def test_examples_use_the_published_action(self):
        for name in ["example-workflow.yml", "example-org-workflow.yml"]:
            with self.subTest(name=name):
                self.assertIn(f"- uses: {ACTION}\n", read(name))

    def test_installer_defaults_to_the_published_action(self):
        text = read("installer/gh-clap-clinic")
        self.assertIn(f'ACTION="${{CLAP_CLINIC_ACTION:-{ACTION}}}"', text)
        self.assertIn("gh extension install Breakwell92/gh-clap-clinic", text)

    def test_readme_names_both(self):
        text = read("README.md")
        self.assertIn(ACTION, text)
        self.assertIn("gh extension install Breakwell92/gh-clap-clinic", text)


if __name__ == "__main__":
    unittest.main()
