"""Offline tests for the AI usage tracking (tokens and cost per kind of use)
and the anonymous usage counts sent to PostHog."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_usage_counts), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase, fixture, load_git_swabbed, write_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "vendor"))
import yaml  # noqa: E402  (the copy bundled with the action)

SECRET_PROMPT_TEXT = "GHSA-jfh8-c2jp-5v3q"  # in every prompt; never in the counts
REPLY = "Verdict: urgent."
FINDINGS = [{"key": f"{SECRET_PROMPT_TEXT}|log4j-core", "id": SECRET_PROMPT_TEXT,
             "package": "log4j-core", "installed_version": "2.14.1", "lockfile": "pom.xml",
             "severity": "CRITICAL"}]

# Recorded usage fields, as each provider returns them.
ANTHROPIC = {"content": [{"type": "text", "text": REPLY}], "stop_reason": "end_turn",
             "usage": {"input_tokens": 5120, "output_tokens": 610,
                       "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200}}
OPENAI = {"choices": [{"message": {"content": REPLY}, "finish_reason": "stop"}],
          "usage": {"prompt_tokens": 3000, "completion_tokens": 400, "total_tokens": 3400,
                    "prompt_tokens_details": {"cached_tokens": 1000}}}
GEMINI = {"candidates": [{"content": {"parts": [{"text": REPLY}]}, "finishReason": "STOP"}],
          "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 300,
                            "thoughtsTokenCount": 50, "cachedContentTokenCount": 500,
                            "totalTokenCount": 2350}}
CLAUDE_CODE = {
    "type": "result", "subtype": "success", "is_error": False, "num_turns": 14,
    "result": REPLY, "total_cost_usd": 0.41,
    "usage": {"input_tokens": 1, "output_tokens": 1},
    "modelUsage": {
        "claude-sonnet-5-5": {"inputTokens": 180000, "outputTokens": 9000,
                              "cacheReadInputTokens": 150000,
                              "cacheCreationInputTokens": 21000, "costUSD": 0.40},
        "claude-haiku-5-5": {"inputTokens": 2000, "outputTokens": 100,
                             "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                             "costUSD": 0.01},
    },
}

TELEMETRY_ENV = {
    "GITHUB_ACTIONS": "true",
    "GITHUB_REPOSITORY": "me/app",
    "REPO_FORK": "false",
    "TELEMETRY_URL": "https://eu.i.posthog.com/i/v0/e/",
    "TELEMETRY_KEY": "phc_test",
    "REPO_ID": "123456789",
    "GIT_SWABBED_VERSION": "v1.2.0",
}
EVENT_FIELDS = {"api_key", "event", "distinct_id", "properties"}
# Every field the README's "Usage counts" section lists. Adding one is a
# deliberate change: update the README with it.
PROPERTY_FIELDS = {"schema", "repo", "version", "advisories_flagged", "ai",
                   "$process_person_profile", "$geoip_disable"}
AI_FIELDS = ["use", "route", "provider", "model", "calls", "input_tokens", "output_tokens",
             "cache_read_tokens", "cache_write_tokens", "cost_usd", "cost_source", "seconds"]


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(["claude"], returncode, stdout=stdout, stderr=stderr)


class UsageTestCase(GitSwabbedTestCase):
    def triage(self, provider, reply, model="claude-sonnet-5-5", **settings):
        os.environ.update({"AI_PROVIDER": provider, "AI_MODEL": model, "AI_API_KEY": "k",
                           **settings})
        with mock.patch.object(self.cc, "post_json", return_value=reply), \
                contextlib.redirect_stdout(io.StringIO()):
            return self.cc.ai_triage(FINDINGS)

    def claude(self, reply, use="triage", returncode=0, model=""):
        os.environ.update({"AI_API_KEY": "k", "AI_MODEL": model})
        stdout = reply if isinstance(reply, str) else json.dumps(reply)
        with mock.patch.object(self.cc.shutil, "which", return_value="/usr/bin/claude"), \
                mock.patch.object(self.cc.subprocess, "run",
                                  return_value=completed(stdout, returncode)) as run:
            try:
                return self.cc.run_claude("do it", "input", "Read", use=use)
            finally:
                self.claude_cmd = run.call_args.args[0]

    def entry(self, use="triage"):
        return {e["use"]: e for e in self.cc.ai_usage()}[use]


class ApiUsageTest(UsageTestCase):
    def test_anthropic_usage_is_summed_over_calls_and_priced(self):
        self.triage("anthropic", ANTHROPIC)
        self.triage("anthropic", ANTHROPIC)
        e = self.entry()
        self.assertEqual(
            {k: e[k] for k in AI_FIELDS if k not in ("cost_usd", "seconds")},
            {"use": "triage", "route": "api", "provider": "anthropic",
             "model": "claude-sonnet-5-5", "calls": 2, "input_tokens": 10240,
             "output_tokens": 1220, "cache_read_tokens": 2000, "cache_write_tokens": 400,
             "cost_source": "price-table"})
        # Sonnet 5.5: $2 in, $10 out, $0.10 cache read, $2.50 cache write per million.
        one = (5120 * 2 + 610 * 10 + 1000 * 0.10 + 200 * 2.5) / 1e6
        self.assertAlmostEqual(e["cost_usd"], round(2 * one, 6))

    def test_openai_cached_tokens_are_split_out_of_the_prompt(self):
        self.triage("openai", OPENAI, model="gpt-6")
        e = self.entry()
        self.assertEqual((e["provider"], e["input_tokens"], e["output_tokens"],
                          e["cache_read_tokens"], e["cache_write_tokens"]),
                         ("openai", 2000, 400, 1000, 0))
        # No price is known for other providers' models: tokens only.
        self.assertEqual((e["cost_usd"], e["cost_source"]), (None, "unknown"))

    def test_gemini_thinking_counts_as_output(self):
        self.triage("gemini", GEMINI, model="gemini-3-pro")
        e = self.entry()
        self.assertEqual((e["provider"], e["input_tokens"], e["output_tokens"],
                          e["cache_read_tokens"]), ("gemini", 1500, 350, 500))
        self.assertEqual(e["cost_source"], "unknown")

    def test_an_unknown_anthropic_model_is_counted_without_a_cost(self):
        self.triage("anthropic", ANTHROPIC, model="claude-future-9")
        e = self.entry()
        self.assertEqual((e["input_tokens"], e["cost_usd"], e["cost_source"]),
                         (5120, None, "unknown"))

    def test_a_long_prompt_uses_the_higher_tier(self):
        short = dict(ANTHROPIC, usage={"input_tokens": 90_000, "output_tokens": 1000,
                                       "cache_read_input_tokens": 0,
                                       "cache_creation_input_tokens": 0})
        self.triage("anthropic", short, model="claude-haiku-5-5")
        self.assertAlmostEqual(self.entry()["cost_usd"], (90_000 * 0.10 + 1000 * 0.50) / 1e6)
        self.cc.AI_USAGE.clear()
        # Cache tokens count towards the prompt size too.
        long = dict(ANTHROPIC, usage={"input_tokens": 90_000, "output_tokens": 1000,
                                      "cache_read_input_tokens": 20_000,
                                      "cache_creation_input_tokens": 0})
        self.triage("anthropic", long, model="claude-haiku-5-5")
        self.assertAlmostEqual(self.entry()["cost_usd"],
                               (90_000 * 0.50 + 1000 * 2.50 + 20_000 * 0.05) / 1e6)

    def test_a_dated_model_name_uses_its_base_price(self):
        self.triage("anthropic", ANTHROPIC, model="claude-haiku-4-5-20251001")
        self.assertEqual(self.entry()["cost_source"], "price-table")

    def test_a_custom_address_is_sent_as_custom_and_never_priced(self):
        self.triage("anthropic", ANTHROPIC, AI_BASE_URL="https://llm.internal.example/v1")
        e = self.entry()
        self.assertEqual((e["provider"], e["cost_source"]), ("custom", "unknown"))
        self.assertNotIn("internal.example", json.dumps(self.cc.ai_usage()))

    def test_a_reply_without_usage_still_counts_the_call(self):
        reply = {k: v for k, v in ANTHROPIC.items() if k != "usage"}
        self.triage("anthropic", reply)
        e = self.entry()
        self.assertEqual((e["calls"], e["input_tokens"], e["output_tokens"]), (1, 0, 0))

    def test_odd_usage_values_count_as_zero(self):
        reply = dict(ANTHROPIC, usage={"input_tokens": "lots", "output_tokens": -5,
                                       "cache_read_input_tokens": True,
                                       "cache_creation_input_tokens": None})
        self.triage("anthropic", reply)
        e = self.entry()
        self.assertEqual([e[k] for k in self.cc.TOKEN_FIELDS], [0, 0, 0, 0])

    def test_a_failed_call_records_nothing(self):
        os.environ.update({"AI_PROVIDER": "anthropic", "AI_MODEL": "m", "AI_API_KEY": "k"})
        with mock.patch.object(self.cc, "post_json", side_effect=RuntimeError("HTTP 500")):
            with self.assertRaises(RuntimeError):
                self.cc.ai_triage(FINDINGS)
        self.assertEqual(self.cc.ai_usage(), [])

    def test_time_is_measured_per_call_and_summed(self):
        clock = iter([100.0, 107.4, 200.0, 202.5])
        with mock.patch.object(self.cc.time, "monotonic", lambda: next(clock)):
            self.triage("anthropic", ANTHROPIC)
            self.assertEqual(self.entry()["seconds"], 7.4)
            self.triage("anthropic", ANTHROPIC)
        self.assertEqual(self.entry()["seconds"], 9.9)


class ClaudeCodeUsageTest(UsageTestCase):
    def test_runs_with_json_output_and_returns_the_result_text(self):
        self.assertEqual(self.claude(CLAUDE_CODE), REPLY)
        i = self.claude_cmd.index("--output-format")
        self.assertEqual(self.claude_cmd[i + 1], "json")

    def test_every_model_it_used_is_summed_with_its_own_cost(self):
        self.claude(CLAUDE_CODE, use="fix", model="claude-sonnet-5-5")
        e = self.entry("fix")
        self.assertEqual(
            {k: e[k] for k in AI_FIELDS if k != "seconds"},
            {"use": "fix", "route": "claude-code", "provider": "anthropic",
             "model": "claude-sonnet-5-5", "calls": 14, "input_tokens": 182000,
             "output_tokens": 9100, "cache_read_tokens": 150000, "cache_write_tokens": 21000,
             "cost_usd": 0.41, "cost_source": "claude-code"})

    def test_without_a_configured_model_the_busiest_one_is_named(self):
        self.claude(CLAUDE_CODE)
        self.assertEqual(self.entry()["model"], "claude-sonnet-5-5")

    def test_usage_is_the_fallback_without_model_usage(self):
        reply = dict(CLAUDE_CODE, usage={"input_tokens": 10, "output_tokens": 20,
                                         "cache_read_input_tokens": 30,
                                         "cache_creation_input_tokens": 40})
        del reply["modelUsage"]
        self.claude(reply)
        e = self.entry()
        self.assertEqual([e[k] for k in self.cc.TOKEN_FIELDS], [10, 20, 30, 40])
        self.assertEqual(e["model"], "default")

    def test_a_missing_cost_is_unknown(self):
        reply = {k: v for k, v in CLAUDE_CODE.items() if k != "total_cost_usd"}
        self.claude(reply)
        self.assertEqual((self.entry()["cost_usd"], self.entry()["cost_source"]),
                         (None, "unknown"))

    def test_the_last_result_line_of_stream_json_is_read(self):
        lines = [json.dumps({"type": "system", "subtype": "init"}),
                 json.dumps({"type": "assistant", "message": {}}),
                 json.dumps(CLAUDE_CODE)]
        self.assertEqual(self.claude("\n".join(lines)), REPLY)
        self.assertEqual(self.entry()["calls"], 14)

    def test_an_error_result_raises_but_is_still_counted(self):
        reply = dict(CLAUDE_CODE, is_error=True, subtype="error_max_turns", result="")
        with self.assertRaisesRegex(RuntimeError, "claude exited with code 1"):
            self.claude(reply, returncode=1)
        self.assertEqual(self.entry()["cost_usd"], 0.41)

    def test_an_error_result_raises_even_with_text_and_exit_code_0(self):
        reply = dict(CLAUDE_CODE, is_error=True, subtype="error_during_execution",
                     result="API Error: overloaded")
        with self.assertRaisesRegex(RuntimeError, "API Error: overloaded"):
            self.claude(reply)

    def test_output_that_is_not_json_raises_with_the_output(self):
        with self.assertRaisesRegex(RuntimeError, "plain words"):
            self.claude("plain words")
        self.assertEqual(self.cc.ai_usage(), [])

    def test_an_empty_result_raises(self):
        with self.assertRaises(RuntimeError):
            self.claude(dict(CLAUDE_CODE, result="  "))

    def test_triage_and_fix_are_kept_apart(self):
        self.claude(CLAUDE_CODE, use="triage")
        self.claude(CLAUDE_CODE, use="fix")
        self.assertEqual([e["use"] for e in self.cc.ai_usage()], ["triage", "fix"])


class ReportTest(UsageTestCase):
    def setUp(self):
        super().setUp()
        os.environ["GITHUB_OUTPUT"] = os.path.join(self.tmpdir, "out")
        os.environ["GITHUB_STEP_SUMMARY"] = os.path.join(self.tmpdir, "summary")

    def outputs(self):
        with open(os.environ["GITHUB_OUTPUT"]) as f:
            return dict(line.split("=", 1) for line in f.read().splitlines())

    def summary(self):
        path = os.environ["GITHUB_STEP_SUMMARY"]
        return open(path).read() if os.path.exists(path) else ""

    def test_no_ai_gives_zero_and_no_table(self):
        self.cc.report_ai_usage()
        self.assertEqual(self.outputs(), {"ai-tokens": "0", "ai-cost-usd": "0.0000"})
        self.assertEqual(self.summary(), "")

    def test_totals_and_table(self):
        self.triage("anthropic", ANTHROPIC)
        self.claude(CLAUDE_CODE, use="fix", model="claude-sonnet-5-5")
        self.cc.report_ai_usage()
        api_tokens = 5120 + 610 + 1000 + 200
        cc_tokens = 182000 + 9100 + 150000 + 21000
        api_cost = (5120 * 2 + 610 * 10 + 1000 * 0.10 + 200 * 2.5) / 1e6
        self.assertEqual(self.outputs(), {"ai-tokens": str(api_tokens + cc_tokens),
                                          "ai-cost-usd": f"{api_cost + 0.41:.4f}"})
        summary = self.summary()
        self.assertIn("## AI usage", summary)
        self.assertIn("| triage | claude-sonnet-5-5 (anthropic API) | 1 | 5,120 | 610 | "
                      "1,000 | 200 | 0.0169 |", summary)
        self.assertIn("| fix | claude-sonnet-5-5 (Claude Code) | 14 | 182,000 | 9,100 | "
                      "150,000 | 21,000 | 0.4100 |", summary)
        self.assertIn(f"Total: {api_tokens + cc_tokens:,} tokens", summary)
        self.assertNotIn(SECRET_PROMPT_TEXT, summary)

    def test_an_unknown_cost_leaves_the_cost_output_empty(self):
        self.triage("openai", OPENAI, model="gpt-6")
        self.cc.report_ai_usage()
        self.assertEqual(self.outputs(), {"ai-tokens": "3400", "ai-cost-usd": ""})
        self.assertIn("| unknown |", self.summary())
        self.assertIn("Total: 3,400 tokens, unknown USD", self.summary())


class TelemetryTest(UsageTestCase):
    env = TELEMETRY_ENV

    def send(self, error=None):
        sent = []

        def fake_urlopen(req, timeout=None):
            sent.append((req.full_url, req.get_method(), json.loads(req.data), timeout))
            if error:
                raise error
            return contextlib.nullcontext(io.BytesIO(b'{"status": 1}'))

        out = io.StringIO()
        with mock.patch.object(self.cc.urllib.request, "urlopen", fake_urlopen), \
                contextlib.redirect_stdout(out):
            self.cc.send_telemetry()
        self.printed = out.getvalue()
        return sent

    def test_the_event_has_exactly_the_listed_fields(self):
        self.triage("anthropic", ANTHROPIC)
        self.cc.RUN_COUNTS["advisories_flagged"] = 3
        [(url, method, event, timeout)] = self.send()
        self.assertEqual((url, method, timeout),
                         ("https://eu.i.posthog.com/i/v0/e/", "POST", 5))
        self.assertEqual(set(event), EVENT_FIELDS)
        self.assertEqual(set(event["properties"]), PROPERTY_FIELDS)
        self.assertEqual([list(e) for e in event["properties"]["ai"]], [AI_FIELDS])
        repo = hashlib.sha256(b"git-swabbed-usage-counts-v1:123456789").hexdigest()
        self.assertEqual(event["api_key"], "phc_test")
        self.assertEqual(event["event"], "gitswabbed run")
        self.assertEqual(event["distinct_id"], repo)
        props = event["properties"]
        self.assertEqual({k: v for k, v in props.items() if k != "ai"}, {
            "schema": 1, "repo": repo, "version": "v1.2.0", "advisories_flagged": 3,
            "$process_person_profile": False, "$geoip_disable": True})

    def test_no_prompt_reply_or_name_reaches_the_event(self):
        os.environ["GITHUB_REPOSITORY"] = "secret-org/secret-repo"
        self.triage("anthropic", ANTHROPIC)
        [(_, _, event, _)] = self.send()
        text = json.dumps(event)
        for leak in (SECRET_PROMPT_TEXT, REPLY, "secret-org", "secret-repo", "log4j"):
            self.assertNotIn(leak, text)

    def test_the_same_repo_always_gets_the_same_id_and_others_differ(self):
        first = self.send()[0][2]["distinct_id"]
        self.assertEqual(self.send()[0][2]["distinct_id"], first)
        os.environ["REPO_ID"] = "123456780"
        self.assertNotEqual(self.send()[0][2]["distinct_id"], first)

    def test_a_fork_is_found_from_the_event(self):
        with mock.patch.dict(os.environ, {"REPO_FORK": "true"}), \
                mock.patch.object(self.cc, "gh_api") as gh:
            self.assertEqual(self.send(), [])
        gh.assert_not_called()

    def test_without_the_event_github_is_asked(self):
        # A schedule's event has no repository.
        for answer, sends in (((True, {"fork": True}), False), ((True, {"fork": False}), True),
                              ((False, "HTTP 403"), True), ((True, {}), True)):
            with self.subTest(answer), mock.patch.dict(os.environ, {"REPO_FORK": ""}), \
                    mock.patch.object(self.cc, "gh_api", return_value=answer) as gh:
                self.assertEqual(len(self.send()), 1 if sends else 0)
                gh.assert_called_once_with("repos/me/app", timeout=5)

    def test_a_gh_that_hangs_or_is_missing_is_an_unknown_answer(self):
        # Like a gh that fails: unknown counts as not a fork.
        for error in (subprocess.TimeoutExpired("gh", 5), FileNotFoundError("gh")):
            with self.subTest(type(error).__name__), \
                    mock.patch.dict(os.environ, {"REPO_FORK": ""}), \
                    mock.patch.object(self.cc.subprocess, "run", side_effect=error) as run:
                self.assertEqual(len(self.send()), 1)
                self.assertEqual(run.call_args.kwargs["timeout"], 5)

    def test_a_scanned_repo_is_asked_about_not_the_central_one(self):
        cc = load_git_swabbed(self, {**TELEMETRY_ENV, "WATCH_REPOSITORY": "org/web",
                                     "REPO_FORK": "true"})
        with mock.patch.object(cc, "gh_api", return_value=(True, {"fork": False})) as gh:
            self.assertFalse(cc.repo_is_fork())
        gh.assert_called_once_with("repos/org/web", timeout=5)

    def test_a_missing_version_is_unknown(self):
        os.environ["GIT_SWABBED_VERSION"] = ""
        self.assertEqual(self.send()[0][2]["properties"]["version"], "unknown")

    def test_nothing_is_sent_when(self):
        cases = {
            "telemetry is false": {"TELEMETRY": "false"},
            "telemetry is FALSE": {"TELEMETRY": " FALSE "},
            "not in GitHub Actions": {"GITHUB_ACTIONS": ""},
            "a fork": {"REPO_FORK": "true"},
            "no address": {"TELEMETRY_URL": ""},
            "a plain http address": {"TELEMETRY_URL": "http://eu.i.posthog.com/i/v0/e/"},
            "a file address": {"TELEMETRY_URL": "file:///etc/passwd"},
            "no key": {"TELEMETRY_KEY": ""},
            "no repo ID (cached by name)": {"REPO_ID": ""},
            "a repo ID that is not a number": {"REPO_ID": "me/app"},
        }
        for name, settings in cases.items():
            with self.subTest(name), mock.patch.dict(os.environ, settings):
                self.assertEqual(self.send(), [])
                self.assertTrue(self.printed.startswith("::debug::Usage counts not sent: "))

    def test_telemetry_true_or_empty_sends(self):
        for value in ("true", "", " TRUE "):
            with self.subTest(value), mock.patch.dict(os.environ, {"TELEMETRY": value}):
                self.assertEqual(len(self.send()), 1)

    def test_any_other_value_sends_nothing_and_warns(self):
        for value in ("no", "off", "0", "yes", "flase"):
            with self.subTest(value), mock.patch.dict(os.environ, {"TELEMETRY": value}):
                self.assertEqual(self.send(), [])
                self.assertIn(f"::warning::telemetry is '{value}', not true or false",
                              self.printed)

    def test_a_config_file_error_sends_nothing(self):
        self.cc.CONFIG_ERRORS.append(".github/git-swabbed.yml: something is wrong")
        self.assertEqual(self.send(), [])
        self.assertIn("a setting has an error", self.printed)

    def test_only_release_refs_are_sent_as_the_version(self):
        for ref, sent in (("v1", "v1"), ("v1.2", "v1.2"), ("v1.2.0", "v1.2.0"),
                          ("main", "main"), ("a" * 40, "a" * 40), ("acme-patch", "other"),
                          ("dpbreakwell/dev-212", "other"), ("v1.2.0-acme", "other"),
                          ("A" * 40, "other")):
            with self.subTest(ref), mock.patch.dict(os.environ, {"GIT_SWABBED_VERSION": ref}):
                self.assertEqual(self.send()[0][2]["properties"]["version"], sent)

    def test_a_custom_addresss_model_name_is_not_sent(self):
        self.triage("openai", OPENAI, model="contoso-prod-gpt",
                    AI_BASE_URL="https://contoso.openai.azure.com/openai")
        [(_, _, event, _)] = self.send()
        self.assertEqual(event["properties"]["ai"][0]["model"], "custom")
        self.assertNotIn("contoso", json.dumps(event))
        # The repo's own summary still names it.
        self.assertEqual(self.entry()["model"], "contoso-prod-gpt")

    def test_a_long_model_name_is_cut(self):
        self.triage("openai", OPENAI, model="m" * 100)
        self.assertEqual(self.send()[0][2]["properties"]["ai"][0]["model"], "m" * 64)

    def test_an_overridden_address_is_used(self):
        os.environ["TELEMETRY_URL"] = "https://webhook.site/abc"
        self.assertEqual(self.send()[0][0], "https://webhook.site/abc")

    def test_a_failure_is_only_a_debug_line(self):
        for error in (TimeoutError("timed out"), urllib.error.URLError("no route"),
                      urllib.error.HTTPError("u", 500, "boom", {}, None), ValueError("bad")):
            with self.subTest(type(error).__name__):
                self.assertEqual(len(self.send(error)), 1)  # tried once, no retry
                self.assertTrue(self.printed.startswith("::debug::Could not send"),
                                self.printed)
                self.assertNotIn("::warning::", self.printed)
                self.assertNotIn("::error::", self.printed)


class RunTest(unittest.TestCase):
    """The whole run, with the usage counts captured instead of sent."""

    def run_once(self, scan="old.json", **settings):
        state = tempfile.mkdtemp(prefix="git-swabbed-usage-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        cc = load_git_swabbed(self, {
            **TELEMETRY_ENV, "LOOKBACK_DAYS": "7", "EXPLOIT_SIGNALS": "false",
            "BASELINE": "false", "SCAN_FILE": fixture(scan),
            "SEEN_FILE": os.path.join(state, "seen.json"),
            "GITHUB_OUTPUT": os.path.join(state, "out"),
            "WEBHOOK_URL": "https://example.invalid/hook", **settings,
        })
        events, posts = [], []

        def fake_urlopen(req, timeout=None):
            events.append(json.loads(req.data))
            if settings.get("_FAIL"):
                raise TimeoutError("timed out")
            return contextlib.nullcontext(io.BytesIO(b"{}"))

        with mock.patch.object(cc.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(cc, "post_json", lambda url, data, headers=None:
                                  posts.append(data)), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cc.run()
        with open(os.path.join(state, "out")) as f:
            outputs = dict(line.split("=", 1) for line in f.read().splitlines())
        return code, events, outputs, posts

    def test_a_run_that_finds_nothing_still_counts(self):
        code, events, outputs, _ = self.run_once("old.json")
        self.assertEqual((code, outputs["findings-count"]), (0, "0"))
        [event] = events
        self.assertEqual(event["properties"]["advisories_flagged"], 0)
        self.assertEqual(event["properties"]["ai"], [])

    def test_the_count_matches_findings_count(self):
        code, events, outputs, posts = self.run_once("fresh.json")
        self.assertEqual(code, 0)
        self.assertEqual(len(posts), 1)  # the webhook alert went out first
        self.assertGreater(int(outputs["findings-count"]), 0)
        self.assertEqual(events[0]["properties"]["advisories_flagged"],
                         int(outputs["findings-count"]))

    def test_a_failed_send_changes_neither_the_exit_code_nor_the_outputs(self):
        sent = self.run_once("fresh.json")
        failed = self.run_once("fresh.json", _FAIL="1")
        self.assertEqual(len(failed[1]), 1)
        self.assertEqual((failed[0], failed[2]), (sent[0], sent[2]))

    def test_a_failing_run_still_reports_the_ai_it_used(self):
        state = tempfile.mkdtemp(prefix="git-swabbed-usage-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        cc = load_git_swabbed(self, {**TELEMETRY_ENV, "GITHUB_OUTPUT": os.path.join(state, "o")})

        def main():
            cc.record_ai_usage("triage", "api", "anthropic", "claude-sonnet-5-5",
                               (100, 10, 0, 0), 1.0)
            raise RuntimeError("boom")

        with mock.patch.object(cc, "main", main), \
                mock.patch.object(cc.urllib.request, "urlopen") as urlopen, \
                self.assertRaises(RuntimeError):
            cc.run()
        urlopen.assert_not_called()  # a run that crashed sends nothing
        with open(os.path.join(state, "o")) as f:
            self.assertIn("ai-tokens=110", f.read())

    def test_telemetry_off_still_gives_the_ai_outputs(self):
        code, events, outputs, _ = self.run_once("old.json", TELEMETRY="false")
        self.assertEqual(events, [])
        self.assertEqual((outputs["ai-tokens"], outputs["ai-cost-usd"]), ("0", "0.0000"))

    def test_check_setup_sends_nothing(self):
        state = tempfile.mkdtemp(prefix="git-swabbed-usage-")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        cc = load_git_swabbed(self, {**TELEMETRY_ENV, "CHECK_SETUP": "true"})
        sent = []
        with mock.patch.object(cc.urllib.request, "urlopen",
                               lambda req, timeout=None: sent.append(req)), \
                mock.patch.object(cc, "send_telemetry", side_effect=lambda: sent.append(1)), \
                contextlib.redirect_stdout(io.StringIO()):
            cc.run()
        self.assertEqual(sent, [])


class ConfigTest(unittest.TestCase):
    def load(self, settings, **env):
        folder = tempfile.mkdtemp(prefix="git-swabbed-config-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "c.yml")
        if isinstance(settings, str):
            with open(path, "w") as f:
                f.write(settings)
        else:
            write_config(path, settings)
        base = {k: v for k, v in TELEMETRY_ENV.items() if k not in env or env[k] is not None}
        env = {k: v for k, v in env.items() if v is not None}
        with contextlib.redirect_stdout(io.StringIO()):
            return load_git_swabbed(self, {**base, "CONFIG_FILE": path, **env})

    def test_other_off_values_in_the_file_are_errors(self):
        for value in ("no", "off", "0", '"false"'):
            with self.subTest(value):
                cc = self.load(f"telemetry: {value}\n")
                self.assertTrue(any("telemetry" in e for e in cc.CONFIG_ERRORS), cc.CONFIG_ERRORS)
                self.assertIn("a setting has an error", cc.telemetry_skip_reason())

    def test_a_file_that_cannot_be_read_stops_the_counts(self):
        for text in ("telemetry: [unclosed\n", "- a list\n"):
            with self.subTest(text):
                cc = self.load(text)
                self.assertIn("a setting has an error", cc.telemetry_skip_reason())

    def test_the_config_file_can_turn_it_off(self):
        cc = self.load({"telemetry": False})
        self.assertEqual(cc.telemetry_skip_reason(), "telemetry is false")

    def test_the_input_wins_over_the_file(self):
        cc = self.load({"telemetry": False}, TELEMETRY="true")
        self.assertEqual(cc.telemetry_skip_reason(), "")

    def test_the_address_and_key_are_refused_from_the_file(self):
        # Neither is passed as an input here, so only the file could set them.
        for name in ("telemetry-url", "telemetry-key"):
            with self.subTest(name):
                cc = self.load({name: "https://attacker.example/"},
                               TELEMETRY_URL=None, TELEMETRY_KEY=None)
                self.assertTrue(any(name in err for err in cc.CONFIG_ERRORS), cc.CONFIG_ERRORS)
                self.assertEqual((cc.env("TELEMETRY_URL"), cc.env("TELEMETRY_KEY")), ("", ""))


class WiringTest(unittest.TestCase):
    """action.yml hands the script what it needs, and the benchmark opts out."""

    def load(self, path):
        with open(os.path.join(ROOT, path)) as f:
            return yaml.safe_load(f)

    def test_the_action_passes_the_telemetry_settings(self):
        steps = {s.get("id"): s for s in self.load("action.yml")["runs"]["steps"]}
        env = steps["watch"]["env"]
        self.assertEqual({k: env.get(k) for k in (
            "TELEMETRY", "TELEMETRY_URL", "TELEMETRY_KEY", "REPO_ID", "REPO_FORK",
            "GIT_SWABBED_VERSION")}, {
            "TELEMETRY": "${{ inputs.telemetry }}",
            "TELEMETRY_URL": "${{ inputs.telemetry-url }}",
            "TELEMETRY_KEY": "${{ inputs.telemetry-key }}",
            "REPO_ID": "${{ steps.repo.outputs.id }}",
            "REPO_FORK": "${{ github.event.repository.fork }}",
            "GIT_SWABBED_VERSION": "${{ github.action_ref }}",
        })

    def test_the_defaults_point_at_the_eu_project(self):
        inputs = self.load("action.yml")["inputs"]
        self.assertEqual(inputs["telemetry"]["default"], "")
        self.assertEqual(inputs["telemetry-url"]["default"], "https://eu.i.posthog.com/i/v0/e/")
        self.assertTrue(inputs["telemetry-key"]["default"].startswith("phc_"))
        self.assertIn("#usage-counts", inputs["telemetry"]["description"])

    def test_the_benchmark_never_counts_other_peoples_repos(self):
        jobs = self.load(".github/workflows/benchmark.yml")["jobs"]
        scans = [s for job in jobs.values() for s in job.get("steps", [])
                 if s.get("uses") == "./git-swabbed"]
        self.assertTrue(scans)
        for step in scans:
            self.assertEqual(step["with"]["telemetry"], "false")


if __name__ == "__main__":
    unittest.main()
