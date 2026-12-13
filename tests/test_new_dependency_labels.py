"""Offline tests that findings reported because their package is new are
labelled as such in every output, and that other findings are not."""
import json
import os
import sys
import unittest
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_new_dependency_labels), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase


def finding(package, advisory, new_dependency):
    return {
        "key": f"{advisory}|{package}",
        "id": advisory,
        "package": package,
        "ecosystem": "npm",
        "installed_version": "1.0.0",
        "fixed_versions": ["1.0.1"],
        "severity": "HIGH",
        "malicious": False,
        "published": "2022-01-01",
        "lockfile": "package-lock.json",
        "summary": f"Summary of {advisory}",
        "details": "",
        "url": f"https://osv.dev/vulnerability/{advisory}",
        "new_dependency": new_dependency,
    }


class LabelTestCase(GitSwabbedTestCase):
    env = {"GITHUB_REPOSITORY": "example/repo"}

    def setUp(self):
        super().setUp()
        self.added = finding("left-pad", "GHSA-new1", True)
        self.normal = finding("lodash", "GHSA-old1", False)
        self.findings = [self.added, self.normal]

    def line_for(self, text, advisory):
        [line] = [l for l in text.splitlines() if advisory in l]
        return line


class PlainSummaryTest(LabelTestCase):
    def test_only_the_new_dependency_is_labelled(self):
        text = self.cc.plain_summary(self.findings)
        self.assertTrue(self.line_for(text, "GHSA-new1").endswith(
            " NEW DEPENDENCY. https://osv.dev/vulnerability/GHSA-new1"))
        self.assertNotIn("NEW DEPENDENCY", self.line_for(text, "GHSA-old1"))

    def test_finding_without_the_flag_is_not_labelled(self):
        del self.normal["new_dependency"]
        self.assertNotIn("NEW DEPENDENCY", self.cc.plain_summary([self.normal]))


class AgentPromptTest(LabelTestCase):
    def test_only_the_new_dependency_is_labelled(self):
        text = self.cc.agent_prompt(self.findings)
        self.assertIn("GHSA-new1, fixed in 1.0.1, newly added.", self.line_for(text, "GHSA-new1"))
        self.assertNotIn("newly added", self.line_for(text, "GHSA-old1"))


class TitleTest(LabelTestCase):
    def test_counts_the_new_dependencies(self):
        self.assertEqual(
            self.cc.notification_title(self.findings),
            "GitSwabbed: 2 new advisories affecting example/repo (1 in new dependencies)",
        )

    def test_no_new_dependencies_adds_nothing(self):
        self.assertEqual(
            self.cc.notification_title([self.normal]),
            "GitSwabbed: 1 new advisory affecting example/repo",
        )

    def test_comes_after_the_other_counts(self):
        self.added["malicious"] = True
        self.normal["known_exploited"] = True
        self.normal["new_dependency"] = True
        self.assertEqual(
            self.cc.notification_title(self.findings),
            "GitSwabbed: 2 new advisories affecting example/repo"
            " (1 malicious package) (1 actively exploited) (2 in new dependencies)",
        )


class WebhookTest(LabelTestCase):
    def payload(self, findings):
        sent = []
        with mock.patch.object(self.cc, "post_json", lambda url, data, headers: sent.append(data)):
            os.environ["WEBHOOK_URL"] = "https://example.invalid/hook"
            self.cc.notify_webhook("title", "body", {"findings": findings, "pr_url": ""})
        # The payload must survive a trip through JSON as the receiver sees it.
        return json.loads(json.dumps(sent[0]))

    def test_each_finding_says_whether_it_is_a_new_dependency(self):
        sent = self.payload(self.findings)["findings"]
        self.assertEqual(
            [(f["id"], f["new_dependency"]) for f in sent],
            [("GHSA-new1", True), ("GHSA-old1", False)],
        )
        self.assertNotIn("key", sent[0])

    def test_missing_flag_is_sent_as_false(self):
        del self.normal["new_dependency"]
        [sent] = self.payload([self.normal])["findings"]
        self.assertIs(sent["new_dependency"], False)


class GoogleSheetsTest(LabelTestCase):
    def rows(self, findings, sheet_is_empty=True):
        sent = []

        class Response:
            def __init__(self, data):
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(self.data).encode()

        existing = {} if sheet_is_empty else {"values": [["Date"]]}
        with mock.patch.object(self.cc, "google_access_token", return_value="token"), \
                mock.patch.object(self.cc.urllib.request, "urlopen",
                                  return_value=Response(existing)), \
                mock.patch.object(self.cc, "post_json",
                                  lambda url, data, headers: sent.append(data)):
            os.environ["GOOGLE_SHEETS_ID"] = "sheet-id"
            self.cc.notify_google_sheets("title", "body", {"findings": findings, "pr_url": ""})
        return sent[0]["values"]

    def test_new_dependency_is_column_o(self):
        # Column O since it was added; later columns go after it.
        header, added, normal = self.rows(self.findings)
        self.assertEqual(header[14], "New dependency")
        self.assertEqual(len(added), len(header))
        self.assertEqual(len(normal), len(header))
        self.assertEqual((added[4], added[14]), ("GHSA-new1", "yes"))
        self.assertEqual((normal[4], normal[14]), ("GHSA-old1", "no"))

    def test_existing_columns_keep_their_places(self):
        header = self.rows(self.findings)[0]
        self.assertEqual(header[:14], [
            "Date", "Repository", "Package", "Installed version", "Advisory", "Severity",
            "Dependency type", "Fixed in", "Action taken", "Pull request", "Advisory link",
            "Known exploited", "EPSS", "AI triage for this run",
        ])

    def test_header_is_not_repeated_on_a_sheet_with_rows(self):
        rows = self.rows(self.findings, sheet_is_empty=False)
        self.assertEqual([r[14] for r in rows], ["yes", "no"])


if __name__ == "__main__":
    unittest.main()
