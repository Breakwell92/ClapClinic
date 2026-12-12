"""Shared helpers for the offline tests.

git_swabbed reads environment variables and the config file when it is
imported, and keeps the results in module globals (NOW, LOOKBACK_DAYS,
SCAN_FILE, SEEN_FILE, ...). load_git_swabbed() gives each test a fresh copy
of the module, imported in a temporary working directory with a controlled
environment and a fixed clock.
"""
import importlib
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(REPO_ROOT, "tests", "fixtures")

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# The clock every test runs at. Fixture dates are chosen relative to it.
FIXED_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

# Every other environment variable is removed before each import, so a
# setting, endpoint override or GitHub variable in a developer's shell (or one
# the module starts reading later) cannot change what a test sees.
_KEEP = {"PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "SYSTEMROOT", "PYTHONPATH"}
_KEEP_PREFIXES = ("LC_",)


def fixture(name):
    return os.path.join(FIXTURES, name)


def write_config(path, settings):
    """Writes settings, a dict laid out like .github/git-swabbed.yml (for
    example {"scanning": {"lookback-days": 9}}), as YAML to path, using the
    PyYAML bundled with the action. A string is written as it is."""
    vendor = os.path.join(REPO_ROOT, "vendor")
    if vendor not in sys.path:
        sys.path.insert(0, vendor)
    import yaml

    text = settings if isinstance(settings, str) else yaml.safe_dump(settings, sort_keys=False)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def load_git_swabbed(test, env=None, now=FIXED_NOW):
    """Imports a fresh git_swabbed for one test and returns it.

    The test runs in an empty temporary directory, with no config file and
    only the environment variables given in env. Everything is undone by the
    test's cleanups.
    """
    tmp = tempfile.mkdtemp(prefix="git-swabbed-test-")
    test.addCleanup(shutil.rmtree, tmp, ignore_errors=True)

    old_cwd = os.getcwd()
    os.chdir(tmp)
    test.addCleanup(os.chdir, old_cwd)

    # mock.patch.dict restores os.environ afterwards, including anything
    # load_config_file() writes into it.
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    test.addCleanup(patcher.stop)

    for name in list(os.environ):
        if name not in _KEEP and not name.startswith(_KEEP_PREFIXES):
            del os.environ[name]
    os.environ["CONFIG_FILE"] = "none"  # never read a real config file
    os.environ.update(env or {})

    import git_swabbed

    module = importlib.reload(git_swabbed)
    module.NOW = now
    test.tmpdir = tmp
    return module


class GitSwabbedTestCase(unittest.TestCase):
    """Loads a fresh git_swabbed as self.cc before each test."""

    env = None

    def setUp(self):
        self.cc = load_git_swabbed(self, self.env)
