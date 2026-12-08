"""Shared interfaces for the matching, materials, interview, and UI modules."""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol


@dataclass(frozen=True, slots=True)
class CandidateFact:
    fact_id: str
    text: str
    source_excerpt: str


@dataclass(frozen=True, slots=True)
class JobPreferences:
    role: str
    location: str
    minimum_monthly_salary_sgd: int | None = None
    needs_visa_sponsorship: bool | None = None


@dataclass(frozen=True, slots=True)
class ConfirmedProfile:
    candidate_id: str
    facts: tuple[CandidateFact, ...]
    preferences: JobPreferences


@dataclass(frozen=True, slots=True)
class Job:
    job_id: str
    company: str
    title: str
    location: str
    description: str
    source_url: str


@dataclass(frozen=True, slots=True)
class JobMatch:
    job: Job
    match_reasons: tuple[str, ...]
    gaps: tuple[str, ...]
    unknown_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TargetContext:
    profile: ConfirmedProfile
    job: Job


@dataclass(frozen=True, slots=True)
class DraftLine:
    text: str
    fact_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MaterialDraft:
    job_id: str
    resume: tuple[DraftLine, ...]
    cover_letter: tuple[DraftLine, ...]
    pending_items: tuple[str, ...] = ()


class ReviewStatus(StrEnum):
    PENDING = "pending_review"
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"


@dataclass(frozen=True, slots=True)
class SavedMaterial:
    material_id: int
    job: Job
    draft: MaterialDraft
    evidence: tuple[CandidateFact, ...]
    review_status: ReviewStatus
    revision_of: int | None = None
    review_note: str | None = None


class QuestionSource(StrEnum):
    COMPANY = "company_source"
    GENERAL = "general"


@dataclass(frozen=True, slots=True)
class InterviewPrompt:
    job_id: str
    question: str
    source_kind: QuestionSource
    source_url: str | None = None
    # Where the question comes from, for display, e.g. "Example forum (SYNTHETIC), manually imported".
    source_label: str | None = None


@dataclass(frozen=True, slots=True)
class InterviewAssessment:
    feedback: str
    follow_up: str | None = None
    reference_answer: str | None = None
    # Set on the answer that ends a round. CareerWorkflow saves it to its own history.
    report: dict | None = None


@dataclass(frozen=True, slots=True)
class InterviewTurn:
    prompt: InterviewPrompt
    answer: str
    assessment: InterviewAssessment


class ApplicationStatus(StrEnum):
    PLANNED = "planned"
    APPLIED = "applied"
    INTERVIEWING = "interviewing"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True, slots=True)
class ApplicationRecord:
    candidate_id: str
    job_id: str
    status: ApplicationStatus
    follow_up_on: date | None = None
    # The saved material (resume version) sent with this application. None keeps the one recorded before.
    material_id: int | None = None


class AdapterError(Exception):
    """An adapter could not produce a usable response."""


class JobMatcher(Protocol):
    def search(self, profile: ConfirmedProfile) -> tuple[JobMatch, ...]: ...


class MaterialsAdapter(Protocol):
    def generate(self, context: TargetContext) -> MaterialDraft: ...


class InterviewAdapter(Protocol):
    def question(self, context: TargetContext) -> InterviewPrompt: ...

    def assess(
        self, context: TargetContext, prompt: InterviewPrompt, answer: str
    ) -> InterviewAssessment: ...
