import json
import os
import unittest
from unittest.mock import Mock, patch

from career_agent.contracts import DraftLine, MaterialDraft
from career_agent.polishing import polish


class PolishTests(unittest.TestCase):
    def setUp(self):
        self.draft = MaterialDraft("j", (DraftLine("Assisted Jordan Tan with SQL.", ("F1",)),
                                         DraftLine("Prepared 3 reports.", ("F2",))), ())
        self.client = Mock()
        self.enterContext(patch("career_agent.polishing.get_llm", return_value=self.client))
        self.enterContext(patch("sys.stdin.isatty", return_value=False))
        self.enterContext(patch.dict(os.environ, CAREER_AGENT_ALLOW_MASKED_RESUME="1"))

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
        self.assertIn("line 2", result.pending_items[-1])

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
