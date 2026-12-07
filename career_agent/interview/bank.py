"""Merge question sources, rank by relevance and pick questions across dimensions."""

import re

from ..contracts import AdapterError, TargetContext
from .models import Collection, Dimension, QuestionRecord, SourceInfo, normalize
from .sources.base import ComplianceError, QuestionSourceAdapter

_ORDER = (Dimension.TECHNICAL, Dimension.BEHAVIORAL, Dimension.SITUATIONAL, Dimension.MOTIVATION)
_SKILLS = ("sql", "python", "pandas", "excel", "tableau", "power bi", "dashboard", "statistics", "etl")
_STOP = {"junior", "senior", "the", "and", "for", "associate", "intern"}
_GENERATED = SourceInfo("Generated from the job description", Collection.GENERATED)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.casefold()) if t not in _STOP}


class QuestionBank:
    def __init__(self, sources: tuple[QuestionSourceAdapter, ...] | list = ()) -> None:
        self._sources = tuple(sources)
        self.warnings: list[str] = []

    def collect(self, company: str, role: str) -> tuple[QuestionRecord, ...]:
        self.warnings = []
        records: list[QuestionRecord] = []
        for source in self._sources:
            try:
                records.extend(source.fetch(company, role))
            except ComplianceError as error:
                self.warnings.append(f"{source.name}: skipped ({error})")
            except (TimeoutError, AdapterError) as error:
                self.warnings.append(f"{source.name}: unavailable ({error})")
        return tuple(records)

    def plan(self, context: TargetContext, size: int = 4) -> tuple[QuestionRecord, ...]:
        job = context.job
        sourced = self._rank_sourced(self.collect(job.company, job.title), job.company, job.title)
        pool = sourced + self._generated(context)
        seen: set[str] = set()
        by_dimension: dict[Dimension, list[QuestionRecord]] = {d: [] for d in _ORDER}
        for record in pool:  # pool order is rank order; keep the first of any duplicate text
            key = normalize(record.text)
            if key not in seen:
                seen.add(key)
                by_dimension[record.dimension].append(record)
        chosen: list[QuestionRecord] = []
        while len(chosen) < size and any(by_dimension.values()):
            for dimension in _ORDER:
                if by_dimension[dimension] and len(chosen) < size:
                    chosen.append(by_dimension[dimension].pop(0))
        return tuple(chosen)

    @staticmethod
    def _rank_sourced(records, company: str, title: str) -> tuple[QuestionRecord, ...]:
        title_tokens = _tokens(title)
        scored = []
        for record in records:
            same_company = bool(record.company) and normalize(record.company) == normalize(company)
            same_role = bool(record.role) and bool(_tokens(record.role) & title_tokens)
            score = 2 if same_company else 1 if same_role else 0
            if score:  # drop questions from unrelated companies and roles
                scored.append((score, record))
        scored.sort(key=lambda pair: -pair[0])  # stable: import order breaks ties
        return tuple(record for _, record in scored)

    @staticmethod
    def _generated(context: TargetContext) -> tuple[QuestionRecord, ...]:
        job = context.job
        description = job.description.casefold()
        skills = [s for s in _SKILLS if s in description][:2]
        items: list[tuple[Dimension, str]] = [
            (Dimension.TECHNICAL,
             f"Walk me through a task where you used {skill}. What did you check to make sure the result was correct?")
            for skill in skills
        ]
        items += [
            (Dimension.BEHAVIORAL, "Tell me about a time you found a mistake in your own work. What did you do next?"),
            (Dimension.SITUATIONAL, "A stakeholder challenges a result you produced. What do you do next?"),
            (Dimension.MOTIVATION, f"Why are you interested in the {job.title} role at {job.company}?"),
        ]
        return tuple(
            QuestionRecord(f"generated-{job.job_id}-{i}", text, dimension, _GENERATED, company=job.company)
            for i, (dimension, text) in enumerate(items)
        )