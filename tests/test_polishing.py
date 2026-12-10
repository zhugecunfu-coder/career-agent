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
            if purpose == "C: resume polish retry":  # only row 2 is retried, and overstated again
                return {"lines": [content[0].replace("Prepared", "Led production of")]}
            return {"1": True, "2": False} if purpose == "C: exaggeration audit" else {"2": False}
        self.client.complete_json.side_effect = complete
        result = polish(self.draft)
        self.assertEqual(result.resume[0], DraftLine("Supported Jordan Tan with SQL.", ("F1",)))
        self.assertEqual(result.resume[1], self.draft.resume[1])
        self.assertEqual(self.client.complete_json.call_count, 4)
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

    def test_rejected_line_gets_one_lighter_retry(self):
        def complete(system, user, *, purpose):
            content = json.loads(user)
            if purpose == "C: resume polish":
                return {"lines": [content[0].replace("Assisted", "Supported"), content[1].replace("Prepared", "Led production of")]}
            if purpose == "C: resume polish retry":
                self.assertEqual(len(content), 1)
                return {"lines": [content[0].replace("Prepared", "Produced")]}
            return {"1": True, "2": False} if purpose == "C: exaggeration audit" else {"2": True}
        self.client.complete_json.side_effect = complete
        result = polish(self.draft)
        self.assertEqual(result.resume[1].text, "Produced 3 reports.")
        self.assertFalse([i for i in result.pending_items if "第 2 条" in i])

    def test_line_returned_unchanged_is_not_counted_as_polished(self):
        from career_agent.ui import _materials_summary
        self.client.complete_json.side_effect = lambda system, user, *, purpose: (
            {"lines": [x.replace("Prepared", "Produced") if i == 0 else x for i, x in enumerate(json.loads(user))]}
            if purpose == "C: resume polish" else {"1": True, "2": True}
        )
        result = polish(self.draft)
        self.assertEqual(result.resume, self.draft.resume)  # row 1 had no "Prepared"; row 2 came back as is
        self.assertIn("第 2 条原句已经清楚，没有改动。", result.pending_items[-1])
        self.assertNotIn("没有通过核实", " ".join(result.pending_items))
        self.assertEqual(_materials_summary(result), "整理了 2 条简历要点（未改写，保留原句），每条都标了经历依据")

    def test_rewrite_that_drops_a_limiting_word_is_not_used(self):
        # gpt-4o-mini sometimes turns "about 6 hours" into "6 hours" and the audit lets it pass.
        draft = MaterialDraft("j", (DraftLine("Cut report time from about 6 hours to 1 hour.", ("F1",)),
                                    DraftLine("Helped run models in R.", ("F2",))), ())
        self.client.complete_json.side_effect = lambda system, user, *, purpose: (
            {"lines": [x.replace("about ", "").replace("Helped run", "Ran") for x in json.loads(user)]}
            if purpose == "C: resume polish" else {"1": True, "2": True}
        )
        result = polish(draft)
        self.assertEqual(result.resume, draft.resume)
        self.assertIn("第 2 条", result.pending_items[-1])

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
