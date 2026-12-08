"""InterviewAdapter implementation that plugs into CareerWorkflow unchanged."""

from collections.abc import Callable
from dataclasses import dataclass

from ..contracts import (
    AdapterError, InterviewAssessment, InterviewPrompt, Job, QuestionSource, TargetContext,
)
from .bank import QuestionBank
from .evaluator import AnswerAnalyzer, AnswerEvaluation, RuleBasedEvaluator, follow_up_for
from .models import Collection, Dimension, QuestionRecord, normalize
from .report import build_report, render_report
from .session import InterviewSession

ReportSink = Callable[[str, str, dict], object]  # (candidate_id, job_id, report_dict)


@dataclass(slots=True)
class _Live:
    session: InterviewSession
    expected: str  # the exact prompt text the workflow must send back
    notes: tuple[str, ...]


def _is_company_source(record: QuestionRecord, job: Job) -> bool:
    return bool(record.source.url and record.company and normalize(record.company) == normalize(job.company))


def _origin(record: QuestionRecord, *, include_url: bool) -> str:
    if record.source.collection is Collection.GENERATED:
        return "generated from the job description, not a reported interview question"
    return record.source.label(include_url=include_url)


def _render(record: QuestionRecord, index: int, total: int, job: Job, *, include_url: bool) -> str:
    origin = _origin(record, include_url=include_url)
    return f"Question {index + 1}/{total} [{record.dimension}] {record.text} (Source: {origin})"


def _feedback(evaluation: AnswerEvaluation) -> list[str]:
    lines = [f"Score so far: {evaluation.score}/4"]
    if evaluation.method == "ai":
        lines.append("Graded by: AI")  # model-judged feedback is labelled as such
    for title, items in (("Strengths", evaluation.strengths), ("To improve", evaluation.gaps),
                         ("Try this", evaluation.suggestions)):
        if items:
            lines += [f"{title}:", *[f"- {item}" for item in items]]
    return lines


class InterviewEngine:
    def __init__(
        self, bank: QuestionBank, evaluator: AnswerAnalyzer | None = None, *,
        question_count: int = 4, max_follow_ups: int = 2, report_sink: ReportSink | None = None,
    ) -> None:
        if not 1 <= question_count <= 10:
            raise ValueError("question_count must be between 1 and 10.")
        self._bank = bank
        self._evaluator = evaluator or RuleBasedEvaluator()
        self._count, self._max_follow_ups = question_count, max_follow_ups
        self._sink = report_sink
        self._sessions: dict[tuple[str, str], _Live] = {}

    # --- InterviewAdapter ---------------------------------------------------------

    def question(self, context: TargetContext) -> InterviewPrompt:
        plan = self._bank.plan(context, self._count)
        if not plan:
            raise AdapterError("No interview questions are available for this job.")
        session = InterviewSession(
            plan, self._evaluator, facts=context.profile.facts, job=context.job,
            max_follow_ups=self._max_follow_ups,
        )
        record = plan[0]
        company_source = _is_company_source(record, context.job)
        text = _render(record, 0, len(plan), context.job, include_url=not company_source)
        self._sessions[self._key(context)] = _Live(session, text, tuple(self._bank.warnings))
        return InterviewPrompt(
            context.job.job_id, text,
            QuestionSource.COMPANY if company_source else QuestionSource.GENERAL,
            record.source.url if company_source else None,
            _origin(record, include_url=False),
        )

    def assess(self, context: TargetContext, prompt: InterviewPrompt, answer: str) -> InterviewAssessment:
        key = self._key(context)
        live = self._sessions.get(key)
        if live is None or prompt.job_id != context.job.job_id or prompt.question != live.expected:
            raise AdapterError("No matching interview in progress. Start a new round.")
        session = live.session
        step = session.submit(answer)
        lines = _feedback(step.evaluation)
        follow_up: str | None = None
        report: dict | None = None
        if step.kind == "follow_up":
            follow_up = follow_up_for(step.aspect)
        elif step.kind == "next_question":
            lines.append(f"Question closed at {step.closed.evaluation.score}/4.")
            follow_up = _render(step.next_record, session.index, len(session.plan), context.job, include_url=True)
        else:
            text, report = self._finish(context, live)
            lines += ["", text]
        if follow_up is None:
            del self._sessions[key]
        else:
            live.expected = follow_up
        return InterviewAssessment(
            "\n".join(lines), follow_up, self._reference(step.record, context), report
        )

    # --- helpers -------------------------------------------------------------------

    @staticmethod
    def _key(context: TargetContext) -> tuple[str, str]:
        return context.profile.candidate_id, context.job.job_id

    def _finish(self, context: TargetContext, live: _Live) -> tuple[str, dict]:
        """Render the round's report and return it. CareerWorkflow stores it in its own history;
        a report_sink passed to the constructor is for using the engine on its own."""
        report = build_report(context.profile.candidate_id, context.job, live.session.progress, live.notes)
        text = render_report(report)
        if self._sink is not None:
            try:
                self._sink(report.candidate_id, report.job_id, report.to_dict())
            except Exception:  # a storage failure must not lose the feedback the user just earned
                text += "\nNote: the report could not be saved to history."
        return text, report.to_dict()

    @staticmethod
    def _reference(record: QuestionRecord, context: TargetContext) -> str:
        if record.reference_points:
            return "A strong answer would cover: " + "; ".join(record.reference_points) + "."
        facts = context.profile.facts
        wanted = set(record.text.casefold().split()) | set(context.job.description.casefold().split())
        fact = max(facts, key=lambda f: len(set(f.text.casefold().split()) & wanted))
        if record.dimension is Dimension.TECHNICAL:
            return (
                "Describe your approach step by step, name the exact tool or query, and state one check "
                f"that would prove the result is right. You could draw on {fact.fact_id}: {fact.text}"
            )
        return (
            f"Pick a confirmed experience, for example {fact.fact_id}: {fact.text} Then cover Situation, "
            "Task, Action and Result in that order. Only include details that are true for you."
        )