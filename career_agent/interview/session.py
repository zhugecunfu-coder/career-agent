"""Mock interview state machine.

ASKING --answer--> FOLLOW_UP (weak answer, budget left) --answer--> ... --> ASKING/DONE
Each main question allows at most `max_follow_ups` follow-ups (hard cap 2), and a
follow-up never repeats an aspect that was already asked about.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from ..contracts import CandidateFact, Job
from .evaluator import AnswerAnalyzer, AnswerEvaluation
from .models import QuestionRecord

FOLLOW_UP_BELOW = 3  # a score under 3/4 earns a follow-up
HARD_CAP = 2


class InterviewStateError(Exception):
    pass


class State(StrEnum):
    ASKING = "asking"
    FOLLOW_UP = "follow_up"
    DONE = "done"


@dataclass(slots=True)
class QuestionProgress:
    record: QuestionRecord
    answers: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)  # aspects already followed up on
    evaluation: AnswerEvaluation | None = None


@dataclass(frozen=True, slots=True)
class Step:
    record: QuestionRecord  # the main question this answer belongs to
    evaluation: AnswerEvaluation
    kind: Literal["follow_up", "next_question", "complete"]
    aspect: str | None = None
    next_record: QuestionRecord | None = None
    closed: QuestionProgress | None = None


class InterviewSession:
    def __init__(
        self, plan: tuple[QuestionRecord, ...], evaluator: AnswerAnalyzer, *,
        facts: tuple[CandidateFact, ...], job: Job, max_follow_ups: int = 2,
    ) -> None:
        if not plan:
            raise ValueError("An interview needs at least one question.")
        if not 0 <= max_follow_ups <= HARD_CAP:
            raise ValueError(f"max_follow_ups must be between 0 and {HARD_CAP}.")
        self.plan = plan
        self.state = State.ASKING
        self.index = 0
        self.progress = [QuestionProgress(record) for record in plan]
        self._evaluator, self._facts, self._job = evaluator, facts, job
        self._max = max_follow_ups

    @property
    def closed(self) -> list[QuestionProgress]:
        return [p for p in self.progress[: self.index if self.state is not State.DONE else len(self.plan)]]

    def submit(self, answer: str) -> Step:
        if self.state is State.DONE:
            raise InterviewStateError("The interview is already complete.")
        current = self.progress[self.index]
        answers = [*current.answers, answer]
        evaluation = self._evaluator.evaluate(current.record, tuple(answers), self._facts, self._job)
        aspect = self._next_aspect(current, evaluation)
        current.answers, current.evaluation = answers, evaluation  # commit only after evaluation succeeded
        if aspect is not None:
            current.asked.append(aspect)
            self.state = State.FOLLOW_UP
            return Step(current.record, evaluation, "follow_up", aspect=aspect)
        self.index += 1
        if self.index < len(self.plan):
            self.state = State.ASKING
            return Step(current.record, evaluation, "next_question",
                        next_record=self.plan[self.index], closed=current)
        self.state = State.DONE
        return Step(current.record, evaluation, "complete", closed=current)

    def _next_aspect(self, current: QuestionProgress, evaluation: AnswerEvaluation) -> str | None:
        if evaluation.declined or evaluation.score >= FOLLOW_UP_BELOW or len(current.asked) >= self._max:
            return None
        return next((a for a in evaluation.missing if a not in current.asked), None)