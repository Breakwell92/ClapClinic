"""Offline tests for upload-sarif: the SARIF file built from the scan, and
its upload to code scanning, which must never stop the run."""
import base64
import contextlib
import gzip
import io
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import load_git_swabbed

OLD = "GHSA-old0-2022-0001"    # HIGH, published 2022: outside any lookback
FRESH = "GHSA-fres-2026-0001"  # only a CVSS score
MAL = "MAL-2026-0001"          # malware
ODD = "GHSA-odd0-2022-0001"    # no severity at all
GONE = "GHSA-wdrn-2022-0001"   # withdrawn


def vuln(vid, **extra):
    return {"id": vid, "summary": f"Summary of {vid}", "details": f"Details of {vid}",
            "published": "2022-03-01T00:00:00Z", **extra}


def write_report(path, version="1.0.0"):
    lock = os.path.join(os.getcwd(), "package-lock.json")
    composer = os.path.join(os.getcwd(), "app", "composer.lock")
    report = {"results": [
        {"source": {"path": lock, "type": "lockfile"},
         "packages": [{
             "package": {"name": "left-pad", "version": version, "ecosystem": "npm"},
             "groups": [{"ids": [FRESH], "max_severity": "9.8"}],
             "vulnerabilities": [
                 vuln(OLD, aliases=["CVE-2022-0001"], database_specific={"severity": "HIGH"},
                      affected=[{"package": {"name": "left-pad"},
                                 "ranges": [{"events": [{"introduced": "0"}, {"fixed": "1.3.0"}]}]}]),
                 vuln(FRESH, published="2026-12-09T00:00:00Z"),
                 vuln(GONE, withdrawn="2022-04-01T00:00:00Z"),
             ]}, {
             "package": {"name": "evil-pkg", "version": "6.6.6", "ecosystem": "npm"},
             "vulnerabilities": [vuln(MAL)]}]},
        {"source": {"path": composer, "type": "lockfile"},
         "packages": [{
             "package": {"name": "acme/lib", "version": "2.0.0", "ecosystem": "Packagist"},
             "vulnerabilities": [vuln(ODD), vuln(OLD, database_specific={"severity": "HIGH"})]}]},
    ]}
    with open(path, "w") as f:
        json.dump(report, f)


class SarifTestCase(unittest.TestCase):
    env = {"UPLOAD_SARIF": "true", "GITHUB_REPOSITORY": "octo/demo",
           "GITHUB_REF": "refs/heads/main", "GITHUB_SERVER_URL": "https://github.com"}

    def setUp(self):
        self.load()

    def load(self, **settings):
        self.cc = load_git_swabbed(self, {**self.env, **settings})
        self.cc.SCAN_FILE = os.path.join(self.tmpdir, "osv-results.json")
        os.environ["GITHUB_OUTPUT"] = os.path.join(self.tmpdir, "github-output")
        self.cc.SARIF_POLL_SECONDS = 0

    def report(self):
        return self.cc.sarif_report(self.cc.current_advisories())

    def results(self):
        return {(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]): r
                for r in self.report()["runs"][0]["results"]}

    def upload(self, answers=None, head="c0ffee\n"):
        """Runs upload_sarif() with gh api and git stubbed. answers is the
        list of (ok, result) that gh api gives, in order. Returns the gh api
        calls as (args, payload) and what was printed."""
        answers = list(answers if answers is not None else
                       [(True, {"id": "up1"}), (True, {"processing_status": "complete"})])
        calls = []

        def gh_api(*args, payload=None):
            calls.append((args, payload))
            return answers.pop(0)

        git = mock.patch.object(self.cc, "git", lambda *a: subprocess.CompletedProcess(a, 0, head, ""))
        out = io.StringIO()
        with mock.patch.object(self.cc, "gh_api", gh_api), git, contextlib.redirect_stdout(out):
            self.cc.upload_sarif(head.strip())
        self.out = out.getvalue()
        return calls


class SarifReportTest(SarifTestCase):
    def setUp(self):
        super().setUp()
        write_report(self.cc.SCAN_FILE)

    def test_a_valid_sarif_2_1_0_log_for_git_swabbed(self):
        report = json.loads(json.dumps(self.report()))
        self.assertEqual(report["version"], "2.1.0")
        self.assertIn("sarif-2.1.0", report["$schema"])
        run = report["runs"][0]
        self.assertEqual(run["tool"]["driver"]["name"], "GitSwabbed")
        self.assertEqual(run["automationDetails"]["id"], "git-swabbed/")

    def test_every_current_advisory_once_per_lockfile_whatever_its_age(self):
        self.assertEqual(sorted(self.results()), sorted([
            (FRESH, "package-lock.json"), (MAL, "package-lock.json"), (OLD, "package-lock.json"),
            (ODD, "app/composer.lock"), (OLD, "app/composer.lock"),
        ]))
        rules = [r["id"] for r in self.report()["runs"][0]["tool"]["driver"]["rules"]]
        self.assertEqual(sorted(rules), sorted([FRESH, MAL, OLD, ODD]))

    def test_advisories_already_reported_are_still_uploaded(self):
        # The seen list keeps notifications from repeating; code scanning
        # closes any alert left out of an upload.
        os.makedirs(os.path.dirname(self.cc.SEEN_FILE), exist_ok=True)
        with open(self.cc.SEEN_FILE, "w") as f:
            json.dump({f"{OLD}|left-pad": "2026-12-09T00:00:00+00:00"}, f)
        self.assertIn((OLD, "package-lock.json"), self.results())

    def test_severity_sets_the_level_and_security_severity(self):
        rules = {r["id"]: r for r in self.report()["runs"][0]["tool"]["driver"]["rules"]}
        results = self.results()
        expect = {OLD: ("error", "8.0"), FRESH: ("error", "9.5"), MAL: ("error", "10.0"),
                  ODD: ("warning", None)}
        for vid, (level, score) in expect.items():
            with self.subTest(vid):
                lock = "app/composer.lock" if vid == ODD else "package-lock.json"
                self.assertEqual(results[(vid, lock)]["level"], level)
                self.assertEqual(rules[vid]["properties"].get("security-severity"), score)
        self.assertIn("malicious", rules[MAL]["properties"]["tags"])

    def test_result_names_the_package_fix_and_lockfile(self):
        result = self.results()[(OLD, "package-lock.json")]
        text = result["message"]["text"]
        for part in ["left-pad 1.0.0", "npm", OLD, "CVE-2022-0001", "Fixed in 1.3.0."]:
            self.assertIn(part, text)
        self.assertIn("No fixed version", self.results()[(FRESH, "package-lock.json")]["message"]["text"])
        self.assertIn("known malware", self.results()[(MAL, "package-lock.json")]["message"]["text"])
        location = result["locations"][0]["physicalLocation"]
        self.assertEqual(location["artifactLocation"]["uriBaseId"], "%SRCROOT%")
        self.assertEqual(location["region"]["startLine"], 1)
        rule = {r["id"]: r for r in self.report()["runs"][0]["tool"]["driver"]["rules"]}[OLD]
        self.assertEqual(rule["helpUri"], f"https://osv.dev/vulnerability/{OLD}")

    def test_two_packages_with_one_advisory_are_two_alerts(self):
        with open(self.cc.SCAN_FILE) as f:
            report = json.load(f)
        twin = json.loads(json.dumps(report["results"][0]["packages"][0]))
        twin["package"]["name"] = "right-pad"
        report["results"][0]["packages"].append(twin)
        with open(self.cc.SCAN_FILE, "w") as f:
            json.dump(report, f)
        olds = [r for r in self.report()["runs"][0]["results"]
                if r["ruleId"] == OLD and "package-lock.json" in json.dumps(r["locations"])]
        self.assertEqual(len(olds), 2)
        self.assertNotEqual(olds[0]["partialFingerprints"], olds[1]["partialFingerprints"])

    def test_rules_are_security_rules_named_by_advisory(self):
        for rule in self.report()["runs"][0]["tool"]["driver"]["rules"]:
            with self.subTest(rule["id"]):
                self.assertIn("security", rule["properties"]["tags"])
                self.assertEqual(rule["name"], rule["id"])

    def test_category_follows_the_scan_path(self):
        for path, category in [("", "git-swabbed/"), (".", "git-swabbed/"), ("./", "git-swabbed/"),
                               ("services/api", "git-swabbed/services/api/"),
                               ("./web/", "git-swabbed/web/")]:
            with self.subTest(path=path):
                os.environ["SCAN_PATH"] = path
                self.assertEqual(self.report()["runs"][0]["automationDetails"]["id"], category)

    def test_an_absolute_scan_path_is_taken_from_the_repo_root(self):
        root = os.path.realpath(self.tmpdir)
        for path, category in [(os.path.join(root, "app"), "git-swabbed/app/"),
                               (root, "git-swabbed/"),
                               (os.path.join(root, "app", ".."), "git-swabbed/")]:
            with self.subTest(path=path):
                os.environ["SCAN_PATH"] = path
                self.assertEqual(self.cc.sarif_category(root), category)

    def test_a_folder_starting_with_dots_is_inside_the_repo(self):
        os.makedirs(os.path.join(self.tmpdir, "..cache"))
        lockfile = os.path.join(self.tmpdir, "..cache", "package-lock.json")
        self.assertEqual(self.cc.sarif_uri(lockfile, self.tmpdir), "..cache/package-lock.json")
        self.assertIsNone(self.cc.sarif_uri(os.path.dirname(self.tmpdir), self.tmpdir))

    def test_paths_are_from_the_repo_root_and_outside_ones_are_left_out(self):
        root = os.path.dirname(self.tmpdir)  # the checkout is a folder inside the repo
        uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
                for r in self.cc.sarif_report(self.cc.current_advisories(), root)["runs"][0]["results"]}
        here = os.path.basename(self.tmpdir)
        self.assertEqual(uris, {f"{here}/package-lock.json", f"{here}/app/composer.lock"})
        inside = os.path.join(self.tmpdir, "app")  # repo root below the lockfiles
        results = self.cc.sarif_report(self.cc.current_advisories(), inside)["runs"][0]["results"]
        self.assertEqual({r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
                          for r in results}, {"composer.lock"})
        self.assertIsNone(self.cc.sarif_uri("", None))

    def test_fingerprint_stays_when_the_version_changes(self):
        before = self.results()[(OLD, "package-lock.json")]["partialFingerprints"]
        write_report(self.cc.SCAN_FILE, version="1.2.0")
        after = self.results()[(OLD, "package-lock.json")]["partialFingerprints"]
        self.assertEqual(before, after)
        other = self.results()[(OLD, "app/composer.lock")]["partialFingerprints"]
        self.assertNotEqual(before, other)

    def test_no_report_means_no_lockfiles_and_an_empty_upload(self):
        os.remove(self.cc.SCAN_FILE)
        self.assertEqual(self.cc.current_advisories(), [])
        self.assertEqual(self.report()["runs"][0]["results"], [])

    def test_unreadable_report_gives_none(self):
        with open(self.cc.SCAN_FILE, "w") as f:
            f.write("{not json")
        self.assertIsNone(self.cc.current_advisories())


class UploadTest(SarifTestCase):
    def setUp(self):
        super().setUp()
        write_report(self.cc.SCAN_FILE)

    def test_uploads_the_sarif_for_this_commit_and_ref(self):
        calls = self.upload()
        args, payload = calls[0]
        self.assertEqual(args, ("--method", "POST", "repos/octo/demo/code-scanning/sarifs"))
        self.assertEqual(payload["commit_sha"], "c0ffee")
        self.assertEqual(payload["ref"], "refs/heads/main")
        uploaded = json.loads(gzip.decompress(base64.b64decode(payload["sarif"])))
        self.assertEqual(uploaded, json.loads(json.dumps(self.report())))
        self.assertEqual(calls[1][0], ("repos/octo/demo/code-scanning/sarifs/up1",))
        self.assertIn("Code scanning: 5 advisories uploaded.", self.out)
        self.assertIn("https://github.com/octo/demo/security/code-scanning", self.out)

    def test_writes_the_sarif_file_and_output(self):
        self.upload()
        path = self.cc.SCAN_FILE + ".sarif"
        with open(path) as f:
            self.assertEqual(json.load(f)["version"], "2.1.0")
        with open(os.environ["GITHUB_OUTPUT"]) as f:
            self.assertIn(f"sarif-file={path}\n", f.read())

    def test_off_unless_asked(self):
        for value in ["", "false", "no"]:
            with self.subTest(value=repr(value)):
                self.load(UPLOAD_SARIF=value)
                write_report(self.cc.SCAN_FILE)
                self.assertEqual(self.upload(), [])

    def test_missing_code_security_warns(self):
        self.upload([(False, "HTTP 403: Advanced Security must be enabled for this repository "
                             "to use code scanning.")])
        self.assertIn("::warning::Code scanning is not available for this repo", self.out)
        self.assertIn("Code Security", self.out)

    def test_missing_permission_warns(self):
        for message in ["HTTP 403: Resource not accessible by integration (HTTP 403)",
                        "gh: Forbidden (HTTP 403)", "gh: Not Found (HTTP 404)"]:
            with self.subTest(message):
                self.upload([(False, message)])
                self.assertIn("::warning::The token cannot upload code scanning alerts.", self.out)
                self.assertIn("'security-events: write'", self.out)
                self.assertIn("security_events scope", self.out)

    def test_archived_repo_is_not_told_to_add_a_permission(self):
        self.upload([(False, "HTTP 403: Repository is archived (HTTP 403)")])
        self.assertIn("::warning::The repo is archived", self.out)
        self.assertNotIn("security-events", self.out)

    def test_multi_line_errors_stay_in_one_annotation(self):
        self.upload([(False, "HTTP 502: Bad gateway\n::error::not a real error")])
        warning = [line for line in self.out.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warning), 1)
        self.assertIn("%0A::error::not a real error", warning[0])
        self.assertNotIn("\n::error::", self.out)

    def test_other_failure_warns(self):
        self.upload([(False, "HTTP 502: Bad gateway")])
        self.assertIn("::warning::Could not upload code scanning alerts: HTTP 502", self.out)

    def test_lockfiles_outside_the_repo_get_a_notice(self):
        inside = os.path.join(self.tmpdir, "app")  # repo root below package-lock.json
        with mock.patch.object(self.cc, "gh_api", lambda *a, **k: (False, "HTTP 502")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.cc.upload_sarif("a" * 40, inside)
        self.assertRegex(out.getvalue(), r"::notice::\d+ advisories in lockfiles outside the repo")
        with mock.patch.object(self.cc, "gh_api", lambda *a, **k: (False, "HTTP 502")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.cc.upload_sarif("a" * 40, self.tmpdir)
        self.assertNotIn("outside the repo", out.getvalue())

    def test_multi_line_processing_errors_stay_in_one_annotation(self):
        self.upload([(True, {"id": "up1"}),
                     (True, {"processing_status": "failed", "errors": ["one\n::error::two"]})])
        self.assertIn("one%0A::error::two", self.out)
        self.assertNotIn("\n::error::", self.out)

    def test_multi_line_exceptions_stay_in_one_annotation(self):
        with mock.patch.object(self.cc, "sarif_report", side_effect=ValueError("one\n::error::two")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.cc.upload_sarif()
        self.assertIn("one%0A::error::two", out.getvalue())
        self.assertNotIn("\n::error::", out.getvalue())

    def test_processing_failure_warns_with_github_errors(self):
        self.upload([(True, {"id": "up1"}),
                     (True, {"processing_status": "failed", "errors": ["bad location"]})])
        self.assertIn("::warning::GitHub could not process the code scanning upload: bad location",
                      self.out)

    def test_still_processing_is_not_an_error(self):
        pending = (True, {"processing_status": "pending"})
        calls = self.upload([(True, {"id": "up1"})] + [pending] * self.cc.SARIF_POLLS)
        self.assertEqual(len(calls), 1 + self.cc.SARIF_POLLS)
        self.assertIn("GitHub is still processing it", self.out)
        self.assertNotIn("::warning::", self.out)

    def test_unreadable_report_uploads_nothing(self):
        # An empty upload would close every open alert.
        with open(self.cc.SCAN_FILE, "w") as f:
            f.write("{not json")
        self.assertEqual(self.upload(), [])
        self.assertIn("::warning::The scan report could not be read", self.out)

    def test_no_lockfiles_uploads_an_empty_run_so_alerts_close(self):
        os.remove(self.cc.SCAN_FILE)
        calls = self.upload()
        uploaded = json.loads(gzip.decompress(base64.b64decode(calls[0][1]["sarif"])))
        self.assertEqual(uploaded["runs"][0]["results"], [])

    def test_another_repo_is_skipped(self):
        self.load(WATCH_REPOSITORY="octo/other")
        write_report(self.cc.SCAN_FILE)
        self.assertEqual(self.upload(), [])
        self.assertIn("::notice::upload-sarif uploads only to the repo the workflow runs in", self.out)

    def test_same_repo_named_explicitly_is_uploaded(self):
        self.load(WATCH_REPOSITORY="Octo/Demo")
        write_report(self.cc.SCAN_FILE)
        self.assertEqual(len(self.upload()), 2)

    def test_pull_request_from_a_fork_is_skipped(self):
        event = os.path.join(self.tmpdir, "event.json")
        with open(event, "w") as f:
            json.dump({"pull_request": {"head": {"repo": {"full_name": "someone/demo"}}}}, f)
        self.load(GITHUB_EVENT_PATH=event)
        write_report(self.cc.SCAN_FILE)
        self.assertEqual(self.upload(), [])
        self.assertIn("::notice::This pull request comes from a fork", self.out)

    def test_pull_request_from_the_same_repo_is_uploaded(self):
        event = os.path.join(self.tmpdir, "event.json")
        with open(event, "w") as f:
            json.dump({"pull_request": {"head": {"repo": {"full_name": "octo/demo"}}}}, f)
        self.load(GITHUB_EVENT_PATH=event)
        write_report(self.cc.SCAN_FILE)
        self.assertEqual(len(self.upload()), 2)

    def test_images_are_named_as_not_uploaded(self):
        self.load(IMAGES="ghcr.io/octo/app:1")
        write_report(self.cc.SCAN_FILE)
        self.upload()
        self.assertIn("::notice::Advisories in container images are not uploaded", self.out)

    def test_no_commit_warns_and_uploads_nothing(self):
        self.assertEqual(self.upload(head=""), [])
        self.assertIn("::warning::Could not find the commit and ref", self.out)
        self.load(GITHUB_REF="")
        write_report(self.cc.SCAN_FILE)
        self.assertEqual(self.upload(), [])
        calls = []
        git = mock.patch.object(self.cc, "git",
                                lambda *a: subprocess.CompletedProcess(a, 128, "", "not a repo"))
        out = io.StringIO()
        with mock.patch.object(self.cc, "gh_api", lambda *a, **k: calls.append(a)), git, \
                contextlib.redirect_stdout(out):
            self.cc.upload_sarif()
        self.assertEqual(calls, [])
        self.assertIn("::warning::Could not find the commit and ref", out.getvalue())

    def test_an_unexpected_error_only_warns(self):
        out = io.StringIO()
        with mock.patch.object(self.cc, "sarif_report", side_effect=KeyError("boom")), \
                contextlib.redirect_stdout(out):
            self.cc.upload_sarif()
        self.assertIn("::warning::Could not upload code scanning alerts: 'boom'", out.getvalue())


class RunTest(SarifTestCase):
    def test_upload_runs_after_main_and_never_changes_its_result(self):
        order = []
        for code in (0, 1):
            with self.subTest(code=code):
                with mock.patch.object(self.cc, "main", lambda: order.append("main") or code), \
                        mock.patch.object(self.cc, "upload_sarif",
                                          lambda sha, root: order.append("upload")), \
                        mock.patch.object(self.cc, "head_commit", lambda: "sha"), \
                        mock.patch.object(self.cc, "repo_root", lambda: None):
                    self.assertEqual(self.cc.run(), code)
        self.assertEqual(order, ["main", "upload"] * 2)

    def test_the_scanned_commit_is_read_before_main_checks_out_a_fix_branch(self):
        head = ["scanned"]
        uploaded = []
        with mock.patch.object(self.cc, "head_commit", lambda: head[0]), \
                mock.patch.object(self.cc, "repo_root", lambda: "/repo"), \
                mock.patch.object(self.cc, "main", lambda: head.__setitem__(0, "fix-branch") or 0), \
                mock.patch.object(self.cc, "upload_sarif", lambda sha, root: uploaded.append((sha, root))):
            self.cc.run()
        self.assertEqual(uploaded, [("scanned", "/repo")])

    def test_head_commit_and_repo_root_come_from_git(self):
        answers = {("rev-parse", "HEAD"): (0, "abc\n"), ("rev-parse", "--show-toplevel"): (0, "/r\n")}
        fake = lambda *a: subprocess.CompletedProcess(a, *answers[a], "")
        with mock.patch.object(self.cc, "git", fake):
            self.assertEqual((self.cc.head_commit(), self.cc.repo_root()), ("abc", "/r"))
        with mock.patch.object(self.cc, "git", lambda *a: subprocess.CompletedProcess(a, 128, "", "x")):
            self.assertEqual((self.cc.head_commit(), self.cc.repo_root()), ("", None))

    def test_gh_api_targets_this_server_and_sends_the_payload_on_stdin(self):
        self.load(GITHUB_SERVER_URL="https://ghe.example.com")
        seen = {}

        def fake_run(cmd, input=None, **kw):
            seen["cmd"], seen["input"] = cmd, input
            return subprocess.CompletedProcess(cmd, 0, '{"id": "x"}', "")

        with mock.patch.object(self.cc.subprocess, "run", fake_run):
            ok, answer = self.cc.gh_api("--method", "POST", "repos/o/r/code-scanning/sarifs",
                                        payload={"a": 1})
        self.assertEqual((ok, answer), (True, {"id": "x"}))
        self.assertEqual(seen["cmd"], ["gh", "api", "--hostname", "ghe.example.com", "--method", "POST",
                                       "repos/o/r/code-scanning/sarifs", "--input", "-"])
        self.assertEqual(json.loads(seen["input"]), {"a": 1})

    def test_gh_api_failure_gives_the_message(self):
        def fake_run(cmd, input=None, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 403: nope\n")

        with mock.patch.object(self.cc.subprocess, "run", fake_run):
            self.assertEqual(self.cc.gh_api("x"), (False, "HTTP 403: nope"))


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def input_defaults():
    """Each input in action.yml and its default, as written."""
    with open(os.path.join(ROOT, "action.yml")) as f:
        inputs = f.read().split("\ninputs:\n", 1)[1].split("\noutputs:\n", 1)[0]
    defaults = {}
    for block in re.split(r"\n(?=  [a-z0-9-]+:\n)", "\n" + inputs):
        name = re.match(r"\n?  ([a-z0-9-]+):\n", block)
        if name:
            default = re.search(r"^    default: (.*)$", block, re.M)
            defaults[name.group(1)] = default.group(1) if default else None
    return defaults


class SettingTest(unittest.TestCase):
    def test_upload_sarif_can_come_from_the_config_file(self):
        cc = load_git_swabbed(self)
        self.assertIn("upload-sarif", cc.FILE_SETTINGS)
        self.assertNotIn("upload-sarif", cc.INPUT_ONLY)

    def test_the_config_file_turns_it_on_when_the_input_is_left_out(self):
        # The action passes an input left out as its default, which then
        # beats the file unless it is empty.
        load_git_swabbed(self)  # for self.tmpdir
        path = os.path.join(self.tmpdir, "c.json")
        with open(path, "w") as f:
            json.dump({"upload-sarif": True}, f)
        cc = load_git_swabbed(self, {"UPLOAD_SARIF": input_defaults()["upload-sarif"].strip('"'),
                                     "CONFIG_FILE": path})
        self.assertEqual(cc.env("UPLOAD_SARIF"), "true")

    def test_settings_the_file_can_give_default_to_empty_inputs(self):
        cc = load_git_swabbed(self)
        defaults = input_defaults()
        found = [name for name in cc.FILE_SETTINGS if name in defaults]
        self.assertGreater(len(found), 20)
        for name in found:
            with self.subTest(name):
                self.assertEqual(defaults[name], '""')

    def test_action_passes_the_input_and_gives_the_output(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "action.yml")) as f:
            action = f.read()
        self.assertIn("  upload-sarif:\n", action)
        self.assertIn("        UPLOAD_SARIF: ${{ inputs.upload-sarif }}\n", action)
        watch = action.split("id: watch\n", 1)[1].split("\n    - name:", 1)[0]
        self.assertIn("        GH_ENTERPRISE_TOKEN: ${{ inputs.github-token }}\n", watch)
        self.assertIn("value: ${{ steps.watch.outputs.sarif-file }}", action)
        with open(os.path.join(root, "git_swabbed.py")) as f:
            self.assertIn("sys.exit(run())", f.read())


if __name__ == "__main__":
    unittest.main()
