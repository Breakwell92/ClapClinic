"""Checks that build junk and local run files stay out of the repo."""
import os
import shutil
import subprocess
import tempfile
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


def ignored_by_gitignore(paths, cwd_args=()):
    """Returns the paths that the repo's top-level .gitignore ignores. -v
    names the file and pattern each match came from, so .git/info/exclude
    or another ignore file cannot make a path count. With -v, git also
    lists paths whose last match is a "!" pattern, which re-includes them:
    those are not ignored."""
    # --no-index checks the patterns even for paths that do not exist.
    result = git(*cwd_args, "check-ignore", "--no-index", "-v", *paths)
    # 0: some paths ignored; 1: none. Anything else is an error.
    if result.returncode not in (0, 1):
        raise AssertionError(f"git check-ignore failed: {result.stderr.strip()}")
    matched = []
    for line in result.stdout.splitlines():
        source, path = line.split("\t", 1)
        file, _, pattern = source.split(":", 2)
        if file == ".gitignore" and not pattern.startswith("!"):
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
            "__pycache__/git_swabbed.cpython-312.pyc",
            "tests/__pycache__/helpers.cpython-310.pyc",
            "git_swabbed.pyc",
            ".git-swabbed/seen.json",
            ".git-swabbed/packages.json",
            "osv-results.json",
            "osv-results.json.image0.json",
            "osv-results.json.after.json",
        ]
        self.assertEqual(ignored_by_gitignore(paths), sorted(paths))

    def test_source_files_are_not_ignored(self):
        paths = ["git_swabbed.py", "action.yml", "tests/fixtures/old.json",
                 "example-config.yml", "README.md", "vendor/yaml/__init__.py",
                 "vendor/yaml/LICENSE", "vendor/README.md", "list_repos.py", "list-repos/action.yml",
                 "setup_check.py"]
        self.assertEqual(ignored_by_gitignore(paths), [])


class ParseTest(unittest.TestCase):
    """ignored_by_gitignore() on a throwaway repo with a known .gitignore."""

    def setUp(self):
        if not shutil.which("git"):
            self.skipTest("needs git")
        self.repo = tempfile.mkdtemp(prefix="git-swabbed-hygiene-")
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        with open(os.path.join(self.repo, ".gitignore"), "w") as f:
            f.write("*.json\n!keep.json\n")
        # git init only makes .git/info from its template, which a custom
        # init.templateDir may leave out.
        os.makedirs(os.path.join(self.repo, ".git", "info"), exist_ok=True)
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "w") as f:
            f.write("*.txt\n")

    def ignored(self, *paths):
        return ignored_by_gitignore(list(paths), ("-C", self.repo))

    def test_re_included_path_is_not_ignored(self):
        self.assertEqual(self.ignored("drop.json", "keep.json"), ["drop.json"])

    def test_other_ignore_files_do_not_count(self):
        self.assertEqual(self.ignored("notes.txt"), [])


if __name__ == "__main__":
    unittest.main()
