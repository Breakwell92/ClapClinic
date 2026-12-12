"""Offline tests for the package snapshot and new-package detection."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_packages), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, fixture


def rel(path):
    # Snapshot sources are relative to the working directory, as lockfile
    # paths are in findings.
    return os.path.relpath(path)


class PackageSnapshotTest(GitSwabbedTestCase):
    def snapshot(self, name, label=None):
        return self.cc.package_snapshot(self.cc.read_report(fixture(name)), label)

    def test_snapshot_from_a_lockfile_report(self):
        self.assertEqual(
            self.snapshot("fresh.json"),
            {rel("/github/workspace/package-lock.json"): [["npm", "left-pad", "1.0.0"]]},
        )

    def test_snapshot_from_an_image_report_uses_the_label(self):
        self.assertEqual(
            self.snapshot("image.json", "image alpine:3.19"),
            {"image alpine:3.19": [["Alpine:v3.19", "openssl", "3.1.4-r0"]]},
        )

    def test_snapshot_lists_each_package_once_in_order(self):
        report = {"results": [{
            "source": {"path": "/w/package-lock.json"},
            "packages": [
                {"package": {"ecosystem": "npm", "name": "b", "version": "2.0.0"}},
                {"package": {"ecosystem": "npm", "name": "a", "version": "1.0.0"}},
                {"package": {"ecosystem": "npm", "name": "b", "version": "2.0.0"}},
            ],
        }]}
        self.assertEqual(
            self.cc.package_snapshot(report),
            {rel("/w/package-lock.json"): [["npm", "a", "1.0.0"], ["npm", "b", "2.0.0"]]},
        )

    def test_missing_fields_do_not_break_sorting(self):
        report = {"results": [{
            "source": {"path": "/w/package-lock.json"},
            "packages": [
                {"package": {"ecosystem": "npm", "name": "a", "version": None}},
                {"package": {"ecosystem": "npm", "name": "a", "version": "1.0.0"}},
            ],
        }]}
        self.assertEqual(
            self.cc.package_snapshot(report),
            {rel("/w/package-lock.json"): [["npm", "a", "1.0.0"], ["npm", "a", "?"]]},
        )

    def test_missing_report_gives_an_empty_snapshot(self):
        self.assertEqual(self.cc.package_snapshot(self.cc.read_report("nope.json")), {})


class NewPackagesTest(GitSwabbedTestCase):
    OLD = {
        "package-lock.json": [["npm", "left-pad", "1.0.0"], ["npm", "lodash", "1.2.0"]],
        "image alpine:3.19": [["Alpine:v3.19", "openssl", "3.1.4-r0"]],
    }

    def current(self, **changes):
        current = json.loads(json.dumps(self.OLD))
        current.update(changes)
        return current

    def test_unchanged_snapshot_has_nothing_new(self):
        self.assertEqual(self.cc.new_packages(self.OLD, self.current()), set())

    def test_added_package_is_new(self):
        current = self.current(**{"package-lock.json": self.OLD["package-lock.json"] + [
            ["npm", "express", "4.0.0"],
        ]})
        self.assertEqual(
            self.cc.new_packages(self.OLD, current),
            {("package-lock.json", "express", "4.0.0")},
        )

    def test_upgraded_version_is_new(self):
        current = self.current(**{"package-lock.json": [
            ["npm", "left-pad", "1.0.0"], ["npm", "lodash", "1.2.5"],
        ]})
        self.assertEqual(
            self.cc.new_packages(self.OLD, current),
            {("package-lock.json", "lodash", "1.2.5")},
        )

    def test_removed_package_is_not_reported(self):
        current = self.current(**{"package-lock.json": [["npm", "left-pad", "1.0.0"]]})
        self.assertEqual(self.cc.new_packages(self.OLD, current), set())

    def test_new_source_makes_all_its_packages_new(self):
        current = self.current(**{"requirements.txt": [["PyPI", "requests", "2.19.0"]]})
        self.assertEqual(
            self.cc.new_packages(self.OLD, current),
            {("requirements.txt", "requests", "2.19.0")},
        )

    def test_same_package_in_another_source_is_new(self):
        current = self.current(**{"web/package-lock.json": [["npm", "left-pad", "1.0.0"]]})
        self.assertEqual(
            self.cc.new_packages(self.OLD, current),
            {("web/package-lock.json", "left-pad", "1.0.0")},
        )

    def test_missing_snapshot_gives_none(self):
        self.assertIsNone(self.cc.new_packages(None, self.current()))

    def test_malformed_old_entries_are_ignored(self):
        old = {"package-lock.json": [
            ["npm", "left-pad"], "lodash", ["npm", ["left-pad"], "1.0.0"],
            ["npm", "lodash", "1.2.0"],
        ]}
        current = {"package-lock.json": [["npm", "left-pad", "1.0.0"], ["npm", "lodash", "1.2.0"]]}
        self.assertEqual(
            self.cc.new_packages(old, current),
            {("package-lock.json", "left-pad", "1.0.0")},
        )


class PackagesFileTest(GitSwabbedTestCase):
    def test_packages_file_sits_next_to_the_seen_list(self):
        self.assertEqual(self.cc.PACKAGES_FILE, os.path.join(".git-swabbed", "packages.json"))

    def test_no_file_loads_as_none(self):
        self.assertIsNone(self.cc.load_packages())

    def test_unreadable_file_loads_as_none(self):
        os.makedirs(".git-swabbed")
        for content in ("not json", "[1, 2]"):
            with open(self.cc.PACKAGES_FILE, "w") as f:
                f.write(content)
            self.assertIsNone(self.cc.load_packages())

    def test_save_then_load_round_trips(self):
        snapshot = {"package-lock.json": [["npm", "left-pad", "1.0.0"]]}
        self.cc.save_packages(snapshot)
        self.assertEqual(self.cc.load_packages(), snapshot)
        self.assertEqual(self.cc.new_packages(self.cc.load_packages(), snapshot), set())


class PackagesFileFollowsSeenFileTest(GitSwabbedTestCase):
    env = {"SEEN_FILE": "state/seen.json"}

    def test_packages_file_follows_a_custom_seen_file(self):
        self.assertEqual(self.cc.PACKAGES_FILE, os.path.join("state", "packages.json"))


class ScanImagesSnapshotTest(GitSwabbedTestCase):
    env = {"IMAGES": "alpine:3.19", "OSV_SCANNER": "osv-scanner"}

    def fake_run(self, returncode, write_report=True):
        def run(cmd, **kwargs):
            if write_report:
                shutil.copy(fixture("image.json"), cmd[cmd.index("--output-file") + 1])
            return subprocess.CompletedProcess(cmd, returncode, "", "pull failed")
        return run

    def scan(self, returncode, old, write_report=True):
        packages = {}
        run = self.fake_run(returncode, write_report)
        with mock.patch.object(self.cc.subprocess, "run", run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.cc.scan_images({}, packages, old)
        return packages

    def test_image_scan_writes_its_report_with_output_file(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with mock.patch.object(self.cc.subprocess, "run", run), \
                contextlib.redirect_stdout(io.StringIO()):
            self.cc.scan_images({}, {}, None)
        self.assertEqual(calls[0][:3], ["osv-scanner", "scan", "image"])
        self.assertIn("--output-file", calls[0])
        self.assertNotIn("--output", calls[0])
        self.assertEqual(calls[0][-1], "alpine:3.19")

    def test_scanned_image_is_added_to_the_snapshot(self):
        self.assertEqual(
            self.scan(1, None),
            {"image alpine:3.19": [["Alpine:v3.19", "openssl", "3.1.4-r0"]]},
        )

    def test_failed_image_scan_keeps_the_old_entry(self):
        # The fake scanner still writes a report, which must be ignored.
        old = {"image alpine:3.19": [["Alpine:v3.19", "openssl", "3.1.0-r0"]]}
        self.assertEqual(self.scan(2, old), old)

    def test_unreadable_image_report_keeps_the_old_entry(self):
        old = {"image alpine:3.19": [["Alpine:v3.19", "openssl", "3.1.0-r0"]]}
        self.assertEqual(self.scan(1, old, write_report=False), old)

    def test_failed_image_scan_without_an_old_entry_adds_nothing(self):
        self.assertEqual(self.scan(2, None), {})


class MainSavesSnapshotTest(GitSwabbedTestCase):
    # old.json only holds an advisory outside the lookback window, so the
    # run has no findings and no channels.
    env = {"SCAN_FILE": fixture("old.json"), "LOOKBACK_DAYS": "7"}

    def run_main(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.cc.main()

    def test_snapshot_is_saved_on_a_run_with_no_findings(self):
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(
            self.cc.load_packages(),
            {rel("/github/workspace/requirements.txt"): [["PyPI", "requests", "2.19.0"]]},
        )

    def test_snapshot_replaces_the_previous_one(self):
        self.cc.save_packages({"package-lock.json": [["npm", "left-pad", "1.0.0"]]})
        self.run_main()
        self.assertNotIn("package-lock.json", self.cc.load_packages())

    def test_unwritable_snapshot_does_not_stop_the_run(self):
        with open("blocker", "w") as f:
            f.write("a file, so no folder can be made here")
        self.cc.PACKAGES_FILE = os.path.join("blocker", "packages.json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.cc.main(), 0)
        self.assertIn("Could not save the package snapshot", out.getvalue())


class MainSavesSnapshotWithFindingsTest(GitSwabbedTestCase):
    # fresh.json holds an advisory inside the lookback window. No channel is
    # configured, and the network is blocked so nothing leaves the test.
    # baseline is off so the first run reports only the fresh advisory.
    env = {"SCAN_FILE": fixture("fresh.json"), "LOOKBACK_DAYS": "7", "EXPLOIT_SIGNALS": "false",
           "BASELINE": "false"}

    def test_snapshot_is_saved_on_a_run_with_findings(self):
        out = io.StringIO()
        blocked = mock.patch.object(
            self.cc.urllib.request, "urlopen", side_effect=AssertionError("network used")
        )
        with blocked, contextlib.redirect_stdout(out):
            self.assertEqual(self.cc.main(), 0)
        self.assertIn("1 new advisory", out.getvalue())
        self.assertEqual(
            self.cc.load_packages(),
            {rel("/github/workspace/package-lock.json"): [["npm", "left-pad", "1.0.0"]]},
        )


if __name__ == "__main__":
    unittest.main()
