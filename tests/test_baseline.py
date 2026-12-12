"""Offline tests for the baseline: the first run (no package snapshot)
reports every current advisory whatever its age, once."""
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
# tests.test_baseline), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import FIXED_NOW, GitSwabbedTestCase, fixture, load_git_swabbed, write_config

OLD = "GHSA-old0-2022-0001"       # published 2022, far outside the lookback
FRESH = "GHSA-fres-2026-0001"     # published yesterday
UNDATED = "GHSA-nodt-0000-0001"   # no publish date
WITHDRAWN = "GHSA-wdrn-2022-0001"  # withdrawn
ALL_CURRENT = sorted([OLD, FRESH, UNDATED])


def stamp(days_old):
    return (FIXED_NOW - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_report(path):
    vulns = [
        {"id": OLD, "summary": "Old advisory", "published": "2022-03-01T00:00:00Z"},
        {"id": FRESH, "summary": "Fresh advisory", "published": stamp(1)},
        {"id": UNDATED, "summary": "Advisory with no publish date"},
        {"id": WITHDRAWN, "summary": "Withdrawn advisory",
         "published": "2022-03-01T00:00:00Z", "withdrawn": "2022-04-01T00:00:00Z"},
    ]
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


class BaselineTestCase(GitSwabbedTestCase):
    env = {"LOOKBACK_DAYS": "7", "EXPLOIT_SIGNALS": "false",
           "WEBHOOK_URL": "https://example.invalid/hook"}

    def setUp(self):
        super().setUp()
        # Each load starts in a new temporary directory, so the state that
        # carries between runs lives in one that lasts the whole test.
        self.state = tempfile.mkdtemp(prefix="git-swabbed-baseline-")
        self.addCleanup(shutil.rmtree, self.state, ignore_errors=True)
        write_report(os.path.join(self.state, "osv-results.json"))
        self.reload()

    def reload(self, **settings):
        """Loads the module again, as a new run would, with extra settings."""
        self.cc = load_git_swabbed(self, {
            **self.env,
            "SCAN_FILE": os.path.join(self.state, "osv-results.json"),
            "SEEN_FILE": os.path.join(self.state, "seen.json"),
            **settings,
        })

    def run_main(self):
        """Runs main() once and returns (exit code, reported ids, title, the
        webhook payload or None). Only the webhook is configured, and its
        post is captured, so nothing leaves the test."""
        sent = []
        output = os.path.join(self.tmpdir, "github-output")
        if os.path.exists(output):
            os.remove(output)
        os.environ["GITHUB_OUTPUT"] = output
        blocked = mock.patch.object(
            self.cc.urllib.request, "urlopen", side_effect=AssertionError("network used")
        )
        capture = mock.patch.object(
            self.cc, "post_json", lambda url, data, headers=None: sent.append(data)
        )
        out = io.StringIO()
        with blocked, capture, contextlib.redirect_stdout(out):
            code = self.cc.main()
        self.stdout = out.getvalue()
        payload = json.loads(json.dumps(sent[0])) if sent else None
        reported = sorted(f["id"] for f in payload["findings"]) if payload else []
        return code, reported, payload["title"] if payload else None, payload

    def snapshot_exists(self):
        return os.path.exists(self.cc.PACKAGES_FILE)


class FirstRunTest(BaselineTestCase):
    def test_first_run_reports_every_current_advisory(self):
        self.assertFalse(self.snapshot_exists())
        code, reported, title, payload = self.run_main()
        self.assertEqual(code, 0)
        # The 2022 and undated advisories are reported; withdrawn ones are not.
        self.assertEqual(reported, ALL_CURRENT)
        self.assertEqual(
            title, "GitSwabbed: first scan, 3 existing advisories affecting this repo"
        )
        self.assertTrue(all(f["baseline"] is True for f in payload["findings"]))
        self.assertTrue(self.snapshot_exists())

    def test_second_run_reports_nothing(self):
        self.run_main()
        self.reload()
        self.assertEqual(self.run_main()[:2], (0, []))

    def test_seen_advisories_are_left_out(self):
        self.cc.save_seen({f"{OLD}|left-pad": FIXED_NOW.isoformat()})
        self.reload()
        self.assertEqual(self.run_main()[1], sorted([FRESH, UNDATED]))

    def test_failed_delivery_fails_the_run_and_marks_nothing_seen(self):
        # The run fails, so actions/cache keeps nothing and the next run is
        # a first run again. Nothing is marked seen either.
        def fail(url, data, headers=None):
            raise RuntimeError("webhook down")
        with mock.patch.object(self.cc, "post_json", fail), \
                contextlib.redirect_stdout(io.StringIO()):
            os.environ["GITHUB_OUTPUT"] = os.path.join(self.tmpdir, "github-output")
            self.assertEqual(self.cc.main(), 1)
        self.assertEqual(self.cc.load_seen(), {})

    def test_unreadable_snapshot_is_not_a_first_run(self):
        os.makedirs(os.path.dirname(self.cc.PACKAGES_FILE), exist_ok=True)
        with open(self.cc.PACKAGES_FILE, "w") as f:
            f.write("not json")
        self.reload()
        code, reported, title, _ = self.run_main()
        self.assertEqual(reported, [FRESH])
        self.assertEqual(title, "GitSwabbed: 1 new advisory affecting this repo")

    def test_normal_run_findings_are_not_flagged(self):
        self.run_main()
        self.cc.save_seen({})
        self.reload()
        _, reported, _, payload = self.run_main()
        self.assertEqual(reported, [FRESH])
        self.assertIs(payload["findings"][0]["baseline"], False)


class BaselineSettingTest(BaselineTestCase):
    def test_false_with_no_snapshot_reports_nothing_old_and_saves_one(self):
        self.reload(BASELINE="false")
        code, reported, title, _ = self.run_main()
        # Only the advisory inside the normal lookback.
        self.assertEqual(reported, [FRESH])
        self.assertEqual(title, "GitSwabbed: 1 new advisory affecting this repo")
        self.assertTrue(self.snapshot_exists())

    def test_false_with_no_snapshot_and_nothing_fresh_reports_nothing(self):
        self.reload(BASELINE="false")
        self.cc.save_seen({f"{FRESH}|left-pad": FIXED_NOW.isoformat()})
        self.assertEqual(self.run_main()[:2], (0, []))
        self.assertTrue(self.snapshot_exists())

    def test_true_with_a_snapshot_reports_everything_not_seen(self):
        self.reload(BASELINE="false")
        self.run_main()  # saves the snapshot and marks FRESH as seen
        self.assertTrue(self.snapshot_exists())
        self.reload(BASELINE="true")
        code, reported, title, payload = self.run_main()
        self.assertEqual(reported, sorted([OLD, UNDATED]))
        self.assertEqual(
            title, "GitSwabbed: baseline scan, 2 existing advisories affecting this repo"
        )
        self.assertTrue(all(f["baseline"] is True for f in payload["findings"]))

    def test_auto_with_a_snapshot_is_a_normal_run(self):
        self.reload(BASELINE="false")
        self.run_main()
        self.cc.save_seen({})
        self.reload(BASELINE="auto")
        self.assertEqual(self.run_main()[1], [FRESH])

    def test_values_are_case_insensitive(self):
        self.reload(BASELINE=" TRUE ")
        self.assertEqual(self.cc.BASELINE, "true")
        self.assertEqual(self.cc.CONFIG_ERRORS, [])

    def test_empty_means_auto(self):
        self.reload(BASELINE="")
        self.assertEqual(self.cc.BASELINE, "auto")

    def test_bad_value_is_a_config_error_and_falls_back_to_auto(self):
        self.reload(BASELINE="always")
        self.assertEqual(self.cc.BASELINE, "auto")
        self.assertEqual(len(self.cc.CONFIG_ERRORS), 1)
        self.assertIn("baseline must be 'auto', 'true' or 'false'", self.cc.CONFIG_ERRORS[0])

    def test_setting_can_come_from_the_config_file(self):
        config = write_config(os.path.join(self.state, "git-swabbed.yml"),
                              {"scanning": {"baseline": False}})
        with contextlib.redirect_stdout(io.StringIO()):
            self.reload(CONFIG_FILE=config)
        self.assertEqual(self.cc.BASELINE, "false")
        self.assertEqual(self.cc.CONFIG_ERRORS, [])


class FailOnFindingsTest(BaselineTestCase):
    def outcome(self, seen=(), **settings):
        self.reload(FAIL_ON_FINDINGS="true", **settings)
        self.cc.save_seen({f"{key}|left-pad": FIXED_NOW.isoformat() for key in seen})
        self.reload(FAIL_ON_FINDINGS="true", **settings)
        code, reported, _, _ = self.run_main()
        return code, reported

    def errors(self):
        return [l for l in self.stdout.splitlines() if l.startswith("::error::")]

    def test_old_advisories_on_a_first_run_do_not_fail_the_job(self):
        # Failing would stop actions/cache saving the snapshot, so every run
        # would be a first run reporting them all again.
        code, reported = self.outcome(seen=[FRESH])
        self.assertEqual(reported, sorted([OLD, UNDATED]))
        self.assertEqual(code, 0)
        self.assertTrue(self.snapshot_exists())
        self.assertEqual(self.errors(), [])

    def test_a_fresh_advisory_on_a_first_run_still_fails_the_job(self):
        code, reported = self.outcome()
        self.assertIn(FRESH, reported)
        self.assertEqual(code, 1)
        # Only the fresh advisory fails the job; the old baseline ones do not
        # count, but the whole report repeats.
        self.assertEqual(self.errors(), [
            "::error::fail-on-findings is on and 1 of the 3 advisories reported is "
            "recent, malware or in a new dependency, so the job fails. A failed job does "
            "not save the list of reported advisories, so the next run reports them again."])

    def test_normal_run_still_fails(self):
        code, reported = self.outcome(BASELINE="false")
        self.assertEqual((code, reported), (1, [FRESH]))
        self.assertEqual(self.errors(), [
            "::error::fail-on-findings is on and 1 advisory was reported, so the job "
            "fails. A failed job does not save the list of reported advisories, so the "
            "next run reports it again."])

    def test_the_count_is_plural_when_several_fail_the_job(self):
        code, reported = self.outcome(seen=[UNDATED], BASELINE="true", LOOKBACK_DAYS="36500")
        self.assertEqual((code, reported), (1, sorted([OLD, FRESH])))
        self.assertEqual(len(self.errors()), 1)
        self.assertIn("is on and 2 advisories were reported, so the job fails.", self.errors()[0])
        self.assertIn("reports them again.", self.errors()[0])

    def test_with_no_channel_it_says_found_and_nothing_about_the_list(self):
        code, reported = self.outcome(BASELINE="false", WEBHOOK_URL="")
        self.assertEqual((code, reported), (1, []))  # nothing sent
        self.assertEqual(self.errors(), [
            "::error::fail-on-findings is on and 1 advisory was found, so the job fails."])

    def test_a_failed_channel_fails_the_job_without_this_message(self):
        self.reload(FAIL_ON_FINDINGS="true", BASELINE="false")
        os.environ["GITHUB_OUTPUT"] = os.path.join(self.tmpdir, "github-output")
        out = io.StringIO()
        blocked = mock.patch.object(
            self.cc.urllib.request, "urlopen", side_effect=AssertionError("network used"))
        with blocked, mock.patch.object(self.cc, "post_json", side_effect=RuntimeError("down")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(self.cc.main(), 1)
        errors = [l for l in out.getvalue().splitlines() if l.startswith("::error::")]
        self.assertEqual(errors, ["::error::webhook notification failed: down"])

    def test_no_message_when_the_setting_is_off(self):
        self.reload(BASELINE="false")
        code, reported, _, _ = self.run_main()
        self.assertEqual((code, reported), (0, [FRESH]))
        self.assertEqual(self.errors(), [])

    def test_malware_and_new_dependencies_count_on_a_baseline(self):
        base = {"baseline": True, "published": "2022-03-01", "malicious": False,
                "new_dependency": False}
        self.assertFalse(self.cc.reported_without_baseline(base))
        self.assertTrue(self.cc.reported_without_baseline({**base, "malicious": True}))
        self.assertTrue(self.cc.reported_without_baseline({**base, "new_dependency": True}))
        self.assertFalse(self.cc.reported_without_baseline({**base, "published": ""}))
        edge = (FIXED_NOW - timedelta(days=7)).date().isoformat()
        self.assertTrue(self.cc.reported_without_baseline({**base, "published": edge}))
        self.assertTrue(self.cc.reported_without_baseline({**base, "baseline": False}))


class AiTriageLimitTest(BaselineTestCase):
    def test_triage_gets_the_most_urgent_findings_and_says_so(self):
        self.reload(AI_PROVIDER="anthropic", AI_MODEL="model", AI_API_KEY="key")
        limit = self.cc.AI_FINDINGS_LIMIT
        findings = [{"key": f"K{n}", "id": f"GHSA-{n:04d}"} for n in range(limit + 3)]
        sent = []

        def post(url, data, headers=None):
            sent.append(data)
            return {"content": [{"type": "text", "text": "Triage."}]}

        with mock.patch.object(self.cc, "post_json", post):
            self.assertEqual(self.cc.ai_triage(findings), "Triage.")
        prompt = sent[0]["messages"][0]["content"]
        self.assertIn('"GHSA-0000"', prompt)
        self.assertIn(f'"GHSA-{limit - 1:04d}"', prompt)
        self.assertNotIn(f'"GHSA-{limit:04d}"', prompt)

    def test_main_notes_the_cut_in_the_triage(self):
        many = os.path.join(self.state, "many.json")
        vulns = [{"id": f"GHSA-many-{n:04d}", "summary": "Old", "published": "2022-03-01T00:00:00Z"}
                 for n in range(self.cc.AI_FINDINGS_LIMIT + 2)]
        with open(many, "w") as f:
            json.dump({"results": [{"source": {"path": "/github/workspace/package-lock.json"},
                                    "packages": [{"package": {"name": "left-pad", "version": "1.0.0",
                                                              "ecosystem": "npm"},
                                                  "vulnerabilities": vulns}]}]}, f)
        self.reload(SCAN_FILE=many, AI_PROVIDER="anthropic", AI_MODEL="model", AI_API_KEY="key")
        with mock.patch.object(self.cc, "ai_triage", return_value="Triage."):
            payload = self.run_main()[3]
        limit = self.cc.AI_FINDINGS_LIMIT
        self.assertIn(f"Triage.\n\n(AI triage covers the {limit} most urgent of {limit + 2} "
                      "advisories found.)", payload["text"])

    def test_no_note_at_exactly_the_limit(self):
        many = os.path.join(self.state, "exact.json")
        limit = self.cc.AI_FINDINGS_LIMIT
        vulns = [{"id": f"GHSA-exac-{n:04d}", "summary": "Old", "published": "2022-03-01T00:00:00Z"}
                 for n in range(limit)]
        with open(many, "w") as f:
            json.dump({"results": [{"source": {"path": "/github/workspace/package-lock.json"},
                                    "packages": [{"package": {"name": "left-pad", "version": "1.0.0",
                                                              "ecosystem": "npm"},
                                                  "vulnerabilities": vulns}]}]}, f)
        self.reload(SCAN_FILE=many)
        with mock.patch.object(self.cc, "ai_triage", return_value="Triage."):
            payload = self.run_main()[3]
        self.assertEqual(len(payload["findings"]), limit)
        self.assertNotIn("AI triage covers", payload["text"])

    def test_fresh_advisories_sort_before_old_debt(self):
        _, _, _, payload = self.run_main()
        self.assertEqual(payload["findings"][0]["id"], FRESH)


class MainImageBaselineTest(BaselineTestCase):
    def test_first_run_reports_old_image_advisories_too(self):
        self.reload(IMAGES="alpine:3.19", OSV_SCANNER="osv-scanner")

        def run(cmd, **kwargs):
            shutil.copy(fixture("image.json"), cmd[cmd.index("--output-file") + 1])
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with mock.patch.object(self.cc.subprocess, "run", run):
            reported = self.run_main()[1]
        self.assertIn("ALPINE-CVE-2021-22222", reported)
        self.assertIn(OLD, reported)


class BaselineTitleTest(GitSwabbedTestCase):
    env = {"GITHUB_REPOSITORY": "example/repo"}

    def test_one_advisory_is_singular(self):
        self.assertEqual(
            self.cc.notification_title([{"id": "A"}], "first"),
            "GitSwabbed: first scan, 1 existing advisory affecting example/repo",
        )

    def test_other_counts_still_follow(self):
        self.assertEqual(
            self.cc.notification_title([{"id": "A", "malicious": True}, {"id": "B"}], "first"),
            "GitSwabbed: first scan, 2 existing advisories affecting example/repo"
            " (1 malicious package)",
        )

    def test_normal_run_title_is_unchanged(self):
        self.assertEqual(
            self.cc.notification_title([{"id": "A"}]),
            "GitSwabbed: 1 new advisory affecting example/repo",
        )


class ImageBaselineTest(GitSwabbedTestCase):
    env = {"IMAGES": "alpine:3.19", "OSV_SCANNER": "osv-scanner", "LOOKBACK_DAYS": "7"}

    def test_image_advisories_of_any_age_are_reported_on_a_baseline(self):
        def run(cmd, **kwargs):
            shutil.copy(fixture("image.json"), cmd[cmd.index("--output-file") + 1])
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with mock.patch.object(self.cc.subprocess, "run", run), \
                contextlib.redirect_stdout(io.StringIO()):
            normal = self.cc.scan_images({}, {}, None)
            baseline = self.cc.scan_images({}, {}, None, baseline=True)
        self.assertEqual([f["id"] for f in normal], ["ALPINE-CVE-2026-11111"])
        self.assertEqual(sorted(f["id"] for f in baseline),
                         ["ALPINE-CVE-2021-22222", "ALPINE-CVE-2026-11111"])
        self.assertTrue(all(f["baseline"] for f in baseline))
        self.assertFalse(any(f["baseline"] for f in normal))


if __name__ == "__main__":
    unittest.main()
