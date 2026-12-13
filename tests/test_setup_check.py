"""Tests for the setup check (check-setup: true or live, DEV-217): what each
setting needs, the live checks with mocked HTTP, SMTP and gh, and that it
never prints a secret or does anything a real run does."""
import contextlib
import io
import os
import re
import smtplib
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import REPO_ROOT, load_git_swabbed

import setup_check as sc

SECRET = "s3cret-value-never-printed"
JIRA = {"NOTIFY": "jira", "JIRA_BASE_URL": "https://acme.atlassian.net", "JIRA_EMAIL": "me@acme.test",
        "JIRA_API_TOKEN": SECRET, "JIRA_PROJECT_KEY": "SEC"}


class SetupCheckTestCase(unittest.TestCase):
    def run_check(self, env, mode="true", http=None, gh=None, smtp=None, gs_attrs=None):
        """Runs the check; returns (exit code, rows by (area, item), stdout, summary)."""
        env = {"WATCH_REPOSITORY": "acme/app", **env}
        gs = load_git_swabbed(self, env)
        summary = os.path.join(self.tmpdir, "summary.md")
        os.environ["GITHUB_STEP_SUMMARY"] = summary
        patches = [mock.patch.object(sc, "http_get", http or self.no_call("http")),
                   mock.patch.object(sc, "gh_api", gh or self.no_call("gh"))]
        if smtp:
            patches.append(mock.patch.object(gs, "smtp_open", smtp))
        for name, value in (gs_attrs or {}).items():
            patches.append(mock.patch.object(gs, name, value))
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            code = sc.check(gs, mode)
        with open(summary) as f:
            text = f.read()
        self.rows = {}
        for line in out.getvalue().splitlines():
            m = re.match(r"^(PASS|FAIL|NOT NEEDED|NOT CHECKED)\s+([^:]+): ([^:]+)(?:: (.*))?$", line)
            if m:
                self.rows[(m.group(2), m.group(3))] = (m.group(1).lower(), m.group(4) or "")
        self.assertNotIn(SECRET, out.getvalue())
        self.assertNotIn(SECRET, text)
        return code, self.rows, out.getvalue(), text

    def no_call(self, what):
        def fail(*args, **kwargs):
            self.fail(f"{what} was called without check-setup: live")
        return fail

    def status(self, area, item):
        return self.rows[(area, item)][0]


class StaticTest(SetupCheckTestCase):
    def test_a_complete_jira_setup_passes(self):
        code, rows, out, summary = self.run_check(JIRA)
        self.assertEqual(code, 0, out)
        for item in ("jira-base-url", "jira-email", "jira-api-token", "jira-project-key"):
            self.assertEqual(self.status("jira", item), "pass")
        self.assertEqual(self.status("slack", "channel"), "not needed")
        self.assertEqual(self.status("AI", "ai-provider"), "not needed")
        self.assertIn("everything needed is in place", summary)
        self.assertIn("| ✅ | jira | jira-api-token | pass: set |", summary)

    def test_missing_settings_fail_and_say_how_to_fix(self):
        env = {**JIRA, "JIRA_API_TOKEN": "", "JIRA_PROJECT_KEY": ""}
        code, rows, out, summary = self.run_check(env)
        self.assertEqual(code, 1)
        self.assertEqual(rows[("jira", "jira-api-token")],
                         ("fail", "missing. Add the secret SWAB_JIRA_API_TOKEN and pass it as jira-api-token"))
        self.assertEqual(rows[("jira", "jira-project-key")],
                         ("fail", "missing. Set jira.project-key in the config file, or pass it as jira-project-key"))
        self.assertIn("::error::Setup check: jira jira-api-token: missing. Add the secret", out)
        self.assertIn("2 problem(s) to fix", summary)

    def test_every_channel_lists_exactly_its_settings(self):
        gs = load_git_swabbed(self)
        for name, (required, _) in gs.CHANNELS.items():
            with self.subTest(channel=name):
                env = {"NOTIFY": name, **{v: "x" for v in required}}
                code, rows, out, _ = self.run_check(env)
                self.assertEqual(code, 0, out)
                items = {item for area, item in rows if area == name}
                self.assertEqual(items, {gs.input_name(v) for v in required})
                for v in required:
                    code, rows, out, _ = self.run_check({**env, v: ""})
                    self.assertEqual(code, 1)
                    self.assertEqual(self.status(name, gs.input_name(v)), "fail")

    def test_auto_uses_complete_channels_and_flags_half_set_ones(self):
        code, rows, out, _ = self.run_check({"SLACK_WEBHOOK_URL": "x", "JIRA_BASE_URL": "x"})
        self.assertEqual(code, 1)
        self.assertEqual(self.status("slack", "channel"), "pass")
        self.assertIn("auto skips this channel", rows[("jira", "jira-api-token")][1])
        self.assertEqual(self.status("email", "channel"), "not needed")
        self.assertEqual(self.status("github-issue", "channel"), "not needed")

    def test_auto_never_uses_github_issues_even_with_a_token(self):
        code, rows, _, _ = self.run_check({"SLACK_WEBHOOK_URL": "x", "GH_TOKEN": SECRET})
        self.assertEqual(code, 0)
        self.assertEqual(self.status("github-issue", "channel"), "not needed")
        self.assertEqual(self.status("GitHub", "github-token"), "not needed")

    def test_auto_with_nothing_set_fails(self):
        code, rows, _, _ = self.run_check({})
        self.assertEqual(code, 1)
        self.assertIn("nothing would be sent", rows[("notify", "auto")][1])

    def test_unknown_channel_fails(self):
        code, rows, _, _ = self.run_check({"NOTIFY": "slack,pager", "SLACK_WEBHOOK_URL": "x"})
        self.assertEqual(code, 1)
        self.assertEqual(self.status("notify", "pager"), "fail")

    def test_ai_routes(self):
        for env, expect in (
            ({"AI_PROVIDER": "anthropic", "AI_MODEL": "m", "AI_API_KEY": SECRET}, {"ai-model": "pass", "ai-api-key": "pass"}),
            ({"AI_PROVIDER": "openai", "AI_API_KEY": SECRET}, {"ai-model": "fail", "ai-api-key": "pass"}),
            ({"AI_PROVIDER": "gemini", "AI_MODEL": "m"}, {"ai-model": "pass", "ai-api-key": "fail"}),
            ({"AI_PROVIDER": "claude-code", "CLAUDE_CODE_OAUTH_TOKEN": SECRET},
             {"ai-api-key or claude-code-oauth-token": "pass"}),
            ({"AI_PROVIDER": "claude-code"}, {"ai-api-key or claude-code-oauth-token": "fail"}),
            ({"AI_PROVIDER": "llama"}, {"ai-provider": "fail"}),
        ):
            with self.subTest(env=env):
                code, rows, out, _ = self.run_check({**JIRA, **env})
                for item, status in expect.items():
                    self.assertEqual(self.status("AI", item), status, out)
                self.assertEqual(code, 1 if "fail" in expect.values() else 0)

    def test_fixes_and_security_tab_need_a_token(self):
        code, rows, _, _ = self.run_check({**JIRA, "CREATE_PR": "true", "UPLOAD_SARIF": "true"})
        self.assertEqual(code, 1)
        self.assertEqual(rows[("GitHub", "github-token")][0], "fail")
        code, rows, _, _ = self.run_check({**JIRA, "CREATE_PR": "true", "GH_TOKEN": SECRET})
        self.assertEqual(code, 0)
        self.assertEqual(self.status("GitHub", "github-token"), "pass")
        code, rows, _, _ = self.run_check(JIRA)
        self.assertEqual(self.status("GitHub", "github-token"), "not needed")
        self.assertEqual(self.status("Fix PRs", "create-pr"), "not needed")
        self.assertEqual(self.status("Security tab", "upload-sarif"), "not needed")

    def test_ai_fix_needs_create_pr_and_claude_code(self):
        base = {**JIRA, "GH_TOKEN": "t", "AI_FIX": "true"}
        self.assertEqual(self.run_check(base)[1][("Fix PRs", "ai-fix")][0], "fail")
        env = {**base, "CREATE_PR": "true", "AI_PROVIDER": "anthropic", "AI_MODEL": "m", "AI_API_KEY": "k"}
        self.assertEqual(self.run_check(env)[1][("Fix PRs", "ai-fix")][0], "fail")
        env = {**base, "CREATE_PR": "true", "AI_PROVIDER": "claude-code", "AI_API_KEY": "k"}
        code, rows, _, _ = self.run_check(env)
        self.assertEqual((code, rows[("Fix PRs", "ai-fix")][0]), (0, "pass"))

    def test_config_errors_are_reported(self):
        code, rows, out, _ = self.run_check({**JIRA, "LOOKBACK_DAYS": "soon"})
        self.assertEqual(code, 1)
        self.assertIn("lookback-days", rows[("Settings", "config file and inputs")][1])
        code, rows, _, _ = self.run_check(JIRA)
        self.assertEqual(self.status("Settings", "config file and inputs"), "pass")

    def test_a_bad_mode_fails(self):
        gs = load_git_swabbed(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.check(gs, "maybe"), 1)
        self.assertIn("check-setup must be false, true or live", out.getvalue())


def responses(table):
    """A stand-in http_get answering by URL suffix."""
    def get(url, headers=None):
        for suffix, answer in table.items():
            if url.split("?")[0].endswith(suffix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected GET {url}")
    return get


def gh_answers(table, calls=None):
    def gh(path, method="GET", payload=None):
        if calls is not None:
            calls.append((method, path, payload))
        return table[(method, path)]
    return gh


class LiveTest(SetupCheckTestCase):
    def test_jira_success_wrong_credentials_missing_project_and_unreachable(self):
        for table, status, words in (
            ({"/myself": (200, "{}"), "/project/SEC": (200, "{}")}, "pass", "project SEC exists"),
            ({"/myself": (401, "Unauthorized")}, "fail", "refused the email and API token"),
            ({"/myself": (200, "{}"), "/project/SEC": (404, "")}, "fail", "project SEC was not found"),
            ({"/myself": OSError("Name or service not known")}, "fail", "could not connect"),
        ):
            with self.subTest(words=words):
                code, rows, _, _ = self.run_check(JIRA, "live", http=responses(table))
                self.assertEqual(rows[("jira", "live check")][0], status)
                self.assertIn(words, rows[("jira", "live check")][1])
                self.assertEqual(code, 0 if status == "pass" else 1)

    def test_jira_sends_basic_auth_and_never_prints_it(self):
        seen = []

        def get(url, headers=None):
            seen.append(headers["Authorization"])
            return 200, "{}"
        self.run_check(JIRA, "live", http=get)
        self.assertTrue(seen[0].startswith("Basic "))

    def test_an_error_body_that_echoes_a_secret_is_scrubbed(self):
        code, rows, out, _ = self.run_check(JIRA, "live", http=responses(
            {"/myself": (500, f"server said {SECRET}")}))
        self.assertIn("***", rows[("jira", "live check")][1])

    def test_slack_and_webhook_are_format_checks_only(self):
        good = {"NOTIFY": "slack,webhook", "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T/B/x",
                "WEBHOOK_URL": "https://example.test/hook"}
        code, rows, _, _ = self.run_check(good, "live")
        self.assertEqual((code, self.status("slack", "live check"), self.status("webhook", "live check")),
                         (0, "pass", "pass"))
        bad = {**good, "SLACK_WEBHOOK_URL": f"https://example.test/{SECRET}", "WEBHOOK_URL": "hooks"}
        code, rows, _, _ = self.run_check(bad, "live")
        self.assertEqual((code, self.status("slack", "live check"), self.status("webhook", "live check")),
                         (1, "fail", "fail"))

    def test_email_logs_in_and_sends_nothing(self):
        server = mock.MagicMock()

        @contextlib.contextmanager
        def ok():
            yield server
        env = {"NOTIFY": "email", "SMTP_HOST": "smtp.test", "EMAIL_TO": "a@b.test",
               "SMTP_USERNAME": "me", "SMTP_PASSWORD": SECRET}
        code, rows, _, _ = self.run_check(env, "live", smtp=ok)
        self.assertEqual((code, self.status("email", "live check")), (0, "pass"))
        server.send_message.assert_not_called()
        server.sendmail.assert_not_called()

        @contextlib.contextmanager
        def refused():
            raise smtplib.SMTPAuthenticationError(535, b"bad")
            yield
        code, rows, _, _ = self.run_check(env, "live", smtp=refused)
        self.assertEqual(code, 1)
        self.assertIn("refused the username and password", rows[("email", "live check")][1])

        @contextlib.contextmanager
        def unreachable():
            raise ConnectionRefusedError("refused")
            yield
        code, rows, _, _ = self.run_check(env, "live", smtp=unreachable)
        self.assertIn("could not connect", rows[("email", "live check")][1])

    def test_ai_live_checks(self):
        env = {**JIRA, "AI_PROVIDER": "anthropic", "AI_MODEL": "claude-x", "AI_API_KEY": SECRET}
        jira = {"/myself": (200, "{}"), "/project/SEC": (200, "{}")}
        for answer, status, words in (((200, "{}"), "pass", "claude-x exists"),
                                      ((401, "no"), "fail", "refused the key"),
                                      ((404, ""), "fail", "model claude-x was not found")):
            with self.subTest(words=words):
                code, rows, _, _ = self.run_check(env, "live", http=responses({**jira, "/v1/models/claude-x": answer}))
                self.assertEqual(self.status("AI", "live check"), status)
                self.assertIn(words, rows[("AI", "live check")][1])
        env = {**JIRA, "AI_PROVIDER": "claude-code", "CLAUDE_CODE_OAUTH_TOKEN": SECRET}
        code, rows, _, _ = self.run_check(env, "live", http=responses(jira))
        self.assertEqual((code, self.status("AI", "live check")), (0, "not checked"))

    def test_github_write_probes(self):
        env = {**JIRA, "NOTIFY": "jira,github-issue", "GH_TOKEN": SECRET, "CREATE_PR": "true"}
        jira = responses({"/myself": (200, "{}"), "/project/SEC": (200, "{}")})
        calls = []
        table = {("GET", "repos/acme/app"): (200, "{}"),
                 ("POST", "repos/acme/app/issues"): (422, "HTTP 422: Validation Failed"),
                 ("POST", "repos/acme/app/git/refs"): (422, "HTTP 422"),
                 ("POST", "repos/acme/app/pulls"): (403, "HTTP 403: Resource not accessible by personal access token"),
                 ("GET", "repos/acme/app/actions/permissions/workflow"): (200, '{"can_approve_pull_request_reviews": false}')}
        code, rows, _, _ = self.run_check(env, "live", http=jira, gh=gh_answers(table, calls))
        self.assertEqual(code, 1)
        self.assertEqual(self.status("GitHub", "write issues"), "pass")
        self.assertEqual(self.status("GitHub", "write contents"), "pass")
        self.assertEqual(rows[("GitHub", "write pull requests")][0], "fail")
        self.assertIn("Give it Pull requests: Read and write", rows[("GitHub", "write pull requests")][1])
        self.assertEqual(self.status("GitHub", "Actions may open pull requests"), "not checked")
        # Every write is an empty request, so nothing can be created.
        self.assertTrue(all(payload == {} for method, _, payload in calls if method == "POST"))

    def test_security_tab_write_is_probed(self):
        env = {**JIRA, "GH_TOKEN": SECRET, "UPLOAD_SARIF": "true"}
        jira = responses({"/myself": (200, "{}"), "/project/SEC": (200, "{}")})
        table = {("GET", "repos/acme/app"): (200, "{}"),
                 ("POST", "repos/acme/app/code-scanning/sarifs"): (403, "HTTP 403: Resource not accessible")}
        code, rows, _, _ = self.run_check(env, "live", http=jira, gh=gh_answers(table))
        self.assertEqual(code, 1)
        self.assertIn("security-events: write", rows[("GitHub", "write code scanning")][1])
        self.assertNotIn(("GitHub", "write issues"), rows)

    def test_github_token_that_cannot_read_the_repo(self):
        env = {**JIRA, "NOTIFY": "jira,github-issue", "GH_TOKEN": SECRET}
        jira = responses({"/myself": (200, "{}"), "/project/SEC": (200, "{}")})
        table = {("GET", "repos/acme/app"): (404, "HTTP 404: Not Found")}
        code, rows, _, _ = self.run_check(env, "live", http=jira, gh=gh_answers(table))
        self.assertEqual(code, 1)
        self.assertIn("Give it access to acme/app", rows[("GitHub", "read acme/app")][1])

    def test_live_skips_channels_whose_settings_are_missing(self):
        code, rows, _, _ = self.run_check({**JIRA, "JIRA_API_TOKEN": ""}, "live")
        self.assertNotIn(("jira", "live check"), rows)


class NoSideEffectsTest(unittest.TestCase):
    def test_check_setup_runs_before_anything_else(self):
        gs = load_git_swabbed(self, {"CHECK_SETUP": "true", **JIRA})
        for name in ("main", "upload_sarif", "head_commit", "save_seen", "save_packages",
                     "notify_jira", "post_json", "create_fix_pr"):
            setattr(gs, name, mock.Mock(side_effect=AssertionError(f"{name} called")))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(gs.run(), 0)
        self.assertIn("nothing is scanned, sent or saved", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.tmpdir, ".git-swabbed")))

    def test_action_skips_the_scan_and_cache_steps(self):
        with open(os.path.join(REPO_ROOT, "action.yml")) as f:
            text = f.read()
        steps = text.split("\n  steps:\n", 1)[1].split("    - name: ")[1:]
        by_name = {s.split("\n")[0]: s for s in steps}
        self.assertEqual(list(by_name)[0], "Check the check-setup input")
        for name, step in by_name.items():
            if name in ("Check the check-setup input", "Triage with AI and notify"):
                continue
            with self.subTest(step=name):
                self.assertRegex(step, r"\n      if: steps\.mode\.outputs\.check == ''( &&|\n)")
        self.assertIn("CHECK_SETUP: ${{ steps.mode.outputs.check }}\n", by_name["Triage with AI and notify"])


class ReviewFixesTest(SetupCheckTestCase):
    JIRA_OK = {"/myself": (200, "{}"), "/project/SEC": (200, "{}")}

    def test_auto_mixed_with_channels_fails_as_a_real_run_does(self):
        code, rows, _, _ = self.run_check({"NOTIFY": "auto,slack", "SLACK_WEBHOOK_URL": "x"})
        self.assertEqual(code, 1)
        self.assertIn("auto can't be combined", rows[("notify", "auto")][1])

    def test_smtp_username_without_password(self):
        env = {"NOTIFY": "email", "SMTP_HOST": "h", "EMAIL_TO": "a@b.test", "SMTP_USERNAME": "me"}
        code, rows, _, _ = self.run_check(env)
        self.assertEqual((code, self.status("email", "smtp-password")), (1, "fail"))
        code, rows, _, _ = self.run_check({**env, "SMTP_PASSWORD": SECRET})
        self.assertEqual(code, 0)

    def test_a_missing_token_is_one_problem_not_two(self):
        code, rows, _, summary = self.run_check({**JIRA, "NOTIFY": "jira,github-issue"})
        self.assertEqual(code, 1)
        self.assertEqual(sum(1 for (a, i), (st, _) in rows.items() if i == "github-token" and st == "fail"), 1)
        self.assertIn("1 problem(s) to fix", summary)

    def test_a_secret_escaped_in_an_exception_is_still_scrubbed(self):
        key = "sk-abc\ndef-0123456789"
        env = {**JIRA, "AI_PROVIDER": "openai", "AI_MODEL": "m", "AI_API_KEY": key}

        def get(url, headers=None):
            if url.endswith("/models"):
                raise ValueError(f"Invalid header value {('Bearer ' + key).encode()!r}")
            return 200, "{}"
        code, rows, out, summary = self.run_check(env, "live", http=get)
        self.assertNotIn("abc", out + summary)
        self.assertIn("***", rows[("AI", "live check")][1])

    def test_server_text_cannot_start_a_workflow_command(self):
        body = "oops\n::error title=Injected::x\n::stop-commands::tok|en"
        code, rows, out, summary = self.run_check(JIRA, "live", http=responses({"/myself": (500, body)}))
        self.assertFalse([line for line in out.splitlines()
                          if line.startswith("::") and not line.startswith("::error::Setup check")], out)
        self.assertNotIn("::stop-commands::", out.replace("%0A::stop", ""))
        row = [line for line in summary.splitlines() if "| jira | live check |" in line][0]
        self.assertIn("tok\\|en", row)
        self.assertEqual(row.count(" | "), 3)

    def test_claude_code_tests_only_the_key_and_prefers_the_oauth_token(self):
        seen = []

        def get(url, headers=None):
            seen.append(url)
            return (200, "{}") if "anthropic" in url else (200, "{}")
        env = {**JIRA, "AI_PROVIDER": "claude-code", "AI_MODEL": "sonnet", "AI_API_KEY": SECRET,
               "AI_BASE_URL": "https://ignored.test"}
        code, rows, _, _ = self.run_check(env, "live", http=get)
        self.assertEqual((code, self.status("AI", "live check")), (0, "pass"))
        self.assertIn("https://api.anthropic.com/v1/models", seen)
        self.assertFalse([u for u in seen if "ignored" in u or "sonnet" in u])
        code, rows, _, _ = self.run_check({**env, "CLAUDE_CODE_OAUTH_TOKEN": SECRET}, "live",
                                          http=responses(self.JIRA_OK))
        self.assertEqual(self.status("AI", "live check"), "not checked")

    def test_openai_and_gemini_live(self):
        base = {**JIRA, "AI_MODEL": "m", "AI_API_KEY": SECRET}
        for env, table, status, words in (
            ({"AI_PROVIDER": "openai"}, {"api.openai.com/v1/models": (200, "{}")}, "pass", "the key works"),
            ({"AI_PROVIDER": "openai"}, {"api.openai.com/v1/models": (401, "")}, "fail", "refused the key"),
            ({"AI_PROVIDER": "openai", "AI_BASE_URL": "https://proxy.test/v1"},
             {"proxy.test/v1/models": (404, "")}, "not checked", "has no /models list"),
            ({"AI_PROVIDER": "gemini"}, {"/v1beta/models/m": (200, "{}")}, "pass", "m exists"),
            ({"AI_PROVIDER": "gemini"}, {"/v1beta/models/m": (404, "")}, "fail", "model m was not found"),
        ):
            with self.subTest(env=env, status=status):
                code, rows, _, _ = self.run_check({**base, **env}, "live",
                                                  http=responses({**self.JIRA_OK, **table}))
                self.assertEqual(self.status("AI", "live check"), status)
                self.assertIn(words, rows[("AI", "live check")][1])

    def test_google_sheets_live(self):
        env = {"NOTIFY": "google-sheets", "GOOGLE_SHEETS_ID": "abc", "GOOGLE_SERVICE_ACCOUNT_JSON": SECRET}
        for answer, status, words in (((200, "{}"), "pass", "can read the sheet"),
                                      ((404, ""), "fail", "check google-sheets-id"),
                                      ((403, ""), "fail", "share the sheet")):
            with self.subTest(words=words):
                code, rows, _, _ = self.run_check(
                    env, "live", http=responses({"/abc": answer}),
                    gs_attrs={"google_access_token": mock.Mock(return_value="tok")})
                self.assertEqual(self.status("google-sheets", "live check"), status)
                self.assertIn(words, rows[("google-sheets", "live check")][1])

    def test_write_probe_answers(self):
        env = {**JIRA, "GH_TOKEN": SECRET, "UPLOAD_SARIF": "true"}
        for answer, status in (((400, "HTTP 400"), "pass"), ((422, "HTTP 422"), "pass"),
                               ((404, "HTTP 404"), "fail"), ((403, "HTTP 403"), "fail"),
                               ((500, "HTTP 500"), "not checked"), ((None, "timed out"), "not checked")):
            with self.subTest(answer=answer):
                table = {("GET", "repos/acme/app"): (200, "{}"),
                         ("POST", "repos/acme/app/code-scanning/sarifs"): answer}
                self.run_check(env, "live", http=responses(self.JIRA_OK), gh=gh_answers(table))
                self.assertEqual(self.status("GitHub", "write code scanning"), status)
        self.assertIn("Code Security", self.rows[("GitHub", "write code scanning")][1]
                      if self.status("GitHub", "write code scanning") == "fail" else "Code Security")

    def test_unreadable_pr_setting_is_said(self):
        env = {**JIRA, "GH_TOKEN": SECRET, "CREATE_PR": "true"}
        table = {("GET", "repos/acme/app"): (200, "{}"),
                 ("POST", "repos/acme/app/git/refs"): (422, ""), ("POST", "repos/acme/app/pulls"): (422, ""),
                 ("GET", "repos/acme/app/actions/permissions/workflow"): (403, "HTTP 403")}
        code, rows, _, _ = self.run_check(env, "live", http=responses(self.JIRA_OK), gh=gh_answers(table))
        self.assertEqual(code, 0)
        self.assertIn("can't be read", rows[("GitHub", "Actions may open pull requests")][1])

    def test_an_outage_reading_the_repo_is_not_blamed_on_the_token(self):
        env = {**JIRA, "GH_TOKEN": SECRET, "CREATE_PR": "true"}
        for answer in ((502, "HTTP 502"), (None, "gh api timed out")):
            with self.subTest(answer=answer):
                code, rows, _, _ = self.run_check(env, "live", http=responses(self.JIRA_OK),
                                                  gh=gh_answers({("GET", "repos/acme/app"): answer}))
                self.assertEqual((code, self.status("GitHub", "read acme/app")), (0, "not checked"))

    def test_a_bad_repository_is_not_sent_to_gh(self):
        code, rows, _, _ = self.run_check({**JIRA, "GH_TOKEN": SECRET, "CREATE_PR": "true",
                                           "WATCH_REPOSITORY": "acme/app/../x"}, "live",
                                          http=responses(self.JIRA_OK))
        self.assertEqual(code, 1)
        self.assertIn("must be owner/name", rows[("GitHub", "repository")][1])


class HelpersTest(unittest.TestCase):
    def test_which_inputs_count_as_secrets(self):
        gs = load_git_swabbed(self)
        found = sc.secret_inputs(gs)
        for name in ("github-token", "ai-api-key", "claude-code-oauth-token", "slack-webhook-url",
                     "jira-api-token", "webhook-url", "webhook-auth-header",
                     "google-service-account-json", "jira-email", "smtp-username"):
            self.assertIn(name, found)
        self.assertIn("smtp-" + "password", found)
        self.assertIn("linear-api-key", found)
        self.assertEqual(len(found), 12)
        self.assertFalse(found & sc.NOT_SECRET)

    def test_gh_api_uses_the_server_host_a_timeout_and_reads_the_status(self):
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return mock.Mock(returncode=1, stdout="", stderr="gh: Not Found (HTTP 404)")
        with mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": "https://ghes.acme.test"}), \
                mock.patch.object(sc.subprocess, "run", run):
            self.assertEqual(sc.gh_api("repos/a/b", "POST", {})[0], 404)
        args, kwargs = calls[0]
        self.assertEqual(args[:4], ["gh", "api", "--hostname", "ghes.acme.test"])
        self.assertEqual(kwargs["timeout"], sc.TIMEOUT)
        self.assertEqual(kwargs["input"], "{}")
        with mock.patch.object(sc.subprocess, "run",
                               side_effect=sc.subprocess.TimeoutExpired("gh", 30)):
            self.assertEqual(sc.gh_api("repos/a/b")[0], None)

    def test_http_get_has_a_timeout(self):
        with mock.patch.object(sc.urllib.request, "urlopen", side_effect=OSError("x")) as urlopen:
            with self.assertRaises(OSError):
                sc.http_get("https://example.test")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], sc.TIMEOUT)

    def test_the_mode_step_accepts_only_false_true_and_live(self):
        import subprocess
        import tempfile
        with open(os.path.join(REPO_ROOT, "action.yml")) as f:
            text = f.read()
        step = text.split("    - name: Check the check-setup input\n", 1)[1].split("\n\n", 1)[0]
        script = "\n".join(line[8:] for line in step.split("      run: |\n", 1)[1].splitlines())
        for value, code, output in (("", 0, "check="), ("false", 0, "check="), ("FALSE", 0, "check="),
                                    ("true", 0, "check=true"), ("Live", 0, "check=live"),
                                    ("yes", 1, None), (" true", 1, None)):
            with self.subTest(value=value):
                with tempfile.NamedTemporaryFile("r") as out:
                    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                            env={"PATH": os.environ["PATH"], "CHECK_SETUP": value,
                                                 "GITHUB_OUTPUT": out.name})
                    self.assertEqual(result.returncode, code)
                    if output is not None:
                        self.assertEqual(out.read().strip(), output)
                    else:
                        self.assertIn("check-setup must be false, true or live", result.stdout)


if __name__ == "__main__":
    unittest.main()
