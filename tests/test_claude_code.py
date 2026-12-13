"""Offline tests for how run_claude() installs and starts Claude Code."""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_claude_code), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase


def completed(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr=stderr)


class RunClaudeInstallTest(GitSwabbedTestCase):
    env = {"AI_API_KEY": "test-key"}

    def fake_run(self, install_returncode=0):
        def run(args, **kwargs):
            if args[0] == "npm":
                return completed(args, install_returncode, stderr="npm ERR! boom")
            return completed(args, stdout=json.dumps({"type": "result", "result": "triage text"}))
        return mock.MagicMock(side_effect=run)

    def test_version_constant_is_pinned(self):
        self.assertEqual(self.cc.CLAUDE_CODE_VERSION, "2.1.346")

    def test_installs_the_pinned_version_when_claude_is_missing(self):
        run = self.fake_run()
        with mock.patch.object(self.cc.shutil, "which", return_value=None), \
                mock.patch.object(self.cc.subprocess, "run", run):
            out = self.cc.run_claude("do it", "input", "Read", use="triage")

        self.assertEqual(out, "triage text")
        self.assertEqual(run.call_count, 2)
        install_cmd = run.call_args_list[0].args[0]
        self.assertEqual(
            install_cmd, ["npm", "install", "-g", "@anthropic-ai/claude-code@2.1.346"]
        )
        self.assertEqual(run.call_args_list[1].args[0][0], "claude")

    def test_install_command_follows_the_constant(self):
        run = self.fake_run()
        with mock.patch.object(self.cc, "CLAUDE_CODE_VERSION", "9.9.9"), \
                mock.patch.object(self.cc.shutil, "which", return_value=None), \
                mock.patch.object(self.cc.subprocess, "run", run):
            self.cc.run_claude("do it", "input", "Read", use="triage")

        self.assertEqual(
            run.call_args_list[0].args[0][-1], "@anthropic-ai/claude-code@9.9.9"
        )

    def test_skips_install_when_claude_is_on_path(self):
        run = self.fake_run()
        with mock.patch.object(self.cc.shutil, "which", return_value="/usr/bin/claude"), \
                mock.patch.object(self.cc.subprocess, "run", run):
            self.cc.run_claude("do it", "input", "Read", use="triage")

        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][0], "claude")

    def test_failed_install_raises_and_does_not_run_claude(self):
        run = self.fake_run(install_returncode=1)
        with mock.patch.object(self.cc.shutil, "which", return_value=None), \
                mock.patch.object(self.cc.subprocess, "run", run):
            with self.assertRaisesRegex(RuntimeError, "could not install Claude Code"):
                self.cc.run_claude("do it", "input", "Read", use="triage")

        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
