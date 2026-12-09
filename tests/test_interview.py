import sqlite3
import unittest
from pathlib import Path

from career_agent.contracts import AdapterError, InterviewPrompt, QuestionSource
from career_agent.demo_adapters import DEMO_MATCHES, DEMO_PROFILE, DemoJobMatcher, DemoMaterials
from career_agent.interview import (
    ComplianceError, InterviewEngine, ManualImportError, ManualImportSource, PublicApiSource, QuestionBank,
)
from career_agent.storage import SQLiteHistory
from career_agent.workflow import CareerWorkflow

QUESTION_FILE = Path(__file__).resolve().parents[1] / "data" / "manual_questions.json"

TEXT = """
Q: How would you validate a SQL query behind a weekly dashboard?
Type: technical
Company: Example Retail Analytics
Source: Synthetic forum
URL: https://example.com/synthetic/1

Q: Tell me about a time you worked with messy data.
Type: behavioral
Company: Example Retail Analytics
Source: Synthetic report
Citation: Notes, own interview

Q: Why do you want this role?
Type: motivation
Company: Example Retail Analytics
Source: Synthetic report
Citation: Notes, own interview
"""
GOOD = ("First I would compare the dashboard totals with the source SQL table for the same week, then test "
        "the join and date boundaries on a sample. I'd count duplicate rows with group by and reconcile "
        "the total, which showed a 2% gap that I would investigate.")


def make_workflow(reports):
    bank = QuestionBank([ManualImportSource.from_text(TEXT)])
    engine = InterviewEngine(bank, question_count=3, report_sink=lambda *args: reports.append(args))
    workflow = CareerWorkflow(DemoJobMatcher(), DemoMaterials(), engine, SQLiteHistory(sqlite3.connect(":memory:")))
    workflow.confirm_profile(DEMO_PROFILE)
    workflow.search()
    workflow.select_job(DEMO_MATCHES[0].job.job_id)
    return workflow, engine


class InterviewTests(unittest.TestCase):
    def test_manual_import_requires_provenance(self):
        with self.assertRaises(ManualImportError):
            ManualImportSource.from_text("Q: A question without a source\nType: technical")
        with self.assertRaises(ManualImportError):  # platform but no URL or citation
            ManualImportSource.from_text("Q: x\nType: technical\nSource: Somewhere")

    def test_first_question_carries_its_source_label(self):
        workflow, _ = make_workflow([])
        prompt = workflow.start_interview()
        self.assertIs(prompt.source_kind, QuestionSource.COMPANY)
        self.assertEqual(prompt.source_label, "Synthetic forum, manually imported")

    def test_blocked_host_is_refused(self):
        with self.assertRaises(ComplianceError):
            PublicApiSource("g", "https://www.glassdoor.com/{company}/{role}", lambda *a: [], terms_reviewed=True)
        with self.assertRaises(ComplianceError):
            PublicApiSource("x", "https://api.example.org/{company}", lambda *a: [], terms_reviewed=False)

    def test_vague_answers_hit_the_follow_up_cap(self):
        reports = []
        workflow, _ = make_workflow(reports)
        first = workflow.start_interview()
        self.assertIs(first.source_kind, QuestionSource.COMPANY)
        turns = 0
        while True:
            turns += 1
            self.assertLessEqual(turns, 9)
            if workflow.answer_interview("it depends").assessment.follow_up is None:
                break
        self.assertEqual(turns, 9)  # 3 questions x (1 answer + 2 follow-ups)
        self.assertEqual(len(reports), 1)
        self.assertEqual(len(reports[0][2]["questions"]), 3)

    def test_strong_answer_moves_on_without_follow_up(self):
        workflow, _ = make_workflow([])
        workflow.start_interview()
        assessment = workflow.answer_interview(GOOD).assessment
        self.assertTrue(assessment.follow_up.startswith("Question 2/3"))

    def test_stale_prompt_is_rejected(self):
        workflow, engine = make_workflow([])
        workflow.start_interview()
        stale = InterviewPrompt(DEMO_MATCHES[0].job.job_id, "something else", QuestionSource.GENERAL)
        from career_agent.contracts import TargetContext
        context = TargetContext(DEMO_PROFILE, DEMO_MATCHES[0].job)
        with self.assertRaises(AdapterError):
            engine.assess(context, stale, "answer")

    def test_question_type_spelling_variants_are_accepted(self):
        records = ManualImportSource.from_text(
            "Q: Why this company?\nType: motivational\nSource: Synthetic report\nCitation: Notes\n\n"
            "Q: Tell me about a conflict.\nType: Behavioural\nSource: Synthetic report\nCitation: Notes"
        ).fetch("", "")
        self.assertEqual([str(r.dimension) for r in records], ["motivation", "behavioral"])

    def test_team_question_bank_loads(self):
        # The app loads this file at start-up; one bad record stops the whole team module.
        source = ManualImportSource.from_json(QUESTION_FILE)
        records = source.fetch("", "")
        self.assertTrue(records)
        for record in records:
            self.assertTrue(record.source.url or record.source.citation, record.text)


if __name__ == "__main__":
    unittest.main()