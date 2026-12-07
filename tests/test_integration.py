import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from career_agent.integration import IntegrationError, load_adapters


TEAM_MODULE = """
from career_agent.contracts import (
    DraftLine, InterviewAssessment, InterviewPrompt, Job, JobMatch,
    MaterialDraft, QuestionSource,
)

JOB = Job("test-sg-analyst", "Test employer", "Analyst", "Singapore",
          "Maintain SQL reports.", "https://example.com/test-sg-analyst")

class Matcher:
    def search(self, profile):
        prefs = profile.preferences
        assert (prefs.role, prefs.location, prefs.minimum_monthly_salary_sgd,
                prefs.needs_visa_sponsorship) == ("Analyst", "Singapore", 4200, False)
        return (JobMatch(JOB, ("SQL experience from TEST01",), (), ("salary",)),)

class Materials:
    def generate(self, context):
        assert context.job == JOB
        fact = context.profile.facts[0]
        line = DraftLine(fact.text, (fact.fact_id,))
        return MaterialDraft(JOB.job_id, (line,), (line,))

class Interviews:
    def question(self, context):
        assert context.job == JOB
        return InterviewPrompt(JOB.job_id, "How did you verify the reports?", QuestionSource.GENERAL)

    def assess(self, context, prompt, answer):
        assert prompt.job_id == JOB.job_id == context.job.job_id
        return InterviewAssessment(f"Feedback on: {answer}")

matcher = Matcher()
"""


class BrokenModuleTest(unittest.TestCase):
    """A teammate's module that fails to load gets one clear line, not a traceback."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sys.path.insert(0, str(self.directory))
        self.addCleanup(sys.path.remove, str(self.directory))

    def load(self, name: str, source: str | None = None) -> str:
        if source is not None:
            (self.directory / f"{name}.py").write_text(source, encoding="utf-8")
        self.addCleanup(sys.modules.pop, name, None)
        with self.assertRaises(IntegrationError) as caught:
            load_adapters(name)
        return str(caught.exception)

    def test_misspelled_module_name(self) -> None:
        message = self.load("team_adaptres_missing")
        self.assertIn("Cannot find integration module team_adaptres_missing", message)

    def test_module_that_needs_an_uninstalled_package(self) -> None:
        message = self.load("needs_package", "import package_not_installed_xyz\n")
        self.assertIn("needs package 'package_not_installed_xyz'", message)
        self.assertIn("uv add package_not_installed_xyz", message)

    def test_module_that_fails_while_loading_names_its_file_and_line(self) -> None:
        source = (
            "from career_agent.interview import PublicApiSource\n"
            "source = PublicApiSource(endpoint='https://example.com')\n"
        )
        message = self.load("wrong_arguments", source)
        self.assertIn("Integration module wrong_arguments failed while loading: TypeError:", message)
        self.assertIn("'endpoint'", message)
        self.assertIn("(wrong_arguments.py, line 2)", message)

        message = self.load("bad_syntax", "matcher = (\n")
        self.assertIn("failed while loading: SyntaxError:", message)
        self.assertIn("(bad_syntax.py, line 1)", message)


class IntegrationCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.profile = self.directory / "profile.json"
        self.profile.write_text(json.dumps({
            "candidate_id": "integration-test",
            "facts": [{
                "fact_id": "TEST01",
                "text": "Wrote SQL reports for a class project.",
                "source_excerpt": "Wrote and checked the SQL reports in my class project.",
            }],
            "preferences": {
                "role": "Analyst", "location": "Singapore", "minimum_monthly_salary_sgd": 4200,
                "needs_visa_sponsorship": False,
            },
        }), encoding="utf-8")

    def run_cli(self, commands: str, integration: str | None = None) -> subprocess.CompletedProcess:
        args = [sys.executable, "-m", "career_agent", "--profile", str(self.profile),
                "--db", str(self.directory / "career.sqlite3")]
        if integration:
            args.extend(("--integration", integration))
        return subprocess.run(
            args, input=commands, capture_output=True, encoding="utf-8", timeout=15,
            env={**os.environ, "PYTHONPATH": str(self.directory), "PYTHONIOENCODING": "utf-8"},
        )

    def test_interview_shows_reference_answers_before_follow_up_and_completion(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "career_agent", "--db", ":memory:"],
            input="y\nsearch\nselect demo-sg-retail-001\ninterview\nanswer I don't know\n"
            "interview\nanswer I'd check for duplicate sales rows.\nquit\n",
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(
            result.stdout,
            r"Feedback: Use the reference answer[^\n]*\n"
            r"Reference answer: I'd compare the dashboard totals[^\n]*\nFollow-up:",
        )
        self.assertRegex(
            result.stdout,
            r"Feedback: For duplicates, name the key[^\n]*\n"
            r"Reference answer: I'd first check whether a join duplicated[^\n]*\nInterview complete\.",
        )
        self.assertRegex(result.stdout, r"Interview in progress[^\n]*\nWhat data quality issue")
        self.assertEqual(result.stdout.count("Reference answer:"), 2)
        self.assertEqual(result.stdout.count("Follow-up:"), 1)
        self.assertEqual(result.stdout.count("Interview complete."), 1)

    def test_review_displays_saved_draft_and_records_user_decision(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "career_agent", "--db", ":memory:"],
            input="y\nsearch\nselect demo-sg-retail-001\nmaterials\nreview 1\n\n"
            "review 1\napprove\nhistory\nquit\n",
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('"review_status": "pending_review"'), 3)
        self.assertIn("Material 1 saved as approved.", result.stdout)
        self.assertIn('"review_status": "approved"', result.stdout)

    def test_switch_and_revise_previous_jobs_draft(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "career_agent", "--db", ":memory:"],
            input="y\nsearch\nselect demo-sg-retail-001\nmaterials\ninterview\n"
            "select demo-sg-retail-001\nselect demo-sg-ops-002\n"
            "review 1\nchanges\nClarify the SQL project.\n"
            "edit 1\nresume\n1\nBuilt a SQL dashboard for a class project.\n\nsave\n"
            "review 2\napprove\nhistory\nquit\n",
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("The previous interview has ended."), 1)
        self.assertRegex(
            result.stdout, r"Selected Junior Operations Data Analyst[^\n]*\nThe previous interview has ended",
        )
        self.assertIn("Review note: Clarify the SQL project.", result.stdout)
        self.assertIn("Material 2 saved as pending_review. Use review 2.", result.stdout)
        self.assertIn("Material 2 saved as approved.", result.stdout)
        history_start = result.stdout.index('{\n  "materials":')
        history, _ = json.JSONDecoder().raw_decode(result.stdout[history_start:])
        original, revised = history["materials"]
        self.assertEqual(original["review_status"], "changes_requested")
        self.assertEqual(original["review_note"], "Clarify the SQL project.")
        self.assertEqual(revised["revision_of"], original["material_id"])
        self.assertEqual(revised["job"], original["job"])
        self.assertEqual(revised["draft"]["resume"][0]["text"], "Built a SQL dashboard for a class project.")

    def test_custom_matcher_can_join_sample_materials_and_interview(self) -> None:
        (self.directory / "team_module.py").write_text(TEAM_MODULE, encoding="utf-8")
        result = self.run_cli(
            "y\nsearch\nselect\ntest-sg-analyst\nmaterials\ninterview\nquit\n", "team_module"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Search: Matcher", result.stdout)
        self.assertIn("Materials: sample", result.stdout)
        self.assertIn("TEST01", result.stdout)
        self.assertIn("prepares you for Analyst? [general]", result.stdout)

    def test_custom_modules_receive_the_same_selected_job_after_restart(self) -> None:
        source = TEAM_MODULE + "\nmaterials = Materials()\ninterviews = Interviews()\n"
        (self.directory / "team_module.py").write_text(source, encoding="utf-8")
        first = self.run_cli("y\nsearch\nselect\ntest-sg-analyst\nquit\n", "team_module")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("Selected Analyst at Test employer (test-sg-analyst)", first.stdout)

        resumed = self.run_cli(
            "y\nmaterials\ninterview\nanswer\nI checked the totals.\n"
            "track\napplied\n2026-12-02\nhistory\nquit\n", "team_module",
        )
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn("Restored Analyst at Test employer (test-sg-analyst)", resumed.stdout)
        self.assertIn("Feedback on: I checked the totals.", resumed.stdout)
        self.assertIn('"fact_id": "TEST01"', resumed.stdout)
        self.assertIn('"follow_up_on": "2026-12-02"', resumed.stdout)
        self.assertIn('"job_id": "test-sg-analyst"', resumed.stdout)

    def test_reports_incompatible_profile_and_adapter_configuration(self) -> None:
        result = self.run_cli("")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("A custom profile requires", result.stderr)
        self.assertFalse((self.directory / "career.sqlite3").exists())

        self.profile.write_text("{invalid json", encoding="utf-8")
        result = self.run_cli("", "team_module")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read profile JSON", result.stderr)
