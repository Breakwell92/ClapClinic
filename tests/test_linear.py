"""Offline tests for the Linear channel (DEV-215): the lookups, the
issueCreate payload, priority from severity, errors, the size limit, channel
selection and the setup check. Linear is never contacted: post_json is
replaced by a fake GraphQL server."""
import contextlib
import io
import json
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, load_git_swabbed
from test_setup_check import SECRET, SetupCheckTestCase
from test_slack import RUN_ENV, RUN_URL, finding

KEY = "lin_api_SECRETVALUE"
TEAM_ID = "11111111-1111-4111-8111-111111111111"
OTHER_TEAM = "99999999-9999-4999-8999-999999999999"
PROJECT_ID = "22222222-2222-4222-8222-222222222222"
STATE_ID = "33333333-3333-4333-8333-333333333333"
USER_ID = "44444444-4444-4444-8444-444444444444"
TITLE = "GitSwabbed: 2 new advisories in example/repo"
BASE = dict(RUN_ENV, NOTIFY="linear", LINEAR_API_KEY=KEY, LINEAR_TEAM="sec")


class FakeLinear:
    """Answers the channel's GraphQL queries from small tables, and records
    each request."""

    def __init__(self, **overrides):
        self.calls = []
        self.teams = [{"id": TEAM_ID, "key": "SEC"}]
        self.projects = [{"id": PROJECT_ID, "name": "Security", "teams": {"nodes": [{"id": TEAM_ID}]}}]
        self.states = [{"id": STATE_ID, "name": "Triage"}]
        self.users = [{"id": USER_ID, "name": "Dev Person"}]
        self.labels = [{"id": "L1", "name": "security", "team": None},
                       {"id": "L2", "name": "deps", "team": {"id": TEAM_ID}},
                       {"id": "L3", "name": "other-team", "team": {"id": OTHER_TEAM}},
                       {"id": "G1", "name": "severity", "isGroup": True, "team": None},
                       {"id": "C1", "name": "sev-high", "team": None,
                        "parent": {"id": "G1", "name": "severity"}},
                       {"id": "C2", "name": "sev-low", "team": None,
                        "parent": {"id": "G1", "name": "severity"}}]
        self.created = {"success": True, "issue": {"identifier": "SEC-42",
                                                   "url": "https://linear.app/x/issue/SEC-42"}}
        self.__dict__.update(overrides)

    def __call__(self, url, payload, headers=None):
        self.calls.append((url, payload, headers))
        query, variables = payload["query"], payload["variables"]
        if "issueCreate" in query:
            return {"data": {"issueCreate": self.created}}
        for word, table, field in (("teams(", self.teams, "teams"),
                                   ("projects(", self.projects, "projects"),
                                   ("workflowStates(", self.states, "workflowStates"),
                                   ("users(", self.users, "users")):
            if word in query:
                return {"data": {field: {"nodes": table}}}
        if "issueLabels(" in query:
            wanted = {f["name"]["eqIgnoreCase"].lower() for f in variables["f"]["or"]}
            nodes = [n for n in self.labels if n["name"].lower() in wanted]
            return {"data": {"issueLabels": {"nodes": nodes}}}
        raise AssertionError(f"unexpected query {query}")

    def queries(self):
        return [re.search(r"\{\s*(\w+)\(", p["query"]).group(1) for _, p, _ in self.calls]

    def create_input(self):
        return [p for _, p, _ in self.calls if "issueCreate" in p["query"]][-1]["variables"]["input"]

    def variables(self, word):
        return [p["variables"] for _, p, _ in self.calls if word in p["query"]][-1]


class LinearTestCase(GitSwabbedTestCase):
    env = BASE

    def send(self, fake=None, findings=None, ctx=None, **settings):
        os.environ.update(settings)
        fake = fake or FakeLinear()
        ctx = ctx or {"findings": findings if findings is not None else
                      [finding("lodash", "HIGH", 0), finding("axios", "MODERATE", 1)],
                      "triage": None, "pr_url": None, "agent_prompt": ""}
        out = io.StringIO()
        with mock.patch.object(self.cc, "post_json", side_effect=fake), \
                mock.patch.object(self.cc.urllib.request, "urlopen",
                                  side_effect=AssertionError("network used")), \
                contextlib.redirect_stdout(out):
            self.cc.notify_linear(TITLE, "the full list, which issues don't get", ctx)
        self.out = out.getvalue()
        return fake


class PayloadTest(LinearTestCase):
    def test_the_smallest_setup_creates_one_issue_in_the_team(self):
        fake = self.send()
        self.assertEqual(fake.queries(), ["teams", "issueCreate"])
        url, _, headers = fake.calls[0]
        self.assertEqual(url, "https://api.linear.app/graphql")
        self.assertEqual(headers, {"Authorization": KEY})
        self.assertEqual(fake.variables("teams("), {"f": {"key": {"eqIgnoreCase": "sec"}}})
        sent = fake.create_input()
        self.assertEqual(set(sent), {"teamId", "title", "description", "priority"})
        self.assertEqual((sent["teamId"], sent["title"], sent["priority"]), (TEAM_ID, TITLE, 2))
        self.assertTrue(sent["description"].startswith("2 advisories: 1 high · 1 moderate"))
        self.assertIn(f"Full list and details: {RUN_URL}", sent["description"])
        self.assertIn("created SEC-42 https://linear.app/x/issue/SEC-42", self.out)

    def test_every_setting_is_looked_up_and_sent(self):
        fake = self.send(LINEAR_PROJECT="security", LINEAR_STATE="triage",
                         LINEAR_ASSIGNEE="dev@example.test", LINEAR_LABELS="Security, deps",
                         LINEAR_PRIORITY="3")
        self.assertEqual(fake.queries(), ["teams", "projects", "workflowStates", "users",
                                          "issueLabels", "issueCreate"])
        self.assertEqual(fake.variables("projects("), {"f": {"name": {"eqIgnoreCase": "security"}}})
        self.assertEqual(fake.variables("workflowStates("), {"f": {
            "team": {"id": {"eq": TEAM_ID}}, "name": {"eqIgnoreCase": "triage"}}})
        self.assertEqual(fake.variables("users("), {"f": {"email": {"eqIgnoreCase": "dev@example.test"}}})
        sent = fake.create_input()
        self.assertEqual({k: sent[k] for k in ("projectId", "stateId", "assigneeId", "labelIds", "priority")},
                         {"projectId": PROJECT_ID, "stateId": STATE_ID, "assigneeId": USER_ID,
                          "labelIds": ["L1", "L2"], "priority": 3})
        self.assertNotIn("::warning::", self.out)

    def test_ids_are_matched_by_id(self):
        fake = self.send(LINEAR_TEAM=TEAM_ID, LINEAR_PROJECT=PROJECT_ID, LINEAR_ASSIGNEE=USER_ID)
        self.assertEqual(fake.variables("teams("), {"f": {"id": {"eq": TEAM_ID}}})
        self.assertEqual(fake.variables("projects("), {"f": {"id": {"eq": PROJECT_ID}}})
        self.assertEqual(fake.variables("users("), {"f": {"id": {"eq": USER_ID}}})

    def test_an_oauth_token_is_sent_as_bearer(self):
        fake = self.send(LINEAR_API_KEY="lin_oauth_abc")
        self.assertEqual(fake.calls[0][2], {"Authorization": "Bearer lin_oauth_abc"})

    def test_the_overview_includes_the_triage_and_the_agent_prompt(self):
        fs = [finding("lodash", "HIGH", 0)]
        ctx = {"findings": fs, "triage": "Patch lodash first.", "pr_url": "https://x/pull/3",
               "agent_prompt": self.cc.agent_prompt(fs)}
        description = self.send(ctx=ctx).create_input()["description"]
        self.assertIn("Fix pull request: https://x/pull/3", description)
        self.assertIn("Patch lodash first.", description)
        self.assertIn("PROMPT FOR A CODING AGENT", description)

    def test_a_long_description_is_cut_to_fit_and_marked(self):
        fs = [finding(f"pkg{i}", "HIGH", i) for i in range(10)]
        ctx = {"findings": fs, "triage": "word " * 20000, "pr_url": None, "agent_prompt": ""}
        description = self.send(ctx=ctx).create_input()["description"]
        self.assertLessEqual(len(description), self.cc.LINEAR_LIMIT)
        self.assertGreater(len(description), self.cc.LINEAR_LIMIT - 100)
        self.assertTrue(description.endswith(f"... truncated. Full list: {RUN_URL}"))


class PriorityTest(LinearTestCase):
    def test_auto_uses_the_worst_severity(self):
        for severities, expected in ((["LOW", "CRITICAL"], 1), (["HIGH", "LOW"], 2),
                                     (["MODERATE"], 3), (["LOW"], 4), (["unclear"], 4), ([], 4)):
            with self.subTest(severities=severities):
                fs = [finding(f"p{i}", s, i) for i, s in enumerate(severities)]
                self.assertEqual(self.cc.linear_priority(fs), expected)
        malware = finding("evil", "LOW", 0, malicious=True)
        self.assertEqual(self.cc.severity_band(malware), "malicious")
        self.assertEqual(self.cc.linear_priority([malware]), 1)

    def test_none_and_fixed_values(self):
        for value, expected in (("auto", 2), ("", 2), ("none", None), ("NONE", None),
                                ("0", 0), ("4", 4)):
            with self.subTest(value=value):
                os.environ["LINEAR_PRIORITY"] = value
                self.assertEqual(self.cc.linear_priority([finding("a", "HIGH", 0)]), expected)

    def test_none_leaves_the_priority_unset(self):
        self.assertNotIn("priority", self.send(LINEAR_PRIORITY="none").create_input())

    def test_a_bad_value_fails_before_any_request(self):
        fake = FakeLinear()
        with self.assertRaisesRegex(RuntimeError, "linear-priority must be auto, none or 0 to 4, not 'urgent'"):
            self.send(fake, LINEAR_PRIORITY="urgent")
        self.assertEqual(fake.calls, [])


class LookupErrorTest(LinearTestCase):
    def test_a_missing_label_warns_and_the_issue_is_still_created(self):
        fake = self.send(LINEAR_LABELS="security,nope,other-team")
        self.assertEqual(fake.create_input()["labelIds"], ["L1"])
        warnings = [l for l in self.out.splitlines() if l.startswith("::warning::")]
        self.assertEqual(len(warnings), 2)
        self.assertIn("no label 'nope' in team SEC or the workspace", warnings[0])
        self.assertIn("no label 'other-team'", warnings[1])

    def test_only_missing_labels_send_no_label_ids(self):
        self.assertNotIn("labelIds", self.send(LINEAR_LABELS="nope").create_input())

    def test_an_unknown_team_project_state_or_user_fails_naming_the_setting(self):
        for setting, value, table, words in (
            ("LINEAR_TEAM", "NOPE", "teams", "linear-team: no team 'NOPE' found"),
            ("LINEAR_PROJECT", "Gone", "projects", "linear-project: no project 'Gone' found in team SEC"),
            ("LINEAR_STATE", "Doing", "states", "linear-state: no state 'Doing' found in team SEC"),
            ("LINEAR_ASSIGNEE", "x@y.test", "users", "linear-assignee: no user 'x@y.test' found"),
        ):
            with self.subTest(setting=setting), mock.patch.dict(os.environ):
                fake = FakeLinear(**{table: []})
                with self.assertRaisesRegex(RuntimeError, words):
                    self.send(fake, **{setting: value})
                self.assertNotIn("issueCreate", fake.queries())

    def test_a_project_the_team_is_not_in_does_not_count(self):
        other = {"id": "p2", "name": "Security", "teams": {"nodes": [{"id": OTHER_TEAM}]}}
        fake = FakeLinear(projects=[other] + FakeLinear().projects)
        self.assertEqual(self.send(fake, LINEAR_PROJECT="Security").create_input()["projectId"], PROJECT_ID)
        with mock.patch.dict(os.environ), \
                self.assertRaisesRegex(RuntimeError, "no project 'Security' found in team SEC"):
            self.send(FakeLinear(projects=[other]), LINEAR_PROJECT="Security")

    def test_a_label_group_and_a_second_label_from_one_group_are_left_off(self):
        fake = self.send(LINEAR_LABELS="severity,sev-high,sev-low,security,Security")
        self.assertEqual(fake.create_input()["labelIds"], ["C1", "L1"])
        warnings = [l for l in self.out.splitlines() if l.startswith("::warning::")]
        self.assertEqual(len(warnings), 2)
        self.assertIn("'severity' is a label group, which can't go on an issue", warnings[0])
        self.assertIn("'sev-low' and 'sev-high' are both in the group 'severity', which allows one; "
                      "'sev-low' is left off", warnings[1])

    def test_an_odd_answer_is_a_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "Linear's answer has no teams list"):
            self.send(lambda url, payload, headers=None: {"data": None})
        with self.assertRaisesRegex(RuntimeError, "Linear's answer has no teams list"):
            self.send(lambda url, payload, headers=None: {"data": {"teams": None}})

    def test_two_projects_with_the_name_ask_for_the_id(self):
        teams = {"nodes": [{"id": TEAM_ID}]}
        fake = FakeLinear(projects=[{"id": "a", "name": "Sec", "teams": teams},
                                    {"id": "b", "name": "SEC", "teams": teams}])
        with self.assertRaisesRegex(RuntimeError, "linear-project: more than one project matches 'sec' in team SEC; use its ID"):
            self.send(fake, LINEAR_PROJECT="sec")


class ApiErrorTest(LinearTestCase):
    def fails(self, answer, words):
        def post(url, payload, headers=None):
            if isinstance(answer, Exception):
                raise answer
            return answer
        with self.assertRaises(RuntimeError) as caught:
            self.send(post)
        self.assertIn(words, str(caught.exception))
        self.assertNotIn(KEY, str(caught.exception))

    def test_a_bad_key_says_so(self):
        errors = [{"message": "Authentication required", "extensions": {"code": "AUTHENTICATION_ERROR"}}]
        self.fails({"errors": errors}, "Linear refused the API key. Check linear-api-key")
        self.fails(RuntimeError("HTTP 400: " + json.dumps({"errors": errors})), "Linear refused the API key")
        self.fails(RuntimeError("HTTP 401: Unauthorized"), "Linear refused the API key")

    def test_the_rate_limit_says_so(self):
        errors = [{"message": "Rate limit exceeded", "extensions": {"code": "RATELIMITED"}}]
        self.fails({"errors": errors}, "Linear's rate limit was reached")
        self.fails(RuntimeError("HTTP 429: slow down"), "Linear's rate limit was reached")

    def test_other_graphql_errors_are_passed_on(self):
        self.fails({"errors": [{"message": "Argument Validation Error"}]},
                   'Linear: [{"message": "Argument Validation Error"}]')
        self.fails(RuntimeError("HTTP 403: nope"), "Linear says the API key may not do this")

    def test_an_answer_that_is_not_json(self):
        self.fails("<html>down</html>", "Linear sent an answer that isn't JSON")

    def test_issue_create_without_success_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Linear did not create the issue"):
            self.send(FakeLinear(created={"success": False, "issue": None}))


class SetupCheckTest(SetupCheckTestCase):
    def check(self, mode, fake=None, **env):
        fake = fake or FakeLinear()
        env = {"NOTIFY": "linear", "LINEAR_API_KEY": SECRET, "LINEAR_TEAM": "SEC", **env}
        result = self.run_check(env, mode, gs_attrs={"post_json": fake})
        return result, fake

    def test_the_key_and_team_are_required(self):
        (code, rows, _, _), _ = self.check("true", LINEAR_API_KEY="", LINEAR_TEAM="")
        self.assertEqual(code, 1)
        self.assertIn("Add the secret SWAB_LINEAR_API_KEY and pass it as linear-api-key",
                      rows[("linear", "linear-api-key")][1])
        self.assertEqual(rows[("linear", "linear-team")][0], "fail")

    def test_a_bad_priority_fails_without_calling_linear(self):
        (code, rows, _, _), fake = self.check("true", LINEAR_PRIORITY="urgent")
        self.assertEqual((code, rows[("linear", "linear-priority")][0]), (1, "fail"))
        self.assertEqual(fake.calls, [])

    def test_live_runs_the_lookups_and_creates_nothing(self):
        (code, rows, _, _), fake = self.check("live", LINEAR_STATE="Triage", LINEAR_LABELS="security,nope")
        self.assertEqual(code, 0)
        status, detail = rows[("linear", "live check")]
        self.assertEqual(status, "pass")
        self.assertIn("signed in; found team SEC, state Triage, 1 label", detail)
        self.assertIn("Warning: linear-labels: no label 'nope'", detail)
        self.assertEqual(fake.queries(), ["teams", "workflowStates", "issueLabels"])

    def test_live_reports_a_bad_key_or_an_unknown_team(self):
        def refused(url, payload, headers=None):
            return {"errors": [{"extensions": {"code": "AUTHENTICATION_ERROR"}}]}
        for fake, words in ((refused, "Linear refused the API key"),
                            (FakeLinear(teams=[]), "linear-team: no team 'SEC' found")):
            with self.subTest(words=words):
                (code, rows, _, _), _ = self.check("live", fake)
                self.assertEqual((code, rows[("linear", "live check")][0]), (1, "fail"))
                self.assertIn(words, rows[("linear", "live check")][1])


class ChannelSelectionTest(unittest.TestCase):
    def select(self, env):
        cc = load_git_swabbed(self, env)
        return cc.select_channels()

    def test_auto_picks_linear_up_when_the_key_and_team_are_set(self):
        self.assertEqual(self.select({"NOTIFY": "auto", "LINEAR_API_KEY": "k", "LINEAR_TEAM": "SEC"}),
                         (["linear"], []))
        self.assertEqual(self.select({"NOTIFY": "auto", "LINEAR_API_KEY": "k"}), ([], []))

    def test_missing_settings_name_the_inputs_and_the_config_key(self):
        self.assertEqual(self.select({"NOTIFY": "linear"}), ([], [
            "Channel 'linear' is selected but these settings are not set: linear-api-key, "
            "linear-team. Set them as action inputs; linear.team can also go in the config file."]))

    def test_the_key_is_refused_in_the_config_file_and_the_rest_accepted(self):
        path = os.path.join(self._tmp(), "c.yml")
        with open(path, "w") as f:
            f.write("linear:\n  api-key: x\n  team: SEC\n  labels: [security, deps]\n  priority: 2\n")
        cc = load_git_swabbed(self, {"CONFIG_FILE": path})
        self.assertEqual(cc.CONFIG_ERRORS, [
            f"{path}: 'linear.api-key' cannot be set in the config file; pass "
            "linear-api-key to the action from a secret or variable instead"])
        self.assertNotIn("LINEAR_API_KEY", os.environ)
        self.assertEqual((os.environ["LINEAR_TEAM"], os.environ["LINEAR_LABELS"],
                          os.environ["LINEAR_PRIORITY"]), ("SEC", "security,deps", "2"))

    def test_the_key_is_hidden_from_git(self):
        cc = load_git_swabbed(self)
        self.assertIn("LINEAR_API_KEY", cc.GIT_HIDDEN_ENV)

    def _tmp(self):
        import tempfile
        import shutil
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d


if __name__ == "__main__":
    unittest.main()
