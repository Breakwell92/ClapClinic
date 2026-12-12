"""Offline tests for the new-dependency check: advisories of any age are
reported for packages and versions that are new since the last run."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_new_dependency), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import FIXED_NOW, GitSwabbedTestCase, fixture, load_git_swabbed

# old.json: requests 2.19.0 in requirements.txt, with one advisory published
# 2022-03-01, far outside the 7-day lookback.
def lock():
    # Sources are relative to the working directory, which each test sets.
    return os.path.relpath("/github/workspace/requirements.txt")
OLD_ADVISORY = "GHSA-old0-0000-0001"
IMAGE = "image alpine:3.19"
OLD_IMAGE_ADVISORY = "ALPINE-CVE-2021-22222"
FRESH_IMAGE_ADVISORY = "ALPINE-CVE-2026-11111"


def report_with_ages(path, *days_old):
    """Writes a report for left-pad 1.0.0 with one advisory per age."""
    vulns = []
    for days in days_old:
        published = (FIXED_NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        vulns.append({
            "id": f"GHSA-age{days}-0000-0001",
            "summary": f"Advisory published {days} days ago",
            "published": published,
            "modified": published,
        })
    report = {"results": [{
        "source": {"path": "/github/workspace/package-lock.json", "type": "lockfile"},
        "packages": [{
            "package": {"name": "left-pad", "version": "1.0.0", "ecosystem": "npm"},
            "vulnerabilities": vulns,
        }],
    }]}
    with open(path, "w") as f:
        json.dump(report, f)
    return path


def ids(findings):
    return sorted(f["id"] for f in findings)


class LoadFindingsNewDependencyTest(GitSwabbedTestCase):
    env = {"LOOKBACK_DAYS": "7"}

    def load(self, new, seen=None):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.cc.load_findings(seen or {}, fixture("old.json"), new=new)

    def test_new_package_with_a_2022_advisory_is_reported_and_flagged(self):
        findings = self.load({(lock(), "requests", "2.19.0")})
        self.assertEqual(ids(findings), [OLD_ADVISORY])
        self.assertIs(findings[0]["new_dependency"], True)
        self.assertEqual(findings[0]["lockfile"], lock())

    def test_existing_package_with_a_2022_advisory_is_not_reported(self):
        self.assertEqual(self.load(set()), [])

    def test_no_snapshot_reports_nothing_extra(self):
        self.assertEqual(self.load(None), [])

    def test_new_package_in_another_source_does_not_count(self):
        self.assertEqual(self.load({("other/requirements.txt", "requests", "2.19.0")}), [])

    def test_other_version_of_the_package_does_not_count(self):
        self.assertEqual(self.load({(lock(), "requests", "2.20.0")}), [])

    def test_seen_list_still_stops_repeats(self):
        seen = {f"{OLD_ADVISORY}|requests": FIXED_NOW.isoformat()}
        self.assertEqual(self.load({(lock(), "requests", "2.19.0")}, seen), [])

    def test_fresh_advisory_on_an_existing_package_is_not_flagged(self):
        findings = self.cc.load_findings({}, fixture("fresh.json"), new=set())
        self.assertEqual(len(findings), 1)
        self.assertIs(findings[0]["new_dependency"], False)


class NewDependencyLookbackTest(unittest.TestCase):
    def setUp(self):
        self.files = tempfile.mkdtemp(prefix="git-swabbed-newdep-")
        self.addCleanup(shutil.rmtree, self.files, ignore_errors=True)
        self.report = report_with_ages(os.path.join(self.files, "r.json"), 3, 200, 730)

    def found(self, env, new=True):
        cc = load_git_swabbed(self, {"LOOKBACK_DAYS": "7", **env})
        new = {(os.path.relpath("/github/workspace/package-lock.json"), "left-pad", "1.0.0")} \
            if new else set()
        return cc, ids(cc.load_findings({}, self.report, new=new))

    def test_default_is_all(self):
        cc, found = self.found({})
        self.assertIsNone(cc.NEW_DEPENDENCY_LOOKBACK_DAYS)
        self.assertEqual(found, ["GHSA-age200-0000-0001", "GHSA-age3-0000-0001",
                                 "GHSA-age730-0000-0001"])

    def test_365_days_drops_a_2_year_old_advisory_on_a_new_package(self):
        cc, found = self.found({"NEW_DEPENDENCY_LOOKBACK": "365"})
        self.assertEqual(cc.NEW_DEPENDENCY_LOOKBACK_DAYS, 365)
        self.assertEqual(found, ["GHSA-age200-0000-0001", "GHSA-age3-0000-0001"])

    def test_365_days_does_not_widen_the_window_for_existing_packages(self):
        _, found = self.found({"NEW_DEPENDENCY_LOOKBACK": "365"}, new=False)
        self.assertEqual(found, ["GHSA-age3-0000-0001"])

    def test_a_shorter_window_never_drops_what_lookback_days_keeps(self):
        _, found = self.found({"NEW_DEPENDENCY_LOOKBACK": "1"})
        self.assertEqual(found, ["GHSA-age3-0000-0001"])

    def test_more_than_a_century_means_all(self):
        cc, found = self.found({"NEW_DEPENDENCY_LOOKBACK": "999999"})
        self.assertIsNone(cc.NEW_DEPENDENCY_LOOKBACK_DAYS)
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertEqual(len(found), 3)

    def test_a_century_is_still_a_number(self):
        cc, found = self.found({"NEW_DEPENDENCY_LOOKBACK": "36500"})
        self.assertEqual(cc.NEW_DEPENDENCY_LOOKBACK_DAYS, 36500)
        self.assertEqual(len(found), 3)

    def test_all_is_case_insensitive(self):
        cc, _ = self.found({"NEW_DEPENDENCY_LOOKBACK": "ALL"})
        self.assertIsNone(cc.NEW_DEPENDENCY_LOOKBACK_DAYS)
        self.assertEqual(cc.CONFIG_ERRORS, [])

    def test_bad_value_is_a_config_error_and_falls_back_to_all(self):
        for value in ("soon", "-5"):
            with self.subTest(value=value):
                cc, found = self.found({"NEW_DEPENDENCY_LOOKBACK": value})
                self.assertIsNone(cc.NEW_DEPENDENCY_LOOKBACK_DAYS)
                self.assertEqual(len(cc.CONFIG_ERRORS), 1)
                self.assertIn("new-dependency-lookback", cc.CONFIG_ERRORS[0])
                self.assertEqual(len(found), 3)

    def test_settings_can_come_from_the_config_file(self):
        config = os.path.join(self.files, "git-swabbed.json")
        with open(config, "w") as f:
            json.dump({"new-dependency-check": False, "new-dependency-lookback": 365}, f)
        with contextlib.redirect_stdout(io.StringIO()):
            cc = load_git_swabbed(self, {"CONFIG_FILE": config})
        self.assertEqual(cc.CONFIG_ERRORS, [])
        self.assertFalse(cc.NEW_DEPENDENCY_CHECK)
        self.assertEqual(cc.NEW_DEPENDENCY_LOOKBACK_DAYS, 365)


class MainNewDependencyTest(GitSwabbedTestCase):
    # No channel is configured and the network is blocked, so nothing leaves
    # the test.
    env = {"SCAN_FILE": fixture("old.json"), "LOOKBACK_DAYS": "7", "EXPLOIT_SIGNALS": "false"}

    def run_main(self, deliver=None):
        """Runs main() once. deliver=True or False adds a webhook channel
        that succeeds or fails; None leaves no channel configured."""
        output = os.path.join(self.tmpdir, "github-output")
        if os.path.exists(output):
            os.remove(output)
        os.environ["GITHUB_OUTPUT"] = output
        if deliver is not None:
            os.environ["WEBHOOK_URL"] = "https://example.invalid/hook"

            def send(title, body, ctx):
                if not deliver:
                    raise RuntimeError("webhook down")
            self.cc.CHANNELS["webhook"] = (["WEBHOOK_URL"], send)
        blocked = mock.patch.object(
            self.cc.urllib.request, "urlopen", side_effect=AssertionError("network used")
        )
        out = io.StringIO()
        with blocked, contextlib.redirect_stdout(out):
            code = self.cc.main()
        with open(output) as f:
            count = int(f.read().split("findings-count=")[1].split()[0])
        return code, count, out.getvalue()

    def test_new_package_with_an_old_advisory_is_reported(self):
        self.cc.save_packages({lock(): [["PyPI", "requests", "2.18.0"]]})
        code, count, out = self.run_main()
        self.assertEqual((code, count), (0, 1))
        self.assertIn("1 new advisory", out)
        # The title and the summary say why an old advisory is reported.
        self.assertIn("(1 in new dependencies)", out)
        self.assertIn("NEW DEPENDENCY.", out)

    def test_unchanged_package_is_not_reported(self):
        self.cc.save_packages({lock(): [["PyPI", "requests", "2.19.0"]]})
        self.assertEqual(self.run_main()[:2], (0, 0))

    def test_no_snapshot_reports_nothing_extra_and_saves_one(self):
        # Without baseline (DEV-179), which would report everything.
        self.cc.BASELINE = "false"
        self.assertIsNone(self.cc.load_packages())
        self.assertEqual(self.run_main()[:2], (0, 0))
        self.assertEqual(self.cc.load_packages(), {lock(): [["PyPI", "requests", "2.19.0"]]})

    def test_check_off_reports_nothing_extra(self):
        self.cc.NEW_DEPENDENCY_CHECK = False
        self.cc.save_packages({lock(): [["PyPI", "requests", "2.18.0"]]})
        self.assertEqual(self.run_main()[:2], (0, 0))
        # The snapshot is still kept up to date.
        self.assertEqual(self.cc.load_packages(), {lock(): [["PyPI", "requests", "2.19.0"]]})

    def test_check_off_from_the_input(self):
        cc = load_git_swabbed(self, {**self.env, "NEW_DEPENDENCY_CHECK": "false"})
        self.assertFalse(cc.NEW_DEPENDENCY_CHECK)
        cc = load_git_swabbed(self, {**self.env, "NEW_DEPENDENCY_CHECK": ""})
        self.assertTrue(cc.NEW_DEPENDENCY_CHECK)

    def test_malformed_snapshot_does_not_stop_the_run(self):
        self.cc.save_packages({lock(): 5})
        code, count, out = self.run_main()
        self.assertEqual((code, count), (0, 0))
        self.assertIn("Could not compare with the last package snapshot", out)

    def test_delivered_advisory_is_not_repeated(self):
        self.cc.save_packages({lock(): [["PyPI", "requests", "2.18.0"]]})
        self.assertEqual(self.run_main(deliver=True)[:2], (0, 1))
        self.assertIn(f"{OLD_ADVISORY}|requests", self.cc.load_seen())
        self.assertEqual(self.cc.load_packages(), {lock(): [["PyPI", "requests", "2.19.0"]]})
        self.assertEqual(self.run_main(deliver=True)[:2], (0, 0))

    def test_failed_delivery_fails_the_run(self):
        # The run must fail so actions/cache keeps the previous snapshot and
        # the next run still sees the package as new.
        self.cc.save_packages({lock(): [["PyPI", "requests", "2.18.0"]]})
        self.assertEqual(self.run_main(deliver=False)[:2], (1, 1))
        self.assertEqual(self.cc.load_seen(), {})

    def test_no_channel_reports_the_old_advisory_once(self):
        self.cc.save_packages({lock(): [["PyPI", "requests", "2.18.0"]]})
        self.assertEqual(self.run_main()[:2], (0, 1))
        self.assertEqual(self.run_main()[:2], (0, 0))

class ScanImagesNewDependencyTest(GitSwabbedTestCase):
    # image.json: openssl 3.1.4-r0 with a 2026-12-09 advisory and a 2021 one.
    env = {"IMAGES": "alpine:3.19", "OSV_SCANNER": "osv-scanner", "LOOKBACK_DAYS": "7"}

    def scan(self, old, returncode=1):
        def run(cmd, **kwargs):
            shutil.copy(fixture("image.json"), cmd[cmd.index("--output-file") + 1])
            return subprocess.CompletedProcess(cmd, returncode, "", "")
        with mock.patch.object(self.cc.subprocess, "run", run), \
                contextlib.redirect_stdout(io.StringIO()):
            return self.cc.scan_images({}, {}, old)

    def test_new_image_package_with_an_old_advisory_is_reported(self):
        findings = self.scan({IMAGE: [["Alpine:v3.19", "openssl", "3.1.0-r0"]]})
        self.assertEqual(ids(findings), [OLD_IMAGE_ADVISORY, FRESH_IMAGE_ADVISORY])
        self.assertTrue(all(f["new_dependency"] for f in findings))
        self.assertTrue(all(f["lockfile"] == IMAGE for f in findings))

    def test_unchanged_image_package_only_reports_the_fresh_advisory(self):
        findings = self.scan({IMAGE: [["Alpine:v3.19", "openssl", "3.1.4-r0"]]})
        self.assertEqual(ids(findings), [FRESH_IMAGE_ADVISORY])
        self.assertIs(findings[0]["new_dependency"], False)

    def test_no_snapshot_only_reports_the_fresh_advisory(self):
        self.assertEqual(ids(self.scan(None)), [FRESH_IMAGE_ADVISORY])

    def test_new_tag_compares_with_the_old_tag_of_the_same_image(self):
        # Bumping a tag only makes the packages that changed new.
        same = self.scan({"image alpine:3.18": [["Alpine:v3.19", "openssl", "3.1.4-r0"]]})
        self.assertEqual(ids(same), [FRESH_IMAGE_ADVISORY])
        changed = self.scan({"image alpine:3.18": [["Alpine:v3.19", "openssl", "3.1.0-r0"]]})
        self.assertEqual(ids(changed), [OLD_IMAGE_ADVISORY, FRESH_IMAGE_ADVISORY])

    def test_old_entry_under_a_digest_counts_as_the_same_image(self):
        old = {"image alpine@sha256:abc": [["Alpine:v3.19", "openssl", "3.1.4-r0"]]}
        self.assertEqual(ids(self.scan(old)), [FRESH_IMAGE_ADVISORY])

    def test_another_image_does_not_count_as_the_same(self):
        old = {"image other/alpine:3.19": [["Alpine:v3.19", "openssl", "3.1.4-r0"]]}
        self.assertEqual(ids(self.scan(old)), [OLD_IMAGE_ADVISORY, FRESH_IMAGE_ADVISORY])

    def test_image_repository(self):
        for label, repository in [
            ("image alpine:3.19", "alpine"),
            ("image alpine", "alpine"),
            ("image ghcr.io:443/org/app:1.2", "ghcr.io:443/org/app"),
            ("image ghcr.io:443/org/app", "ghcr.io:443/org/app"),
            ("image org/app:1.2@sha256:abc", "org/app"),
        ]:
            with self.subTest(label=label):
                self.assertEqual(self.cc.image_repository(label), repository)

    def test_check_off_only_reports_the_fresh_advisory(self):
        self.cc.NEW_DEPENDENCY_CHECK = False
        findings = self.scan({IMAGE: [["Alpine:v3.19", "openssl", "3.1.0-r0"]]})
        self.assertEqual(ids(findings), [FRESH_IMAGE_ADVISORY])


if __name__ == "__main__":
    unittest.main()
