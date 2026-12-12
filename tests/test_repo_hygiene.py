"""Checks that build junk and local run files stay out of the repo."""
import os
import shutil
import subprocess
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def git(*args):
    # No global excludes file: only the repo's own .gitignore should count.
    return subprocess.run(
        ["git", "-C", REPO_ROOT, "-c", "core.excludesFile=/dev/null", *args],
        capture_output=True, text=True,
    )


def git_available():
    return bool(shutil.which("git")) and git("rev-parse", "--git-dir").returncode == 0


def ignored_by_gitignore(paths):
    """Returns the paths that the repo's top-level .gitignore ignores. -v
    names the file each match came from, so .git/info/exclude or another
    ignore file cannot make a path count."""
    # --no-index checks the patterns even for paths that do not exist.
    result = git("check-ignore", "--no-index", "-v", *paths)
    # 0: some paths ignored; 1: none. Anything else is an error.
    if result.returncode not in (0, 1):
        raise AssertionError(f"git check-ignore failed: {result.stderr.strip()}")
    matched = []
    for line in result.stdout.splitlines():
        source, path = line.split("\t", 1)
        if source.split(":", 1)[0] == ".gitignore":
            matched.append(path)
    return sorted(matched)


class RepoHygieneTest(unittest.TestCase):
    def setUp(self):
        if not git_available():
            # In CI the checkout must be usable; elsewhere (an unpacked
            # archive, say) there is nothing to check.
            if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
                self.fail("git or the repo checkout is not available in CI")
            self.skipTest("needs git and a checkout of the repo")

    def test_no_bytecode_is_tracked(self):
        result = git("ls-files")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [p for p in result.stdout.splitlines()
             if "__pycache__" in p or p.endswith(".pyc")], []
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
            "osv-results.json.after.json",
        ]
        self.assertEqual(ignored_by_gitignore(paths), sorted(paths))

    def test_source_files_are_not_ignored(self):
        paths = ["clap_clinic.py", "action.yml", "tests/fixtures/old.json",
                 "example-config.json", "README.md"]
        self.assertEqual(ignored_by_gitignore(paths), [])


if __name__ == "__main__":
    unittest.main()
