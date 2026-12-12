"""Offline tests for the osv-scanner install step in action.yml: the version
pin, the checksum check, and the --output-file flag.

The step's script is taken from action.yml and run with bash, with a fake
curl that serves files from a temporary folder instead of GitHub."""
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTION = os.path.join(REPO_ROOT, "action.yml")
BINARY = "osv-scanner_linux_amd64"
BASH = shutil.which("bash")

FAKE_CURL = """#!/bin/sh
# Writes the file named by the URL's last part, from $FAKE_RELEASE, to -o.
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
echo "$url" >> "$FAKE_RELEASE/requests.log"
src="$FAKE_RELEASE/$(basename "$url")"
[ -f "$src" ] || exit 22
cp "$src" "$out"
"""


def step_script(step_name):
    """Returns the run: script of the named step in action.yml."""
    with open(ACTION) as f:
        lines = f.read().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {step_name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    script = []
    for line in lines[run + 1:]:
        if line.strip() and not line.startswith(" " * 8):
            break
        script.append(line[8:])
    return "\n".join(script) + "\n"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class InstallStepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="clap-clinic-install-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.release = os.path.join(self.tmp, "release")
        self.runner_temp = os.path.join(self.tmp, "runner")
        bin_dir = os.path.join(self.tmp, "bin")
        for d in (self.release, self.runner_temp, bin_dir):
            os.makedirs(d)
        curl = os.path.join(bin_dir, "curl")
        with open(curl, "w") as f:
            f.write(FAKE_CURL)
        os.chmod(curl, os.stat(curl).st_mode | stat.S_IEXEC)
        self.path = bin_dir + os.pathsep + os.environ["PATH"]

    def publish(self, binary=b"fake osv-scanner binary\n", sums=None):
        """Puts a binary and its SHA256SUMS in the fake release."""
        with open(os.path.join(self.release, BINARY), "wb") as f:
            f.write(binary)
        if sums is None:
            sums = (f"{'0' * 64}  osv-scanner_darwin_arm64\n"
                    f"{sha256(binary)}  {BINARY}\n")
        with open(os.path.join(self.release, "osv-scanner_SHA256SUMS"), "w") as f:
            f.write(sums)

    def install(self, version="v2.7.1", path=None):
        env = {
            "PATH": path or self.path, "HOME": self.tmp, "OSV_VERSION": version,
            "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "RUNNER_TEMP": self.runner_temp,
            "FAKE_RELEASE": self.release,
        }
        # GitHub runs `shell: bash` steps as bash -e -o pipefail.
        return subprocess.run(
            [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c",
             step_script("Install osv-scanner")],
            env=env, capture_output=True, text=True,
        )

    def requests(self):
        with open(os.path.join(self.release, "requests.log")) as f:
            return f.read().split()

    @property
    def installed(self):
        return os.path.join(self.runner_temp, "osv-scanner")

    def test_matching_checksum_installs_the_binary(self):
        self.publish()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(self.installed, "rb") as f:
            self.assertEqual(f.read(), b"fake osv-scanner binary\n")
        self.assertTrue(os.access(self.installed, os.X_OK))
        base = "https://github.com/google/osv-scanner/releases/download/v2.7.1"
        self.assertEqual(self.requests(), [f"{base}/{BINARY}", f"{base}/osv-scanner_SHA256SUMS"])
        # The download folder is cleaned up.
        self.assertEqual(os.listdir(self.runner_temp), ["osv-scanner"])

    def test_corrupted_download_fails_and_installs_nothing(self):
        self.publish(sums=f"{sha256(b'the real binary')}  {BINARY}\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::osv-scanner checksum mismatch", result.stdout)
        self.assertFalse(os.path.exists(self.installed))
        # The rejected download is not left behind either.
        self.assertEqual(os.listdir(self.runner_temp), [])

    def test_failed_check_removes_a_binary_from_an_earlier_run(self):
        with open(self.installed, "w") as f:
            f.write("old binary")
        self.publish(sums=f"{sha256(b'the real binary')}  {BINARY}\n")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(os.path.exists(self.installed))

    def test_shasum_is_used_where_sha256sum_is_missing(self):
        # macOS runners have shasum but may lack sha256sum. Run with a PATH
        # holding only the tools the script needs, without sha256sum.
        tools = ["awk", "mkdir", "rm", "mv", "chmod", "cp", "basename", "shasum", "perl"]
        found = {t: shutil.which(t) for t in tools}
        if not found["shasum"]:
            self.skipTest("shasum is not installed")
        only = os.path.join(self.tmp, "only")
        os.makedirs(only)
        for tool, where in found.items():
            if where:
                os.symlink(where, os.path.join(only, tool))
        os.symlink(os.path.join(self.tmp, "bin", "curl"), os.path.join(only, "curl"))
        self.publish()
        result = self.install(path=only)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(os.path.exists(self.installed))
        self.publish(sums=f"{sha256(b'the real binary')}  {BINARY}\n")
        self.assertNotEqual(self.install(path=only).returncode, 0)

    def test_binary_missing_from_the_checksums_fails(self):
        self.publish(sums=f"{'0' * 64}  osv-scanner_darwin_arm64\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"::error::{BINARY} is not listed", result.stdout)
        self.assertFalse(os.path.exists(self.installed))

    def test_similar_name_does_not_count_as_listed(self):
        binary = b"fake osv-scanner binary\n"
        self.publish(binary, sums=f"{sha256(binary)}  {BINARY}.sig\n")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(os.path.exists(self.installed))

    def test_binary_mode_checksum_line_is_accepted(self):
        binary = b"fake osv-scanner binary\n"
        self.publish(binary, sums=f"{sha256(binary)} *{BINARY}\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_checksum_file_fails(self):
        self.publish()
        os.remove(os.path.join(self.release, "osv-scanner_SHA256SUMS"))
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(os.path.exists(self.installed))

    def test_latest_is_verified_against_the_latest_release(self):
        self.publish()
        result = self.install("latest")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        base = "https://github.com/google/osv-scanner/releases/latest/download"
        self.assertEqual(self.requests(), [f"{base}/{BINARY}", f"{base}/osv-scanner_SHA256SUMS"])


class ActionFileTest(unittest.TestCase):
    def setUp(self):
        with open(ACTION) as f:
            self.text = f.read()

    def test_default_version_is_pinned(self):
        start = self.text.index("  osv-scanner-version:")
        block = self.text[start:self.text.index("\n\n", start)]
        self.assertIn("default: v2.7.1", block)

    def test_scan_step_uses_output_file(self):
        script = step_script("Match known advisories against this repo's lockfiles")
        self.assertIn('--output-file "$RUNNER_TEMP/osv-results.json"', script)
        self.assertNotIn("--output ", script)


if __name__ == "__main__":
    unittest.main()
