"""Offline tests for ai_triage() with the API providers: the request it
sends, and how it handles a reply that stopped at the length limit."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import ClapClinicTestCase

FINDINGS = [{
    "key": "GHSA-jfh8-c2jp-5v3q|log4j-core", "id": "GHSA-jfh8-c2jp-5v3q",
    "package": "log4j-core", "installed_version": "2.14.1", "lockfile": "pom.xml",
    "severity": "CRITICAL", "known_exploited": True, "epss": 0.99,
}]

REPLY = "Verdict: urgent. Upgrade log4j-core to 2.17.1."


def anthropic_reply(stop_reason):
    return {"content": [{"type": "text", "text": REPLY}], "stop_reason": stop_reason}


def openai_reply(finish_reason):
    return {"choices": [{"message": {"content": REPLY}, "finish_reason": finish_reason}]}


def gemini_reply(finish_reason):
    return {"candidates": [{"content": {"parts": [{"text": REPLY}]}, "finishReason": finish_reason}]}


class AiTriageTest(ClapClinicTestCase):
    def triage(self, provider, reply):
        os.environ.update({"AI_PROVIDER": provider, "AI_MODEL": "some-model", "AI_API_KEY": "k"})
        sent = []

        def fake_post(url, payload, headers=None):
            sent.append(payload)
            return reply

        with mock.patch.object(self.cc, "post_json", fake_post), \
                mock.patch("builtins.print") as printed:
            text = self.cc.ai_triage(FINDINGS)
        warnings = [c.args[0] for c in printed.call_args_list
                    if c.args and str(c.args[0]).startswith("::warning::")]
        return text, sent[0], warnings

    def test_complete_replies_are_passed_on_unchanged(self):
        for provider, reply in [
            ("anthropic", anthropic_reply("end_turn")),
            ("openai", openai_reply("stop")),
            ("gemini", gemini_reply("STOP")),
        ]:
            with self.subTest(provider=provider):
                text, _, warnings = self.triage(provider, reply)
                self.assertEqual(text, REPLY)
                self.assertEqual(warnings, [])

    def test_replies_cut_at_the_length_limit_are_labelled(self):
        for provider, reply in [
            ("anthropic", anthropic_reply("max_tokens")),
            ("openai", openai_reply("length")),
            ("gemini", gemini_reply("MAX_TOKENS")),
        ]:
            with self.subTest(provider=provider):
                text, _, warnings = self.triage(provider, reply)
                self.assertEqual(text, f"{REPLY}\n\n{self.cc.AI_CUT_SHORT_NOTE}")
                self.assertEqual(len(warnings), 1)
                self.assertIn("cut short", warnings[0])

    def test_an_empty_cut_reply_is_just_the_note(self):
        reply = {"candidates": [{"content": {}, "finishReason": "MAX_TOKENS"}]}
        text, _, _ = self.triage("gemini", reply)
        self.assertEqual(text, self.cc.AI_CUT_SHORT_NOTE)

    def test_anthropic_request_has_room_beyond_the_word_limit(self):
        _, payload, _ = self.triage("anthropic", anthropic_reply("end_turn"))
        self.assertEqual(payload["max_tokens"], self.cc.AI_MAX_TOKENS)
        # 300 words is roughly 450 tokens; leave several times that.
        self.assertGreaterEqual(self.cc.AI_MAX_TOKENS, 4 * 450)

    def test_prompt_keeps_one_word_limit_and_groups_by_package(self):
        _, payload, _ = self.triage("anthropic", anthropic_reply("end_turn"))
        prompt = payload["messages"][0]["content"]
        self.assertIn("under 300 words in total", prompt)
        self.assertIn("grouped by package", prompt)
        # The old instruction asked for detail on every finding, which cannot
        # fit 30 findings into 300 words.
        self.assertNotIn("for each finding", prompt)
        self.assertIn("log4j-core", prompt)


if __name__ == "__main__":
    unittest.main()
