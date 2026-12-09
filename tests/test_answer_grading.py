import json
import unittest
from unittest.mock import Mock, patch

from career_agent.demo_adapters import DEMO_MATCHES, DEMO_PROFILE
from career_agent.interview import ManualImportSource
from career_agent.interview.engine import _feedback
from career_agent.interview.evaluator import FEEDBACK_LANGUAGE, LLMAnswerEvaluator

TEXT = """
Q: How would you validate a SQL query behind a weekly dashboard?
Type: technical
Source: Synthetic forum
URL: https://example.com/synthetic/1

Q: Tell me about a time you worked with messy data.
Type: behavioral
Source: Synthetic report
Citation: Notes, own interview
"""
TECH, STORY = ManualImportSource.from_text(TEXT).fetch("", "")
JOB = DEMO_MATCHES[0].job
FACTS = DEMO_PROFILE.facts
TECH_ASPECTS = {"specifics", "verification", "approach", "detail"}


def judged(aspects, **feedback):
    return {"aspects": aspects, "strengths": ["讲清了先比对总数再查重复的顺序。"],
            "gaps": ["没说清差异超过多少要处理。"], "suggestions": ["补一句你会设的阈值。"], **feedback}


class LLMGradingTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.enterContext(patch("career_agent.interview.evaluator.get_llm", return_value=self.client))
        self.grader = LLMAnswerEvaluator()

    def test_score_is_the_count_of_covered_aspects_not_the_models_number(self):
        aspects = {"specifics": True, "verification": True, "approach": False, "detail": False}
        self.client.complete_json.return_value = judged(aspects, score=4)
        result = self.grader.evaluate(TECH, ("I would compare totals with SQL.",), FACTS, JOB)
        self.assertEqual(result.score, 2)
        self.assertEqual(result.method, "ai")
        self.assertEqual(set(result.missing), {"approach", "detail"})
        self.assertIn("讲清了先比对总数再查重复的顺序。", result.strengths)
        self.assertIn("Graded by: AI", _feedback(result))

    def test_feedback_language_follows_the_page(self):
        self.client.complete_json.return_value = judged(dict.fromkeys(TECH_ASPECTS, True))
        self.grader.evaluate(TECH, ("I would compare totals with SQL.",), FACTS, JOB)
        self.assertIn("feedback in Simplified Chinese", self.client.complete_json.call_args.args[0])
        token = FEEDBACK_LANGUAGE.set("English")
        try:
            self.grader.evaluate(TECH, ("I would compare totals with SQL.",), FACTS, JOB)
        finally:
            FEEDBACK_LANGUAGE.reset(token)
        system = self.client.complete_json.call_args.args[0]
        self.assertIn("feedback in English", system)
        self.assertNotIn("Chinese that refers", system)

    def test_masks_contact_details_and_sends_no_cv_facts(self):
        self.client.complete_json.return_value = judged(dict.fromkeys(TECH_ASPECTS, True))
        self.grader.evaluate(TECH, ("Email me at amy@example.com or 9123 4567. I used SQL.",), FACTS, JOB)
        sent = json.loads(self.client.complete_json.call_args.args[1])
        self.assertNotIn("amy@example.com", sent["answer"])
        self.assertNotIn("9123 4567", sent["answer"])
        self.assertNotIn(FACTS[0].text, json.dumps(sent, ensure_ascii=False))
        self.assertEqual(set(sent["aspects"]), TECH_ASPECTS)

    def test_malformed_or_failed_model_answer_falls_back_to_rules(self):
        bad_answers = (
            judged({"specifics": True}),  # aspects missing
            judged({**dict.fromkeys(TECH_ASPECTS, True), "approach": "yes"}),  # not a boolean
            judged(dict.fromkeys(TECH_ASPECTS, True), strengths="good"),  # not a list
            TimeoutError(),
        )
        for bad in bad_answers:
            self.client.complete_json.side_effect = bad if isinstance(bad, Exception) else None
            self.client.complete_json.return_value = None if isinstance(bad, Exception) else bad
            result = self.grader.evaluate(TECH, ("I would compare totals with SQL.",), FACTS, JOB)
            self.assertEqual(result.method, "rules")

    def test_dont_know_and_no_model_use_rules_without_calling_the_model(self):
        result = self.grader.evaluate(STORY, ("不知道",), FACTS, JOB)
        self.assertEqual((result.method, result.declined), ("rules", True))
        with patch("career_agent.interview.evaluator.get_llm", return_value=None):
            result = self.grader.evaluate(STORY, ("I cleaned survey data in a team project.",), FACTS, JOB)
        self.assertEqual(result.method, "rules")
        self.client.complete_json.assert_not_called()
        self.assertNotIn("Graded by: AI", _feedback(result))

    def test_near_empty_answer_gets_one_message_without_calling_the_model(self):
        result = self.grader.evaluate(TECH, ("a",), FACTS, JOB)
        self.client.complete_json.assert_not_called()
        self.assertEqual((result.score, result.method), (0, "rules"))
        self.assertEqual(len(result.gaps) + len(result.suggestions), 2)
        self.assertEqual(set(result.missing), TECH_ASPECTS)  # a follow-up is still asked
