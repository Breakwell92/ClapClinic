"""Checks that build junk and local run files stay out of the repo."""
import os
import shutil
import subprocess
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def git(*args):
    return subprocess.run(["git", "-C", REPO_ROOT, *args], capture_output=True, text=True)


@unittest.skipUnless(
    shutil.which("git") and git("rev-parse", "--git-dir").returncode == 0,
    "needs git and a checkout of the repo",
)
class RepoHygieneTest(unittest.TestCase):
    def test_no_bytecode_is_tracked(self):
        tracked = git("ls-files").stdout.splitlines()
        self.assertEqual(
            [p for p in tracked if "__pycache__" in p or p.endswith(".pyc")], []
        )

    def test_junk_and_local_run_files_are_ignored(self):
        paths = [
            "__pycache__/clap_clinic.cpython-312.pyc",
            "tests/__pycache__/helpers.cpython-310.pyc",
            "clap_clinic.pyc",
            ".clap-clinic/seen.json",
            ".clap-clinic/packages.json",
            "osv-results.json",
            "osv-results.json.image0.json",
        ]
        # --no-index checks the patterns even for paths that do not exist.
        result = git("check-ignore", "--no-index", *paths)
        self.assertEqual(sorted(result.stdout.splitlines()), sorted(paths))

    def test_source_files_are_not_ignored(self):
        paths = ["clap_clinic.py", "action.yml", "tests/fixtures/old.json",
                 "example-config.json", "README.md"]
        result = git("check-ignore", "--no-index", *paths)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
