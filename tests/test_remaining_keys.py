"""Offline tests for remaining_keys(), the re-scan after a fix PR's update."""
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
# tests.test_remaining_keys), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, fixture

# alias_pair.json: golang.org/x/net with GHSA-pair-0000-0001, alias CVE-2026-99999.
PAIR_KEYS = {"GHSA-pair-0000-0001|golang.org/x/net", "CVE-2026-99999|golang.org/x/net"}


class RemainingKeysTest(GitSwabbedTestCase):
    env = {"OSV_SCANNER": "/usr/local/bin/osv-scanner"}

    def rescan(self, returncode, report=None, stderr="", raw=None):
        """Runs remaining_keys() with a fake scanner that writes report (a
        fixture name, a dict to dump, or None for no file), or the text raw,
        and exits with returncode. Returns (keys, printed output)."""
        self.calls = []

        def fake_run(cmd, **kwargs):
            self.calls.append(cmd)
            out = cmd[cmd.index("--output-file") + 1]
            if raw is not None:
                with open(out, "w") as f:
                    f.write(raw)
            elif isinstance(report, str):
                shutil.copy(fixture(report), out)
            elif report is not None:
                with open(out, "w") as f:
                    json.dump(report, f)
            return subprocess.CompletedProcess(cmd, returncode, stdout="", stderr=stderr)

        printed = io.StringIO()
        with mock.patch.object(self.cc.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(printed):
            keys = self.cc.remaining_keys()
        return keys, printed.getvalue()

    def test_exit_0_with_results_returns_the_keys(self):
        keys, printed = self.rescan(0, "alias_pair.json")
        self.assertEqual(keys, PAIR_KEYS)
        self.assertNotIn("::warning::", printed)
        self.assertEqual(self.calls[0][:3], ["/usr/local/bin/osv-scanner", "scan", "source"])
        self.assertIn("--output-file", self.calls[0])
        self.assertNotIn("--output", self.calls[0])

    def test_exit_0_with_empty_results_returns_no_keys(self):
        # A clean re-scan: everything was fixed.
        keys, printed = self.rescan(0, {"results": []})
        self.assertEqual(keys, set())
        self.assertNotIn("::warning::", printed)

    def test_exit_1_with_results_returns_the_keys(self):
        keys, printed = self.rescan(1, "alias_pair.json")
        self.assertEqual(keys, PAIR_KEYS)
        self.assertNotIn("::warning::", printed)

    def test_failed_scan_returns_none_and_warns(self):
        for code in (2, 127, 128, -9):
            with self.subTest(code=code):
                # Even a report that looks clean is not trusted.
                keys, printed = self.rescan(code, {"results": []},
                                            stderr="lots of output\nfailed to parse lockfile")
                self.assertIsNone(keys)
                self.assertIn("::warning::", printed)
                self.assertIn(f"exit {code}", printed)
                self.assertIn("failed to parse lockfile", printed)

    def test_failed_scan_warning_keeps_only_the_tail_of_stderr(self):
        keys, printed = self.rescan(2, None, stderr="HEAD-MARKER " + "x" * 1000 + " TAIL-MARKER")
        self.assertIsNone(keys)
        self.assertIn("TAIL-MARKER", printed)
        self.assertNotIn("HEAD-MARKER", printed)

    def test_failed_scan_stderr_cannot_start_a_workflow_command(self):
        stderr = "scan failed\n::error file=x::injected\r\n::add-mask::secret\n100% done"
        keys, printed = self.rescan(2, None, stderr=stderr)
        self.assertIsNone(keys)
        lines = printed.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("::warning::"))
        self.assertIn("%0A::error file=x::injected%0D%0A::add-mask::secret%0A100%25 done", lines[0])

    def test_null_results_returns_none(self):
        keys, printed = self.rescan(0, {"results": None})
        self.assertIsNone(keys)
        self.assertIn("::warning::", printed)

    def test_exit_0_without_a_results_key_returns_none(self):
        keys, printed = self.rescan(0, {"experimental_config": {}})
        self.assertIsNone(keys)
        self.assertIn("::warning::", printed)

    def test_exit_0_with_a_non_object_report_returns_none(self):
        for report in ([], "results", None):
            with self.subTest(report=report):
                keys, printed = self.rescan(0, raw=json.dumps(report))
                self.assertIsNone(keys)
                self.assertIn("::warning::", printed)

    def test_exit_0_with_invalid_json_returns_none(self):
        keys, printed = self.rescan(0, raw='{"results": [')
        self.assertIsNone(keys)
        self.assertIn("::warning::", printed)

    def test_exit_0_with_no_report_file_returns_none(self):
        keys, printed = self.rescan(0, None)
        self.assertIsNone(keys)
        self.assertIn("::warning::", printed)

    def test_stale_report_from_an_earlier_run_is_not_reused(self):
        with open(self.cc.SCAN_FILE + ".after.json", "w") as f:
            json.dump({"results": []}, f)
        keys, _ = self.rescan(0, None)
        self.assertIsNone(keys)

    def test_no_scanner_configured_returns_none_without_running(self):
        del os.environ["OSV_SCANNER"]
        with mock.patch.object(self.cc.subprocess, "run") as run:
            self.assertIsNone(self.cc.remaining_keys())
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
