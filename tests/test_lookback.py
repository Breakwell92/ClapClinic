"""Offline tests for the lookback-days default and how it is overridden."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_lookback), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import FIXED_NOW, load_clap_clinic


def write_report(path, days_old):
    """Writes a scanner report with one advisory published days_old ago."""
    published = (FIXED_NOW - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%SZ")
    vid = f"GHSA-age{days_old}-0000-0001"
    report = {
        "results": [{
            "source": {"path": "/github/workspace/package-lock.json", "type": "lockfile"},
            "packages": [{
                "package": {"name": "left-pad", "version": "1.0.0", "ecosystem": "npm"},
                "groups": [{"ids": [vid], "max_severity": "7.5"}],
                "vulnerabilities": [{
                    "id": vid,
                    "summary": f"Advisory published {days_old} days ago",
                    "published": published,
                    "modified": published,
                    "affected": [{
                        "package": {"name": "left-pad", "ecosystem": "npm"},
                        "ranges": [{"type": "SEMVER",
                                    "events": [{"introduced": "0"}, {"fixed": "1.3.0"}]}],
                    }],
                }],
            }],
        }],
    }
    with open(path, "w") as f:
        json.dump(report, f)
    return path


class LookbackTestCase(unittest.TestCase):
    def setUp(self):
        # Reports and config files live outside the per-test working
        # directory, because load_clap_clinic() creates that directory.
        self.files = tempfile.mkdtemp(prefix="clap-clinic-lookback-")
        self.addCleanup(shutil.rmtree, self.files, ignore_errors=True)

    def config_file(self, settings):
        path = os.path.join(self.files, "clap-clinic.json")
        with open(path, "w") as f:
            json.dump(settings, f)
        return path

    def reported(self, cc, days_old):
        path = write_report(os.path.join(self.files, f"report-{days_old}.json"), days_old)
        return len(cc.load_findings({}, path)) == 1


class DefaultLookbackTest(LookbackTestCase):
    def test_default_is_7_days(self):
        cc = load_clap_clinic(self)
        self.assertEqual(cc.LOOKBACK_DAYS, 7)

    def test_default_reports_5_day_old_advisory(self):
        cc = load_clap_clinic(self)
        self.assertTrue(self.reported(cc, 5))

    def test_default_reports_advisory_exactly_7_days_old(self):
        # Only advisories strictly older than the cutoff are dropped.
        cc = load_clap_clinic(self)
        self.assertTrue(self.reported(cc, 7))

    def test_default_drops_8_day_old_advisory(self):
        cc = load_clap_clinic(self)
        self.assertFalse(self.reported(cc, 8))

    def test_empty_input_uses_the_default(self):
        # action.yml passes the input through even when it is not set, so the
        # script sees LOOKBACK_DAYS="" and must fall back to the default.
        cc = load_clap_clinic(self, {"LOOKBACK_DAYS": ""})
        self.assertEqual(cc.LOOKBACK_DAYS, 7)
        self.assertTrue(self.reported(cc, 5))
        self.assertFalse(self.reported(cc, 8))


class LookbackOverrideTest(LookbackTestCase):
    def test_input_overrides_the_default(self):
        cc = load_clap_clinic(self, {"LOOKBACK_DAYS": "10"})
        self.assertEqual(cc.LOOKBACK_DAYS, 10)
        self.assertTrue(self.reported(cc, 8))

    def test_input_can_shorten_the_window(self):
        cc = load_clap_clinic(self, {"LOOKBACK_DAYS": "3"})
        self.assertFalse(self.reported(cc, 5))

    def test_config_file_overrides_the_default(self):
        config = self.config_file({"lookback-days": 3})
        cc = load_clap_clinic(self, {"CONFIG_FILE": config})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(cc.LOOKBACK_DAYS, 3)
        self.assertFalse(self.reported(cc, 5))

    def test_config_file_can_lengthen_the_window(self):
        config = self.config_file({"lookback-days": 10})
        cc = load_clap_clinic(self, {"CONFIG_FILE": config})
        self.assertEqual(cc.LOOKBACK_DAYS, 10)
        self.assertTrue(self.reported(cc, 8))

    def test_input_wins_over_config_file(self):
        config = self.config_file({"lookback-days": 3})
        cc = load_clap_clinic(self, {"CONFIG_FILE": config, "LOOKBACK_DAYS": "10"})
        self.assertEqual(cc.LOOKBACK_DAYS, 10)
        self.assertTrue(self.reported(cc, 8))

    def test_empty_input_falls_back_to_config_file(self):
        config = self.config_file({"lookback-days": 3})
        cc = load_clap_clinic(self, {"CONFIG_FILE": config, "LOOKBACK_DAYS": ""})
        self.assertEqual(cc.LOOKBACK_DAYS, 3)


if __name__ == "__main__":
    unittest.main()
