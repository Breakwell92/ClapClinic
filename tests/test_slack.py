"""Offline tests for notify_slack(): the short overview it sends instead of
the full list, classic incoming webhooks, Workflow Builder webhook triggers,
and the slack-max-length setting. Slack is never contacted."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, load_git_swabbed, write_config

CLASSIC = "https://hooks.slack.com/services/T000/B000/xyz"
WORKFLOW = "https://hooks.slack.com/triggers/T000/123/abc"
RUN_ENV = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "example/repo",
    "GITHUB_RUN_ID": "123",
}
RUN_URL = "https://github.com/example/repo/actions/runs/123"
TITLE = "GitSwabbed: first scan, 89 existing advisories affecting example/repo"
PR_URL = "https://github.com/example/repo/pull/5"
NOTE = f"... truncated. Full list: {RUN_URL}"


def finding(package, severity, n, lockfile="package-lock.json", version="1.0.0", **extra):
    return {"id": f"GHSA-{package}-{n}", "package": package, "installed_version": version,
            "lockfile": lockfile, "severity": severity, "summary": "x" * 150,
            "fixed_versions": ["9.9.9"], "url": f"https://osv.dev/{package}/{n}", **extra}


def sandbox_findings():
    """89 findings shaped like the sandbox's, most urgent first."""
    log4j = [finding("log4j-core", "CRITICAL", n, "pom.xml", "2.14.1",
                     known_exploited=n < 2) for n in range(9)]
    django = [finding("django", "CVSS 9.8" if n < 5 else "CVSS 5.3", n,
                      "requirements.txt", "3.2.0") for n in range(38)]
    axios = [finding("axios", "HIGH" if n < 5 else "MODERATE", n, version="0.21.0",
                     direct_dependency=True) for n in range(25)]
    lodash = [finding("lodash", "HIGH", n, version="4.17.20", direct_dependency=True)
              for n in range(4)]
    guzzle = [finding("guzzlehttp/guzzle", "MODERATE", n, "composer.lock", "7.4.0")
              for n in range(13)]
    return log4j + django + axios + lodash + guzzle


class SlackTestCase(GitSwabbedTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=CLASSIC)

    def send(self, findings=None, triage=None, pr_url=PR_URL, prompt=""):
        ctx = {"findings": sandbox_findings() if findings is None else findings,
               "pr_url": pr_url, "triage": triage, "agent_prompt": prompt}
        posted = []
        with mock.patch.object(self.cc, "post_json",
                               side_effect=lambda url, payload, headers=None: posted.append((url, payload))):
            self.cc.notify_slack(TITLE, "the full list, which Slack no longer gets", ctx)
        self.assertEqual(len(posted), 1)
        return posted[0]


class OverviewTest(SlackTestCase):
    def test_overview_is_short_and_has_counts_packages_and_links(self):
        _, payload = self.send()
        text = payload["text"]
        self.assertLess(len(text), 1000)  # the old full list was ~17,600
        self.assertNotIn("the full list", text)
        self.assertTrue(text.startswith(f"*{TITLE}*\n\n"))
        self.assertIn("\n14 critical · 9 high · 66 moderate. 2 actively exploited.\n", text)
        self.assertIn(f"Fix pull request: {PR_URL}", text)
        self.assertTrue(text.endswith(f"Full list and details: {RUN_URL}"))
        lines = [l for l in text.splitlines() if l.startswith("• ")]
        self.assertEqual(lines, [
            "• log4j-core 2.14.1 (pom.xml): 9 advisories, 2 actively exploited, worst critical",
            "• django 3.2.0 (requirements.txt): 38 advisories, worst critical",
            "• axios 0.21.0 (package-lock.json, direct): 25 advisories, worst high",
            "• lodash 4.17.20 (package-lock.json, direct): 4 advisories, worst high",
            "• guzzlehttp/guzzle 7.4.0 (composer.lock): 13 advisories, worst moderate",
        ])

    def test_packages_are_ranked_by_severity_not_by_the_findings_order(self):
        # main() sorts by EPSS, so a critical package with no EPSS score comes
        # after every scored one; the overview must still name it first.
        findings = ([finding(f"low{n}", "LOW", 0, epss=0.02) for n in range(11)]
                    + [finding("crit", "CRITICAL", 0)])
        lines = [l for l in self.send(findings)[1]["text"].splitlines() if l.startswith("• ")]
        self.assertTrue(lines[0].startswith("• crit 1.0.0"), lines[0])

    def test_ranking_order(self):
        findings = [
            finding("moderate-high-epss", "MODERATE", 0, epss=0.9),
            finding("critical", "CRITICAL", 0),
            finding("high-low-epss", "HIGH", 0, epss=0.01),
            finding("high-high-epss", "HIGH", 0, epss=0.5),
            finding("low-exploited", "LOW", 0, known_exploited=True),
            finding("evil", "MALICIOUS", 0, malicious=True),
        ]
        names = [l.split()[1] for l in self.send(findings)[1]["text"].splitlines() if l.startswith("• ")]
        self.assertEqual(names, ["evil", "low-exploited", "critical", "high-high-epss",
                                 "high-low-epss", "moderate-high-epss"])

    def test_unknown_severity_is_named_as_such(self):
        text = self.send([finding("odd", "whatever", 0)])[1]["text"]
        self.assertIn("1 unknown severity", text)
        self.assertIn("• odd 1.0.0 (package-lock.json): 1 advisory\n", text + "\n")

    def test_pr_link_comes_before_the_package_list(self):
        text = self.send()[1]["text"]
        self.assertLess(text.index("Fix pull request"), text.index("Most urgent"))

    def test_ai_triage_replaces_the_package_list(self):
        text = self.send(triage="Patch log4j-core first.\n")[1]["text"]
        self.assertIn("Patch log4j-core first.", text)
        self.assertNotIn("Most urgent", text)
        self.assertNotIn("• ", text)

    def test_packages_past_the_limit_are_counted(self):
        findings = [finding(f"pkg{n}", "LOW", 0) for n in range(13)]
        text = self.send(findings)[1]["text"]
        self.assertEqual(sum(1 for l in text.splitlines() if l.startswith("• ")), 10)
        self.assertIn("…and 3 more packages", text)
        self.assertIn("• pkg0 1.0.0 (package-lock.json): 1 advisory, worst low", text)

    def test_malware_new_dependencies_and_one_advisory(self):
        findings = [finding("evil", "MALICIOUS", 0, malicious=True, new_dependency=True)]
        text = self.send(findings, pr_url=None)[1]["text"]
        self.assertIn("1 malicious", text)
        self.assertIn("• evil 1.0.0 (package-lock.json): 1 advisory, "
                      "REPORTED AS MALWARE: remove it, newly added", text)
        self.assertNotIn("Fix pull request", text)

    def test_the_same_package_in_two_lockfiles_is_listed_twice(self):
        findings = [finding("lodash", "HIGH", 0), finding("lodash", "HIGH", 0, "web/package-lock.json")]
        text = self.send(findings)[1]["text"]
        self.assertIn("• lodash 1.0.0 (package-lock.json)", text)
        self.assertIn("• lodash 1.0.0 (web/package-lock.json)", text)

    def test_agent_prompt_is_kept_at_the_end(self):
        text = self.send(prompt="PROMPT FOR A CODING AGENT: fix it")[1]["text"]
        self.assertTrue(text.endswith("PROMPT FOR A CODING AGENT: fix it"))

    def test_severity_bands(self):
        for severity, band in [("CRITICAL", "critical"), ("HIGH", "high"), ("MODERATE", "moderate"),
                               ("MEDIUM", "moderate"), ("LOW", "low"), ("important", "high"),
                               ("negligible", "low"), ("unimportant", "low"), ("CVSS 9.0", "critical"),
                               ("CVSS 7.5", "high"), ("CVSS 4.0", "moderate"), ("CVSS 0.1", "low"),
                               ("CVSS 0", "unknown"), ("CVSS ?", "unknown"), ("unknown", "unknown"),
                               ("", "unknown")]:
            with self.subTest(severity=severity):
                self.assertEqual(self.cc.severity_band({"severity": severity}), band)
        self.assertEqual(self.cc.severity_band({"severity": "LOW", "malicious": True}), "malicious")


LONG_PROMPT = "PROMPT FOR A CODING AGENT:\n\n" + "\n".join(
    f"- pkg {n}: GHSA-{n:04d}, fixed in 9.9.9. https://osv.dev/{n}" + "x" * 60 for n in range(30))


class ClassicWebhookTest(SlackTestCase):
    def test_a_long_agent_prompt_fits_a_classic_webhook_whole(self):
        text = self.send(prompt=LONG_PROMPT)[1]["text"]
        self.assertTrue(text.endswith(LONG_PROMPT))

    def test_payload_is_text_only(self):
        url, payload = self.send()
        self.assertEqual(url, CLASSIC)
        self.assertEqual(set(payload), {"text"})

    def test_long_triage_is_cut_to_the_classic_limit(self):
        # No line breaks, so fit() cuts to exactly the limit.
        text = self.send(triage="z" * 100_000)[1]["text"]
        self.assertEqual(len(text), self.cc.SLACK_LIMIT)
        self.assertTrue(text.endswith(NOTE))


class ClassicWebhookMaxLengthTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=CLASSIC, SLACK_MAX_LENGTH="1000")

    def test_slack_max_length_applies_to_classic_webhooks_too(self):
        text = self.send(triage="z" * 100_000)[1]["text"]
        self.assertEqual(len(text), 1000)
        self.assertTrue(text.endswith(NOTE))


class WorkflowTriggerTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=WORKFLOW, SLACK_MENTION="<!here>")

    def test_text_and_summary_are_cut_to_exactly_the_workflow_limit(self):
        # No line breaks, so a mention added outside the cut would overrun.
        _, payload = self.send(triage="z" * 100_000)
        for key in ("text", "summary"):
            with self.subTest(key=key):
                self.assertEqual(len(payload[key]), self.cc.SLACK_WORKFLOW_LIMIT)
                self.assertTrue(payload[key].endswith(NOTE))
        self.assertTrue(payload["text"].startswith(f"<!here> *{TITLE}*"))

    def test_an_agent_prompt_too_long_for_the_message_is_left_out_whole(self):
        _, payload = self.send(prompt=LONG_PROMPT)
        for key in ("text", "summary"):
            with self.subTest(key=key):
                self.assertNotIn("PROMPT FOR A CODING AGENT", payload[key])
                self.assertNotIn("truncated", payload[key])
                self.assertTrue(payload[key].endswith(
                    "The prompt for a coding agent is too long for this message: "
                    f"see the run summary ({RUN_URL})."))
                self.assertIn("guzzlehttp/guzzle", payload[key])

    def test_the_mention_and_title_count_when_deciding_whether_the_prompt_fits(self):
        # A prompt that fits next to the overview alone, but not once the
        # mention and title are added, must still be replaced, not cut.
        base = self.cc.slack_overview(sandbox_findings(), None, PR_URL, "")
        room = self.cc.SLACK_WORKFLOW_LIMIT - len(base) - len("\n\n") - 10
        prompt = "PROMPT FOR A CODING AGENT:" + "p" * (room - len("PROMPT FOR A CODING AGENT:"))
        self.assertLessEqual(len(self.cc.slack_overview(sandbox_findings(), None, PR_URL, prompt)),
                             self.cc.SLACK_WORKFLOW_LIMIT)
        text = self.send(prompt=prompt)[1]["text"]
        self.assertNotIn("PROMPT FOR A CODING AGENT", text)
        self.assertIn("too long for this message", text)

    def test_a_short_agent_prompt_is_kept(self):
        _, payload = self.send(prompt="PROMPT FOR A CODING AGENT: fix it")
        self.assertTrue(payload["text"].endswith("PROMPT FOR A CODING AGENT: fix it"))

    def test_the_sandbox_batch_fits_without_a_cut(self):
        _, payload = self.send()
        self.assertNotIn("truncated", payload["text"])
        self.assertIn("guzzlehttp/guzzle", payload["text"])

    def test_variables_are_sent_as_top_level_text(self):
        _, payload = self.send()
        self.assertEqual(payload["title"], TITLE)
        self.assertEqual(payload["repository"], "example/repo")
        self.assertEqual(payload["count"], "89")
        self.assertEqual(payload["run_url"], RUN_URL)
        self.assertEqual(payload["pull_request_url"], PR_URL)
        self.assertTrue(payload["text"].endswith(payload["summary"]))
        self.assertNotIn(TITLE, payload["summary"])
        self.assertNotIn("<!here>", payload["summary"])
        self.assertTrue(all(isinstance(v, str) for v in payload.values()))

    def test_missing_values_are_empty_strings_not_null(self):
        _, payload = self.send([], pr_url=None)
        self.assertEqual(payload["pull_request_url"], "")
        self.assertEqual(payload["count"], "0")
        posted = []
        with mock.patch.object(self.cc, "post_json", side_effect=lambda u, p, h=None: posted.append(p)):
            self.cc.notify_slack(TITLE, "", {})
        self.assertEqual(posted[0]["pull_request_url"], "")


class WorkflowTriggerMaxLengthTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=WORKFLOW, SLACK_MAX_LENGTH="5000")

    def test_slack_max_length_overrides_the_workflow_default(self):
        _, payload = self.send(triage="z" * 100_000)
        self.assertEqual(len(payload["text"]), 5000)


class SlackUrlTest(GitSwabbedTestCase):
    def test_workflow_urls_are_recognised(self):
        for url, expected in [
            (WORKFLOW, True),
            ("https://hooks.slack.com/workflows/T000/A000/123/abc", True),
            ("https://HOOKS.slack.com/triggers/T000/1/x", True),
            ("https://hooks.slack-gov.com/triggers/T000/1/x", True),
            (CLASSIC, False),
            ("https://example.test/triggers/x", False),
            ("https://hooks.slack.com.evil.test/triggers/x", False),
            ("", False),
        ]:
            with self.subTest(url=url):
                self.assertIs(self.cc.is_slack_workflow(url), expected)


class SlackMaxLengthSettingTest(GitSwabbedTestCase):
    def test_a_bad_value_at_startup_is_a_config_error(self):
        cc = load_git_swabbed(self, {"SLACK_MAX_LENGTH": "lots"})
        self.assertIsNone(cc.SLACK_MAX_LENGTH)
        self.assertTrue(any("slack-max-length" in e for e in cc.CONFIG_ERRORS))

    def test_range_ends_are_accepted(self):
        for value in ("200", "39000"):
            with self.subTest(value=value):
                os.environ["SLACK_MAX_LENGTH"] = value
                self.assertEqual(self.cc.slack_max_length(), int(value))
        os.environ["SLACK_MAX_LENGTH"] = ""
        self.assertIsNone(self.cc.slack_max_length())

    def test_bad_values_are_config_errors_and_fall_back(self):
        for value in ("abc", "199", "39001", "-1"):
            with self.subTest(value=value):
                os.environ["SLACK_MAX_LENGTH"] = value
                del self.cc.CONFIG_ERRORS[:]
                self.assertIsNone(self.cc.slack_max_length())
                self.assertIn("slack-max-length must be a number", self.cc.CONFIG_ERRORS[0])

    def test_setting_can_come_from_the_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(os.path.join(tmp, "git-swabbed.yml"), {"slack": {"max-length": 2000}})
            cc = load_git_swabbed(self, {"CONFIG_FILE": path})
        self.assertEqual(cc.SLACK_MAX_LENGTH, 2000)
        self.assertEqual(cc.CONFIG_ERRORS, [])


if __name__ == "__main__":
    unittest.main()


class BriefFormatTest(SlackTestCase):
    env = dict(RUN_ENV, SLACK_WEBHOOK_URL=CLASSIC, SLACK_FORMAT="brief")

    def test_brief_lists_cves_then_links_without_triage_or_prompt(self):
        findings = [
            finding("lodash", "HIGH", 1, version="4.17.20", aliases=["CVE-2026-0002"]),
            finding("log4j-core", "CRITICAL", 1, "pom.xml", "2.14.1",
                    aliases=["CVE-2026-0001"], known_exploited=True),
            finding("axios", "MODERATE", 1, version="0.21.0"),
        ]
        tickets = [{"channel": "jira", "key": "SEC-1", "url": "https://jira.example/SEC-1"}]
        ctx = {"findings": findings, "pr_url": PR_URL, "triage": "a long AI triage",
               "agent_prompt": "an agent prompt", "tickets": tickets}
        posted = []
        with mock.patch.object(self.cc, "post_json",
                               side_effect=lambda url, payload, headers=None: posted.append(payload)):
            self.cc.notify_slack(TITLE, "the full list", ctx)
        self.assertEqual(posted[0]["text"], "\n\n".join([
            f"*{TITLE}*",
            "• CVE-2026-0001 (critical, actively exploited): log4j-core 2.14.1\n"
            "• CVE-2026-0002 (high): lodash 4.17.20\n"
            "• GHSA-axios-1 (moderate): axios 0.21.0",
            f"Fix pull request: {PR_URL}",
            "Jira ticket: SEC-1 https://jira.example/SEC-1",
            f"Details: {RUN_URL}",
        ]))

    def test_brief_groups_an_advisory_across_packages_and_caps_the_list(self):
        same = [finding(p, "HIGH", 1, aliases=["CVE-2026-0009"]) for p in ("a", "b")]
        _, payload = self.send(findings=same + sandbox_findings(), pr_url=None)
        lines = [l for l in payload["text"].splitlines() if l.startswith("• ")]
        self.assertEqual(len(lines), self.cc.SLACK_BRIEF_LIMIT)
        self.assertIn("…and 75 more advisories", payload["text"])
        self.assertTrue(any(l == "• CVE-2026-0009 (high): a 1.0.0, b 1.0.0" for l in lines))
        self.assertNotIn("Fix pull request", payload["text"])

    def test_brief_workflow_summary_is_brief_too(self):
        self.cc.SLACK_FORMAT = "brief"
        os.environ["SLACK_WEBHOOK_URL"] = WORKFLOW
        _, payload = self.send(findings=[finding("axios", "HIGH", 1)], triage="triage text")
        self.assertNotIn("triage text", payload["summary"])
        self.assertIn("• GHSA-axios-1 (high): axios 1.0.0", payload["summary"])


class SlackFormatSettingTest(GitSwabbedTestCase):
    def test_full_is_the_default(self):
        self.assertEqual(self.cc.SLACK_FORMAT, "full")

    def test_brief_from_the_input_or_the_config_file(self):
        self.assertEqual(load_git_swabbed(self, {"SLACK_FORMAT": "Brief"}).SLACK_FORMAT, "brief")
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(os.path.join(tmp, "git-swabbed.yml"), {"slack": {"format": "brief"}})
            cc = load_git_swabbed(self, {"CONFIG_FILE": path})
        self.assertEqual(cc.SLACK_FORMAT, "brief")

    def test_an_unknown_format_is_a_config_error_and_falls_back_to_full(self):
        cc = load_git_swabbed(self, {"SLACK_FORMAT": "short"})
        self.assertEqual(cc.SLACK_FORMAT, "full")
        self.assertIn("slack-format must be full or brief, not 'short'; using full", cc.CONFIG_ERRORS)
