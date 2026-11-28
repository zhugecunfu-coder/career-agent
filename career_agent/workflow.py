"""Coordinate adapters and keep their results tied to the selected job."""

from collections.abc import Callable
from datetime import date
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
    SavedMaterial,
    TargetContext,
)
from .storage import SQLiteHistory


class WorkflowError(Exception):
    """A workflow action could not be completed and can be retried."""


Result = TypeVar("Result")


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
            self._selected_job = selected_job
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
        evidence_ids = set()
        for document in (draft.resume, draft.cover_letter):
            if not isinstance(document, tuple) or not document:
                raise WorkflowError("Materials generation returned an empty document. Try again.")
            for line in document:
                evidence_ids.update(self._validate_line(line, facts))
        if not _text_tuple(draft.pending_items):
            raise WorkflowError("Materials generation returned invalid pending items. Try again.")
        evidence = tuple(fact for fact in context.profile.facts if fact.fact_id in evidence_ids)
        return self._history.save_material(context.profile.candidate_id, context.job, draft, evidence)

    def start_interview(self) -> InterviewPrompt:
        context = self._target()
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
        self._pending_prompt = None
        if assessment.follow_up is not None:
            self._pending_prompt = InterviewPrompt(
                context.job.job_id, assessment.follow_up, QuestionSource.GENERAL
            )
        return InterviewTurn(prompt, answer, assessment)

    def track_application(
        self, status: ApplicationStatus, follow_up_on: date | None = None
    ) -> ApplicationRecord:
        context = self._target()
        if not isinstance(status, ApplicationStatus):
            raise WorkflowError("Choose a supported application status.")
        if follow_up_on is not None and type(follow_up_on) is not date:
            raise WorkflowError("Enter a calendar date for the follow-up.")
        record = ApplicationRecord(
            context.profile.candidate_id, context.job.job_id, status, follow_up_on
        )
        self._history.save_application(record)
        return record

    def history(self) -> dict[str, list[dict]]:
        return self._history.history(self._confirmed_profile().candidate_id)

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
    def _validate_line(line: DraftLine, facts: dict[str, CandidateFact]) -> tuple[str, ...]:
        if (
            not isinstance(line, DraftLine)
            or not _has_text(line.text)
            or not _text_tuple(line.fact_ids)
            or not line.fact_ids
            or any(fact_id not in facts for fact_id in line.fact_ids)
        ):
            raise WorkflowError("A draft line lacks confirmed evidence. Try generating the draft again.")
        return line.fact_ids

    @staticmethod
    def _valid_prompt(prompt: InterviewPrompt, job_id: str) -> bool:
        if not isinstance(prompt, InterviewPrompt) or prompt.job_id != job_id:
            return False
        if not _has_text(prompt.question):
            return False
        if prompt.source_kind is QuestionSource.COMPANY:
            return _has_text(prompt.source_url)
        return prompt.source_kind is QuestionSource.GENERAL and prompt.source_url is None
