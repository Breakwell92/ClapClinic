"""Shared helpers for the offline tests.

clap_clinic reads environment variables and the config file when it is
imported, and keeps the results in module globals (NOW, LOOKBACK_DAYS,
SCAN_FILE, SEEN_FILE, ...). load_clap_clinic() gives each test a fresh copy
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

# Variables the action or a developer's shell might set that would change how
# the module behaves. They are removed before each import.
_PREFIXES = ("GITHUB_", "INPUT_", "RUNNER_")


def _settings_vars():
    """Every environment variable the module could read from a setting."""
    import clap_clinic

    names = set(clap_clinic.FILE_SETTINGS) | set(clap_clinic.INPUT_ONLY)
    return {n.upper().replace("-", "_") for n in names} | {
        "CONFIG_FILE", "SCAN_FILE", "SEEN_FILE", "LOOKBACK_DAYS",
        "WATCH_REPOSITORY", "OSV_SCANNER",
    }


def fixture(name):
    return os.path.join(FIXTURES, name)


def load_clap_clinic(test, env=None, now=FIXED_NOW):
    """Imports a fresh clap_clinic for one test and returns it.

    The test runs in an empty temporary directory, with no config file and
    only the environment variables given in env. Everything is undone by the
    test's cleanups.
    """
    tmp = tempfile.mkdtemp(prefix="clap-clinic-test-")
    test.addCleanup(shutil.rmtree, tmp, ignore_errors=True)

    old_cwd = os.getcwd()
    os.chdir(tmp)
    test.addCleanup(os.chdir, old_cwd)

    # mock.patch.dict restores os.environ afterwards, including anything
    # load_config_file() writes into it.
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    test.addCleanup(patcher.stop)

    # Set before the first import below so it cannot read a real config file.
    os.environ["CONFIG_FILE"] = "none"
    strip = _settings_vars()
    for name in list(os.environ):
        if name in strip or name.startswith(_PREFIXES):
            del os.environ[name]
    os.environ["CONFIG_FILE"] = "none"
    os.environ.update(env or {})

    import clap_clinic

    module = importlib.reload(clap_clinic)
    module.NOW = now
    test.tmpdir = tmp
    return module


class ClapClinicTestCase(unittest.TestCase):
    """Loads a fresh clap_clinic as self.cc before each test."""

    env = None

    def setUp(self):
        self.cc = load_clap_clinic(self, self.env)
