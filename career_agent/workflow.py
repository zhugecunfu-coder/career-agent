"""Coordinate adapters and keep their results tied to the selected job."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from typing import TypeVar

from .contracts import (
    AdapterError,
    ApplicationRecord,
    ApplicationStatus,
    CandidateFact,
    ConfirmedProfile,
    DraftLine,
    InterviewAdapter,
    InterviewAssessment,
    InterviewPrompt,
    InterviewTurn,
    Job,
    JobMatch,
    JobMatcher,
    MaterialDraft,
    MaterialsAdapter,
    QuestionSource,
    ReviewStatus,
    SavedMaterial,
    TargetContext,
)
from .storage import SQLiteHistory


class WorkflowError(Exception):
    """A workflow action could not be completed and can be retried."""


Result = TypeVar("Result")


class StepState(StrEnum):
    DONE = "done"
    STARTED = "started"  # begun but waiting for the user, e.g. a draft not yet approved
    READY = "ready"
    LOCKED = "locked"


@dataclass(frozen=True, slots=True)
class ProgressStep:
    key: str  # profile, job, materials, interview, application
    state: StepState
    # True when the agent may start this step on its own. Choosing a job, approving a
    # draft and recording an application stay with the user.
    agent_can_start: bool
    detail: str = ""


STEP_KEYS = ("profile", "job", "materials", "interview", "application")


def _request(action: str, call: Callable[[], Result]) -> Result:
    try:
        return call()
    except TimeoutError as error:
        raise WorkflowError(f"{action} timed out. Try again.") from error
    except AdapterError as error:
        raise WorkflowError(f"{action} returned an unusable response. Try again.") from error


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _text_tuple(value: object) -> bool:
    return isinstance(value, tuple) and all(_has_text(item) for item in value)


class CareerWorkflow:
    def __init__(
        self,
        matcher: JobMatcher,
        materials: MaterialsAdapter,
        interviews: InterviewAdapter,
        history: SQLiteHistory,
    ) -> None:
        self._matcher = matcher
        self._materials = materials
        self._interviews = interviews
        self._history = history
        self._profile: ConfirmedProfile | None = None
        self._matches: tuple[JobMatch, ...] = ()
        self._selected_job: Job | None = None
        self._pending_prompt: InterviewPrompt | None = None

    def confirm_profile(self, profile: ConfirmedProfile) -> ConfirmedProfile:
        if not all(_has_text(value) for value in (
            profile.candidate_id, profile.preferences.role, profile.preferences.location
        )):
            raise WorkflowError("Candidate ID, role preference and location preference are required.")
        salary = profile.preferences.minimum_monthly_salary_sgd
        if salary is not None and (type(salary) is not int or salary <= 0):
            raise WorkflowError("Minimum monthly salary must be a positive whole amount in SGD.")
        visa = profile.preferences.needs_visa_sponsorship
        if visa is not None and not isinstance(visa, bool):
            raise WorkflowError("Visa sponsorship preference must be true, false or unspecified.")
        if not profile.facts or any(
            not all(_has_text(value) for value in (fact.fact_id, fact.text, fact.source_excerpt))
            for fact in profile.facts
        ):
            raise WorkflowError("Confirm at least one CV fact with a fact ID and source excerpt.")
        if len({fact.fact_id for fact in profile.facts}) != len(profile.facts):
            raise WorkflowError("Confirmed fact IDs must be unique within the profile.")
        if profile != self._profile:
            selected_job = self._history.selected_job(profile)
            self._profile = profile
            self._matches = ()
            accepts = getattr(self._matcher, "accepts_restored_job", None)
            self._selected_job = selected_job if selected_job is None or not callable(accepts) or accepts(selected_job) else None
            self._pending_prompt = None
        return profile

    @property
    def selected_job(self) -> Job | None:
        return self._selected_job

    def search(self) -> tuple[JobMatch, ...]:
        profile = self._confirmed_profile()
        matches = _request("Job search", lambda: self._matcher.search(profile))
        if not isinstance(matches, tuple) or any(not self._valid_match(match) for match in matches):
            raise WorkflowError("Job search returned an incomplete match. Try again.")
        if len({match.job.job_id for match in matches}) != len(matches):
            raise WorkflowError("Job search returned duplicate job IDs. Try again.")
        self._matches = matches
        return matches

    def select_job(self, job_id: str) -> Job:
        for match in self._matches:
            if match.job.job_id == job_id:
                if match.job != self._selected_job:
                    self._history.save_selected_job(self._confirmed_profile(), match.job)
                    self._selected_job = match.job
                    self._pending_prompt = None
                return match.job
        raise WorkflowError("Choose a job ID from the latest search results.")

    def generate_materials(self) -> SavedMaterial:
        context = self._target()
        draft = _request("Materials generation", lambda: self._materials.generate(context))
        if not isinstance(draft, MaterialDraft) or draft.job_id != context.job.job_id:
            raise WorkflowError("Materials generation returned a draft for the wrong job or no draft. Try again.")
        facts = {fact.fact_id: fact for fact in context.profile.facts}
        evidence = self._draft_evidence(draft, facts)
        return self._history.save_material(context.profile.candidate_id, context.job, draft, evidence)

    def saved_material(self, material_id: int) -> dict:
        candidate_id = self._confirmed_profile().candidate_id
        self._validate_material_id(material_id)
        record = self._history.material(candidate_id, material_id)
        if record is None:
            raise WorkflowError("Draft not found. Use history to see your material IDs.")
        return record

    def review_material(
        self, material_id: int, status: ReviewStatus, *, note: str | None = None,
    ) -> ReviewStatus:
        candidate_id = self._confirmed_profile().candidate_id
        self._validate_material_id(material_id)
        if status is not ReviewStatus.APPROVED and status is not ReviewStatus.CHANGES_REQUESTED:
            raise WorkflowError("Choose approved or changes_requested for the draft review.")
        if note is not None and not isinstance(note, str):
            raise WorkflowError("Enter a text note for the draft review.")
        note = (note or "").strip() or None
        if not self._history.update_material_review(candidate_id, material_id, status, note=note):
            raise WorkflowError("Draft not found. Use history to see your material IDs.")
        return status

    def revise_material(self, material_id: int, draft: MaterialDraft) -> SavedMaterial:
        original = self.saved_material(material_id)
        job = Job(**original["job"])
        if not isinstance(draft, MaterialDraft) or draft.job_id != job.job_id:
            raise WorkflowError("The revised draft must use the original job ID.")
        profile = self._confirmed_profile()
        facts = {fact.fact_id: fact for fact in profile.facts}
        facts.update((fact["fact_id"], CandidateFact(**fact)) for fact in original["evidence"])
        evidence = self._draft_evidence(draft, facts)
        return self._history.save_material(profile.candidate_id, job, draft, evidence, revision_of=material_id)

    @staticmethod
    def _validate_material_id(material_id: int) -> None:
        if type(material_id) is not int or not 0 < material_id <= 2**63 - 1:
            raise WorkflowError("Enter a valid material ID from materials or history.")

    @property
    def pending_interview_question(self) -> InterviewPrompt | None:
        return self._pending_prompt

    def start_interview(self, *, restart: bool = False) -> InterviewPrompt:
        context = self._target()
        if self._pending_prompt is not None and not restart:
            return self._pending_prompt
        prompt = _request("Interview question", lambda: self._interviews.question(context))
        if not self._valid_prompt(prompt, context.job.job_id):
            raise WorkflowError("Interview returned an invalid question or source. Try again.")
        self._pending_prompt = prompt
        return prompt

    def answer_interview(self, answer: str) -> InterviewTurn:
        context = self._target()
        prompt = self._pending_prompt
        if prompt is None:
            raise WorkflowError("Start an interview for the selected job first.")
        answer = answer.strip()
        if not answer:
            raise WorkflowError("Enter an answer to the current question.")
        assessment = _request(
            "Interview feedback", lambda: self._interviews.assess(context, prompt, answer)
        )
        if (
            not isinstance(assessment, InterviewAssessment)
            or not _has_text(assessment.feedback)
            or (assessment.follow_up is not None and not _has_text(assessment.follow_up))
        ):
            raise WorkflowError("Interview returned invalid feedback. Try your answer again.")
        if assessment.reference_answer is not None and not _has_text(assessment.reference_answer):
            raise WorkflowError("Interview returned an invalid reference answer. Try your answer again.")
        if assessment.report is not None and not isinstance(assessment.report, dict):
            raise WorkflowError("Interview returned an invalid report. Try your answer again.")
        if assessment.report is not None:
            # Save to this workflow's own history, even when the interview engine is shared.
            try:
                self._history.save_interview_report(
                    context.profile.candidate_id, context.job.job_id, assessment.report
                )
            except sqlite3.Error:  # keep the feedback the user just earned
                assessment = replace(
                    assessment,
                    feedback=assessment.feedback + "\nNote: the report could not be saved to history.",
                )
        self._pending_prompt = None
        if assessment.follow_up is not None:
            self._pending_prompt = InterviewPrompt(
                context.job.job_id, assessment.follow_up, QuestionSource.GENERAL
            )
        return InterviewTurn(prompt, answer, assessment)

    def track_application(
        self, status: ApplicationStatus, follow_up_on: date | None = None, material_id: int | None = None,
    ) -> ApplicationRecord:
        """Record the selected job's application. material_id names the resume version sent;
        None keeps the version recorded before."""
        context = self._target()
        if not isinstance(status, ApplicationStatus):
            raise WorkflowError("Choose a supported application status.")
        if follow_up_on is not None and type(follow_up_on) is not date:
            raise WorkflowError("Enter a calendar date for the follow-up.")
        if material_id is not None:
            self._validate_material_id(material_id)
            saved = self._history.material(context.profile.candidate_id, material_id)
            if saved is None or saved["job"]["job_id"] != context.job.job_id:
                raise WorkflowError("Choose a resume version made for this job.")
        record = ApplicationRecord(
            context.profile.candidate_id, context.job.job_id, status, follow_up_on, material_id
        )
        self._history.save_application(record)
        return record

    def move_application(self, job_id: str, status: ApplicationStatus) -> ApplicationRecord:
        """Change the status of an application already tracked, for any job, keeping its follow-up date."""
        profile = self._confirmed_profile()
        if not isinstance(status, ApplicationStatus):
            raise WorkflowError("Choose a supported application status.")
        current = next(
            (a for a in self.history()["applications"] if a["job_id"] == job_id), None
        )
        if current is None:
            raise WorkflowError("Track the application for this job first.")
        follow_up = date.fromisoformat(current["follow_up_on"]) if current["follow_up_on"] else None
        record = ApplicationRecord(profile.candidate_id, job_id, status, follow_up)
        self._history.save_application(record)
        return record

    def update_follow_up(self, job_id: str, follow_up_on: date | None) -> ApplicationRecord:
        """Change the follow-up date of an application already tracked, for any job."""
        profile = self._confirmed_profile()
        if follow_up_on is not None and type(follow_up_on) is not date:
            raise WorkflowError("Enter a calendar date for the follow-up.")
        current = next(
            (a for a in self.history()["applications"] if a["job_id"] == job_id), None
        )
        if current is None:
            raise WorkflowError("Track the application for this job first.")
        record = ApplicationRecord(
            profile.candidate_id, job_id, ApplicationStatus(current["status"]), follow_up_on
        )
        self._history.save_application(record)
        return record

    def history(self) -> dict[str, list[dict]]:
        return self._history.history(self._confirmed_profile().candidate_id)

    def progress(self) -> tuple[ProgressStep, ...]:
        """Where the user is in profile -> job -> materials -> interview -> application.

        Steps after the job are counted for the selected job only, so switching jobs
        starts those steps again while the earlier job's records stay in history.
        """
        if self._profile is None:
            return (ProgressStep("profile", StepState.READY, False),) + tuple(
                ProgressStep(key, StepState.LOCKED, False, "profile") for key in STEP_KEYS[1:]
            )
        profile = ProgressStep("profile", StepState.DONE, False)
        job = self._selected_job
        if job is None:
            state = StepState.STARTED if self._matches else StepState.READY
            return (profile, ProgressStep("job", state, not self._matches)) + tuple(
                ProgressStep(key, StepState.LOCKED, False, "job") for key in STEP_KEYS[2:]
            )
        history = self.history()
        drafts = [m for m in history["materials"] if m["job"]["job_id"] == job.job_id]
        if any(m["review_status"] == ReviewStatus.APPROVED for m in drafts):
            materials = ProgressStep("materials", StepState.DONE, False)
        elif drafts:
            materials = ProgressStep("materials", StepState.STARTED, False, "review")
        else:
            materials = ProgressStep("materials", StepState.READY, True)
        if any(r["job_id"] == job.job_id for r in history["interview_reports"]):
            interview = ProgressStep("interview", StepState.DONE, False)
        elif self._pending_prompt is not None:
            interview = ProgressStep("interview", StepState.STARTED, False, "answer")
        else:
            interview = ProgressStep("interview", StepState.READY, True)
        applied = any(a["job_id"] == job.job_id for a in history["applications"])
        application = ProgressStep(
            "application", StepState.DONE if applied else StepState.READY, False
        )
        return (profile, ProgressStep("job", StepState.DONE, False), materials, interview, application)

    def _confirmed_profile(self) -> ConfirmedProfile:
        if self._profile is None:
            raise WorkflowError("Confirm the candidate profile first.")
        return self._profile

    def _target(self) -> TargetContext:
        profile = self._confirmed_profile()
        if self._selected_job is None:
            raise WorkflowError("Select a job before continuing.")
        return TargetContext(profile, self._selected_job)

    @staticmethod
    def _valid_match(match: JobMatch) -> bool:
        if not isinstance(match, JobMatch) or not isinstance(match.job, Job):
            return False
        job = match.job
        return (
            all(_has_text(value) for value in (
                job.job_id, job.company, job.title, job.location, job.description, job.source_url
            ))
            and bool(match.match_reasons)
            and all(_text_tuple(items) for items in (
                match.match_reasons, match.gaps, match.unknown_fields
            ))
        )

    @staticmethod
    def _draft_evidence(draft: MaterialDraft, facts: dict[str, CandidateFact]) -> tuple[CandidateFact, ...]:
        evidence_ids = set()
        for document in (draft.resume, draft.cover_letter):
            if not isinstance(document, tuple) or not document:
                raise WorkflowError("Keep at least one line in both the resume and the cover letter.")
            for line in document:
                evidence_ids.update(CareerWorkflow._validate_line(line, facts))
        if not _text_tuple(draft.pending_items):
            raise WorkflowError("The draft has invalid pending items.")
        return tuple(fact for fact in facts.values() if fact.fact_id in evidence_ids)

    @staticmethod
    def _validate_line(line: DraftLine, facts: dict[str, CandidateFact]) -> tuple[str, ...]:
        if (
            not isinstance(line, DraftLine)
            or not _has_text(line.text)
            or not _text_tuple(line.fact_ids)
            or not line.fact_ids
            or any(fact_id not in facts for fact_id in line.fact_ids)
        ):
            raise WorkflowError("Each draft line needs confirmed evidence. Check the fact IDs and try again.")
        return line.fact_ids

    @staticmethod
    def _valid_prompt(prompt: InterviewPrompt, job_id: str) -> bool:
        if not isinstance(prompt, InterviewPrompt) or prompt.job_id != job_id:
            return False
        if not _has_text(prompt.question):
            return False
        if prompt.source_label is not None and not _has_text(prompt.source_label):
            return False
        if prompt.source_kind is QuestionSource.COMPANY:
            return _has_text(prompt.source_url)
        return prompt.source_kind is QuestionSource.GENERAL and prompt.source_url is None
