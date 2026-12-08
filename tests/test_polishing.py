import json
import os
import unittest
from unittest.mock import Mock, patch

from career_agent.contracts import DraftLine, MaterialDraft
from career_agent.polishing import NOTE_PREFIX, polish


class PolishTests(unittest.TestCase):
    def setUp(self):
        self.draft = MaterialDraft("j", (DraftLine("Assisted Jordan Tan with SQL.", ("F1",)),
                                         DraftLine("Prepared 3 reports.", ("F2",))), ())
        self.client = Mock()
        self.enterContext(patch("career_agent.polishing.get_llm", return_value=self.client))

    def test_mask_both_calls_and_revert_only_exaggeration(self):
        def complete(system, user, *, purpose):
            self.assertNotIn("Jordan Tan", user)
            content = json.loads(user)
            if purpose == "C: resume polish":
                return {"lines": [content[0].replace("Assisted", "Supported"), content[1].replace("Prepared", "Led production of")]}
            return {"1": True, "2": False}
        self.client.complete_json.side_effect = complete
        result = polish(self.draft)
        self.assertEqual(result.resume[0], DraftLine("Supported Jordan Tan with SQL.", ("F1",)))
        self.assertEqual(result.resume[1], self.draft.resume[1])
        self.assertEqual(self.client.complete_json.call_count, 2)
        self.assertTrue(result.pending_items[-1].startswith(NOTE_PREFIX))
        self.assertIn("第 2 条", result.pending_items[-1])

    def test_audit_timeout_and_ambiguous_verdict(self):
        for verdict in (TimeoutError(), {"1": "true"}):
            def complete(system, user, *, purpose):
                if purpose == "C: resume polish":
                    return {"lines": [x.replace("Prepared", "Created") for x in json.loads(user)]}
                if isinstance(verdict, Exception):
                    raise verdict
                return verdict
            self.client.complete_json.side_effect = complete
            self.assertEqual(polish(self.draft).resume, self.draft.resume)

    def test_polishes_from_a_terminal_without_asking_or_a_switch(self):
        # The web page is started from a terminal; polishing must not wait for typed input.
        self.client.complete_json.side_effect = lambda system, user, *, purpose: (
            {"lines": [x.replace("Prepared", "Produced") for x in json.loads(user)]}
            if purpose == "C: resume polish" else {"1": True, "2": True}
        )
        environ = {k: v for k, v in os.environ.items() if k != "CAREER_AGENT_ALLOW_MASKED_RESUME"}
        with patch.dict(os.environ, environ, clear=True), patch("sys.stdin.isatty", return_value=True), \
                patch("builtins.input", side_effect=AssertionError("polish asked for input")):
            result = polish(self.draft)
        self.assertEqual(result.resume[1].text, "Produced 3 reports.")

    def test_without_model_keeps_wording_and_says_why(self):
        with patch("career_agent.polishing.get_llm", return_value=None):
            result = polish(self.draft)
        self.assertEqual(result.resume, self.draft.resume)
        self.assertEqual(len(result.pending_items), 1)
        self.assertTrue(result.pending_items[0].startswith(NOTE_PREFIX))

    def test_malformed_model_answer_keeps_wording(self):
        self.client.complete_json.return_value = {"lines": "not a list"}
        result = polish(self.draft)
        self.assertEqual(result.resume, self.draft.resume)
        self.assertTrue(result.pending_items[-1].startswith(NOTE_PREFIX))
