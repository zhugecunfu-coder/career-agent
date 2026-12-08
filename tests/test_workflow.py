import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

from career_agent.contracts import (
    ApplicationStatus,
    DraftLine,
    InterviewAssessment,
    QuestionSource,
    ReviewStatus,
    TargetContext,
)
from career_agent.demo_adapters import (
    DEMO_MATCHES,
    DEMO_PROFILE,
    DemoInterviews,
    DemoJobMatcher,
    DemoMaterials,
)
from career_agent.interview import InterviewEngine, QuestionBank
from career_agent.storage import SQLiteHistory
from career_agent.workflow import CareerWorkflow, StepState, WorkflowError


RETAIL_JOB = DEMO_MATCHES[0].job
OPERATIONS_JOB = DEMO_MATCHES[1].job


class WorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        connection = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.matcher = DemoJobMatcher()
        self.materials = DemoMaterials()
        self.interviews = DemoInterviews()
        self.workflow = CareerWorkflow(
            self.matcher, self.materials, self.interviews, SQLiteHistory(connection)
        )

    def select_retail_job(self) -> None:
        self.workflow.confirm_profile(DEMO_PROFILE)
        self.workflow.search()
        self.workflow.select_job(RETAIL_JOB.job_id)

    def states(self) -> list[tuple[str, str, bool]]:
        return [(s.key, s.state.value, s.agent_can_start) for s in self.workflow.progress()]

    def test_progress_follows_the_selected_job(self) -> None:
        self.assertEqual(self.states()[:2], [("profile", "ready", False), ("job", "locked", False)])
        self.workflow.confirm_profile(DEMO_PROFILE)
        self.assertEqual(self.states()[1], ("job", "ready", True))
        self.workflow.search()
        self.assertEqual(self.states()[1:3], [("job", "started", False), ("materials", "locked", False)])
        self.workflow.select_job(RETAIL_JOB.job_id)
        self.assertEqual(self.states()[2:], [
            ("materials", "ready", True), ("interview", "ready", True), ("application", "ready", False),
        ])
        saved = self.workflow.generate_materials()
        self.workflow.start_interview()
        self.assertEqual(self.states()[2:4], [("materials", "started", False), ("interview", "started", False)])
        self.workflow.review_material(saved.material_id, ReviewStatus.APPROVED)
        self.workflow.track_application(ApplicationStatus.APPLIED)
        steps = self.workflow.progress()
        self.assertEqual([s.state for s in steps if s.key in ("materials", "application")], [StepState.DONE] * 2)
        self.workflow.select_job(OPERATIONS_JOB.job_id)  # a new job starts its own steps
        self.assertEqual(self.states()[2][1], "ready")

    def test_move_application_keeps_the_follow_up_date(self) -> None:
        self.select_retail_job()
        with self.assertRaisesRegex(WorkflowError, "Track the application"):
            self.workflow.move_application(RETAIL_JOB.job_id, ApplicationStatus.APPLIED)
        self.workflow.track_application(ApplicationStatus.PLANNED, date(2026, 12, 20))
        self.workflow.search()
        self.workflow.select_job(OPERATIONS_JOB.job_id)  # moving works for a job that is not selected
        self.workflow.move_application(RETAIL_JOB.job_id, ApplicationStatus.INTERVIEWING)
        self.assertEqual(self.workflow.history()["applications"][0]["status"], "interviewing")
        self.assertEqual(self.workflow.history()["applications"][0]["follow_up_on"], "2026-12-20")

    def test_application_keeps_its_resume_version_and_status_dates(self) -> None:
        self.select_retail_job()
        first = self.workflow.generate_materials()
        self.workflow.track_application(ApplicationStatus.PLANNED, material_id=first.material_id)
        self.workflow.track_application(ApplicationStatus.APPLIED, date(2026, 12, 20))  # keeps the version
        self.workflow.track_application(ApplicationStatus.APPLIED, date(2026, 12, 27))  # same status: no new step
        self.workflow.move_application(RETAIL_JOB.job_id, ApplicationStatus.INTERVIEWING)
        (app,) = self.workflow.history()["applications"]
        today = date.today().isoformat()
        self.assertEqual(app["material_id"], first.material_id)
        self.assertEqual(app["follow_up_on"], "2026-12-27")
        self.assertEqual(app["events"], [
            {"status": "planned", "on": today}, {"status": "applied", "on": today},
            {"status": "interviewing", "on": today},
        ])

    def test_update_follow_up_changes_only_the_date(self) -> None:
        self.select_retail_job()
        with self.assertRaisesRegex(WorkflowError, "Track the application"):
            self.workflow.update_follow_up(RETAIL_JOB.job_id, date(2026, 12, 20))
        self.workflow.track_application(ApplicationStatus.APPLIED)
        self.workflow.update_follow_up(RETAIL_JOB.job_id, date(2026, 12, 20))
        (app,) = self.workflow.history()["applications"]
        self.assertEqual((app["status"], app["follow_up_on"], len(app["events"])), ("applied", "2026-12-20", 1))

    def test_application_rejects_a_resume_version_for_another_job(self) -> None:
        self.select_retail_job()
        retail = self.workflow.generate_materials()
        self.workflow.select_job(OPERATIONS_JOB.job_id)
        for material_id in (retail.material_id, 999, 0):
            with self.assertRaises(WorkflowError):
                self.workflow.track_application(ApplicationStatus.APPLIED, material_id=material_id)
        self.assertEqual(self.workflow.history()["applications"], [])

    def test_old_databases_gain_the_application_columns(self) -> None:
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute(
                "CREATE TABLE applications (candidate_id TEXT NOT NULL, job_id TEXT NOT NULL, "
                "status TEXT NOT NULL, follow_up_on TEXT, PRIMARY KEY (candidate_id, job_id))"
            )
            connection.execute("INSERT INTO applications VALUES ('c1', 'j1', 'applied', NULL)")
            (app,) = SQLiteHistory(connection).history("c1")["applications"]
        self.assertEqual((app["status"], app["material_id"], app["events"]), ("applied", None, []))

    def test_sample_search_accepts_a_users_own_profile(self) -> None:
        own = replace(DEMO_PROFILE, candidate_id="my-profile", facts=(
            replace(DEMO_PROFILE.facts[1], text="Cleaned survey data with pandas and Python."),
        ))
        self.workflow.confirm_profile(own)
        matches = self.workflow.search()
        self.assertEqual(matches[0].job.job_id, OPERATIONS_JOB.job_id)
        self.assertIn("(F02)", matches[0].match_reasons[0])
        self.assertIn("bi platform experience is unconfirmed.", matches[0].gaps)

    def test_requires_profile_confirmation_and_explicit_job_selection(self) -> None:
        with self.assertRaisesRegex(WorkflowError, "Confirm the candidate profile"):
            self.workflow.search()

        self.workflow.confirm_profile(DEMO_PROFILE)
        self.workflow.search()
        with self.assertRaisesRegex(WorkflowError, "latest search results"):
            self.workflow.select_job("missing-job")
        with self.assertRaisesRegex(WorkflowError, "Select a job"):
            self.workflow.generate_materials()
        self.assertEqual(
            self.workflow.history(),
            {"materials": [], "applications": [], "interview_reports": []},
        )

    def test_shared_interview_engine_saves_each_report_to_its_own_history(self) -> None:
        # team_adapters.interviews is one engine shared by every workflow in the process.
        engine = InterviewEngine(QuestionBank(sources=()), question_count=1, max_follow_ups=0)

        def finish_round() -> CareerWorkflow:
            connection = self.enterContext(closing(sqlite3.connect(":memory:")))
            workflow = CareerWorkflow(self.matcher, self.materials, engine, SQLiteHistory(connection))
            workflow.confirm_profile(DEMO_PROFILE)
            workflow.search()
            workflow.select_job(RETAIL_JOB.job_id)
            workflow.start_interview()
            turn = workflow.answer_interview("I reconciled row counts and tested the join boundaries.")
            self.assertIsNone(turn.assessment.follow_up)
            return workflow

        first, second = finish_round(), finish_round()
        for workflow in (first, second):
            reports = workflow.history()["interview_reports"]
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["job_id"], RETAIL_JOB.job_id)

    def test_switch_updates_later_calls_and_preserves_earlier_materials(self) -> None:
        self.select_retail_job()
        retail_material = self.workflow.generate_materials()
        retail_prompt = self.workflow.start_interview()

        self.workflow.select_job(OPERATIONS_JOB.job_id)
        with self.assertRaisesRegex(WorkflowError, "selected job first"):
            self.workflow.answer_interview("Answer to the previous job's question.")
        operations_material = self.workflow.generate_materials()
        operations_prompt = self.workflow.start_interview()
        turn = self.workflow.answer_interview("I'd inspect duplicate IDs with pandas.")
        application = self.workflow.track_application(ApplicationStatus.APPLIED)

        self.assertEqual(retail_prompt.job_id, RETAIL_JOB.job_id)
        self.assertEqual(operations_material.draft.job_id, OPERATIONS_JOB.job_id)
        self.assertEqual(turn.prompt, operations_prompt)
        self.assertEqual(turn.prompt.job_id, OPERATIONS_JOB.job_id)
        self.assertEqual(application.job_id, OPERATIONS_JOB.job_id)
        retail, operations = self.workflow.history()["materials"]
        self.assertEqual(retail["material_id"], retail_material.material_id)
        self.assertEqual(retail["job"]["description"], RETAIL_JOB.description)
        self.assertEqual(retail["draft"]["job_id"], RETAIL_JOB.job_id)
        self.assertEqual(retail["evidence"][0]["source_excerpt"], DEMO_PROFILE.facts[0].source_excerpt)
        self.assertEqual(operations["evidence"][0]["fact_id"], "F02")

    def test_retry_after_timeout_wrong_target_and_unknown_fact(self) -> None:
        self.select_retail_job()
        context = TargetContext(DEMO_PROFILE, RETAIL_JOB)
        valid_draft = self.materials.generate(context)
        wrong_job = replace(valid_draft, job_id=OPERATIONS_JOB.job_id)
        unknown_fact = replace(valid_draft, resume=(DraftLine("Unconfirmed claim", ("F99",)),))

        with patch.object(
            self.materials, "generate", side_effect=[TimeoutError(), wrong_job, unknown_fact, valid_draft]
        ) as generate:
            for expected_message in ("timed out", "wrong job", "confirmed evidence"):
                with self.subTest(message=expected_message):
                    with self.assertRaisesRegex(WorkflowError, expected_message):
                        self.workflow.generate_materials()
                    self.assertEqual(self.workflow.history()["materials"], [])
            saved = self.workflow.generate_materials()

        self.assertEqual(generate.call_count, 4)
        self.assertTrue(all(call.args == (context,) for call in generate.call_args_list))
        self.assertEqual(saved.draft, valid_draft)
        self.assertEqual(len(self.workflow.history()["materials"]), 1)

    def test_failed_search_keeps_last_results_and_selected_job(self) -> None:
        self.select_retail_job()
        with patch.object(self.matcher, "search", return_value=None):
            with self.assertRaisesRegex(WorkflowError, "incomplete match"):
                self.workflow.search()
        self.assertEqual(self.workflow.generate_materials().job, RETAIL_JOB)
        self.assertEqual(self.workflow.select_job(OPERATIONS_JOB.job_id), OPERATIONS_JOB)

    def test_interview_validates_source_and_allows_retry_of_same_answer(self) -> None:
        self.select_retail_job()
        prompt = self.interviews.question(TargetContext(DEMO_PROFILE, RETAIL_JOB))
        missing_source = replace(prompt, source_kind=QuestionSource.COMPANY)
        with patch.object(self.interviews, "question", return_value=missing_source):
            with self.assertRaisesRegex(WorkflowError, "invalid question or source"):
                self.workflow.start_interview()

        self.assertEqual(self.workflow.start_interview(), prompt)
        with patch.object(
            self.interviews, "assess", side_effect=[
                TimeoutError(),
                InterviewAssessment(""),
                InterviewAssessment("Feedback", reference_answer="  "),
            ],
        ):
            for expected_message in ("timed out", "invalid feedback", "invalid reference answer"):
                with self.assertRaisesRegex(WorkflowError, expected_message):
                    self.workflow.answer_interview("I'd compare source and dashboard totals.")

        turn = self.workflow.answer_interview("I'd compare source and dashboard totals.")
        follow_up = self.workflow.answer_interview("I'd check for missing transaction IDs.")
        self.assertEqual(turn.prompt, prompt)
        self.assertEqual(follow_up.prompt.job_id, RETAIL_JOB.job_id)
        self.assertEqual(follow_up.prompt.question, turn.assessment.follow_up)
        self.assertIs(follow_up.prompt.source_kind, QuestionSource.GENERAL)
        self.assertIsNone(follow_up.assessment.follow_up)
        with self.assertRaisesRegex(WorkflowError, "Start an interview"):
            self.workflow.answer_interview("One more thought.")

    def test_interview_reopens_current_question_and_restarts_explicitly(self) -> None:
        self.select_retail_job()
        first = self.workflow.start_interview()
        turn = self.workflow.answer_interview("I'd compare source and dashboard totals.")
        with patch.object(self.interviews, "question", side_effect=TimeoutError()) as question:
            current = self.workflow.start_interview()
            self.assertEqual(current.question, turn.assessment.follow_up)
            question.assert_not_called()
            with self.assertRaisesRegex(WorkflowError, "timed out"):
                self.workflow.start_interview(restart=True)
            self.assertIs(self.workflow.pending_interview_question, current)
        self.assertEqual(self.workflow.start_interview(restart=True), first)
        changed = self.workflow.answer_interview("I'd look for duplicated rows after a join.")
        self.assertIn("same dates and filters", turn.assessment.feedback)
        self.assertIn("expected row grain", changed.assessment.feedback)

    def test_review_is_scoped_to_the_candidate_and_persists(self) -> None:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "reviews.sqlite3"
        with closing(sqlite3.connect(path)) as connection:
            workflow = CareerWorkflow(self.matcher, self.materials, self.interviews, SQLiteHistory(connection))
            workflow.confirm_profile(DEMO_PROFILE)
            workflow.search()
            workflow.select_job(RETAIL_JOB.job_id)
            material = workflow.generate_materials()
            material_id = material.material_id
            draft_before = workflow.saved_material(material_id)
            workflow.select_job(OPERATIONS_JOB.job_id)
            self.assertEqual(
                workflow.review_material(material_id, ReviewStatus.CHANGES_REQUESTED, note="Use a specific example."),
                ReviewStatus.CHANGES_REQUESTED,
            )
            with self.assertRaisesRegex(WorkflowError, "original job ID"):
                workflow.revise_material(material_id, replace(material.draft, job_id=OPERATIONS_JOB.job_id))
            with self.assertRaisesRegex(WorkflowError, "confirmed evidence"):
                workflow.revise_material(
                    material_id, replace(material.draft, resume=(DraftLine("Unsupported", ("F99",)),)),
                )
            revised = workflow.revise_material(
                material_id, replace(material.draft, resume=(DraftLine("Cleaned survey data.", ("F02",)),)),
            )
            self.assertEqual(revised.review_status, ReviewStatus.PENDING)
            self.assertEqual(revised.job, RETAIL_JOB)
            self.assertEqual(revised.revision_of, material_id)
            self.assertEqual(revised.evidence, DEMO_PROFILE.facts)
            workflow.confirm_profile(replace(DEMO_PROFILE, candidate_id="another-candidate"))
            with self.assertRaisesRegex(WorkflowError, "Draft not found"):
                workflow.saved_material(material_id)
            with self.assertRaisesRegex(WorkflowError, "Draft not found"):
                workflow.review_material(material_id, ReviewStatus.APPROVED)
            with self.assertRaisesRegex(WorkflowError, "Draft not found"):
                workflow.revise_material(material_id, material.draft)

        with closing(sqlite3.connect(path)) as connection:
            resumed = CareerWorkflow(self.matcher, self.materials, self.interviews, SQLiteHistory(connection))
            resumed.confirm_profile(DEMO_PROFILE)
            original_record, revised_record = resumed.history()["materials"]
            self.assertEqual(original_record, {
                **draft_before, "review_status": "changes_requested", "review_note": "Use a specific example.",
            })
            self.assertEqual(revised_record["revision_of"], material_id)
            self.assertEqual(revised_record["review_status"], "pending_review")
            self.assertEqual(revised_record["draft"]["resume"][0]["fact_ids"], ["F02"])

    def test_history_persists_and_application_updates_by_job(self) -> None:
        root = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(root) / "history.sqlite3"
        with closing(sqlite3.connect(path)) as connection:
            workflow = CareerWorkflow(
                self.matcher, self.materials, self.interviews, SQLiteHistory(connection)
            )
            workflow.confirm_profile(DEMO_PROFILE)
            workflow.search()
            workflow.select_job(RETAIL_JOB.job_id)
            saved = workflow.generate_materials()
            workflow.track_application(ApplicationStatus.PLANNED)
            workflow.track_application(ApplicationStatus.APPLIED, date(2026, 12, 1))

        with closing(sqlite3.connect(path)) as connection:
            storage = SQLiteHistory(connection)
            resumed = CareerWorkflow(self.matcher, self.materials, self.interviews, storage)
            resumed.confirm_profile(DEMO_PROFILE)
            self.assertEqual(resumed.selected_job, RETAIL_JOB)
            self.assertEqual(resumed.start_interview().job_id, RETAIL_JOB.job_id)
            history = resumed.history()

            changed = replace(
                DEMO_PROFILE, preferences=replace(DEMO_PROFILE.preferences, location="Tokyo")
            )
            resumed.confirm_profile(changed)
            self.assertIsNone(resumed.selected_job)
            with self.assertRaisesRegex(WorkflowError, "Select a job"):
                resumed.generate_materials()

        self.assertEqual(history["materials"][0]["material_id"], saved.material_id)
        self.assertEqual(history["materials"][0]["review_status"], "pending_review")
        self.assertEqual(history["applications"], [{
            "candidate_id": DEMO_PROFILE.candidate_id,
            "job_id": RETAIL_JOB.job_id,
            "status": "applied",
            "follow_up_on": "2026-12-01",
            "material_id": None,
            "events": [
                {"status": "planned", "on": date.today().isoformat()},
                {"status": "applied", "on": date.today().isoformat()},
            ],
        }])
