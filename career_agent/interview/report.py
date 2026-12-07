"""Overall interview report."""

from collections import Counter
from dataclasses import asdict, dataclass

from ..contracts import Job
from .evaluator import COPY
from .models import Collection
from .session import QuestionProgress


@dataclass(frozen=True, slots=True)
class QuestionSummary:
    question_id: str
    question: str
    dimension: str
    source: str
    score: int
    follow_ups: int
    top_gap: str | None


@dataclass(frozen=True, slots=True)
class InterviewReport:
    candidate_id: str
    job_id: str
    company: str
    job_title: str
    overall_score: int  # 0-100
    by_dimension: dict[str, int]
    strengths: tuple[str, ...]
    priorities: tuple[str, ...]
    next_steps: tuple[str, ...]
    questions: tuple[QuestionSummary, ...]
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


def build_report(
    candidate_id: str, job: Job, progress: list[QuestionProgress], notes: tuple[str, ...] = ()
) -> InterviewReport:
    done = [p for p in progress if p.evaluation is not None]
    total = sum(p.evaluation.score for p in done)
    overall = round(100 * total / (4 * len(done))) if done else 0
    dimensions: dict[str, list[int]] = {}
    for p in done:
        dimensions.setdefault(str(p.record.dimension), []).append(p.evaluation.score)
    strengths = Counter(s for p in done for s in p.evaluation.strengths)
    gaps = Counter(a for p in done for a in p.evaluation.missing)
    summaries = tuple(
        QuestionSummary(
            p.record.question_id, p.record.text, str(p.record.dimension),
            "generated from JD" if p.record.source.collection is Collection.GENERATED
            else p.record.source.label(),
            p.evaluation.score, len(p.asked),
            p.evaluation.gaps[0] if p.evaluation.gaps else None,
        )
        for p in done
    )
    return InterviewReport(
        candidate_id, job.job_id, job.company, job.title, overall,
        {d: round(100 * sum(v) / (4 * len(v))) for d, v in dimensions.items()},
        tuple(s for s, _ in strengths.most_common(3)),
        tuple(COPY[a][1] for a, _ in gaps.most_common(3)),
        tuple(COPY[a][2] for a, _ in gaps.most_common(3)),
        summaries, notes,
    )


def render_report(report: InterviewReport) -> str:
    lines = [f"Interview report: {report.job_title} at {report.company}",
             f"Overall: {report.overall_score}/100"]
    lines += [f"  {d}: {score}/100" for d, score in report.by_dimension.items()]
    for title, items in (("Strengths", report.strengths), ("Priorities", report.priorities),
                         ("Next steps", report.next_steps)):
        if items:
            lines += [f"{title}:", *[f"- {item}" for item in items]]
    lines.append("Questions:")
    lines += [f"- [{q.dimension}] {q.score}/4, {q.follow_ups} follow-up(s): {q.question} (Source: {q.source})"
              for q in report.questions]
    lines += [f"Note: {note}" for note in report.notes]
    return "\n".join(lines)