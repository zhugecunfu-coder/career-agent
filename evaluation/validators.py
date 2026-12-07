"""Structural validation helpers for Career Agent module outputs.

These functions check interface consistency only. They do not determine whether
a job is genuinely relevant, a CV claim is semantically supported, or a source
URL is authentic. Those checks require evidence and/or human review.
"""

from collections.abc import Sequence

from career_agent.contracts import (
    InterviewPrompt,
    JobMatch,
    MaterialDraft,
    QuestionSource,
    TargetContext,
)


def validate_job_matches(matches: Sequence[JobMatch]) -> list[str]:
    """Return structural issues found in B's JobMatcher results."""
    issues: list[str] = []
    seen_job_ids: set[str] = set()

    for index, match in enumerate(matches):
        prefix = f"B result[{index}]"

        if not isinstance(match, JobMatch):
            issues.append(
                f"{prefix}: expected JobMatch, got {type(match).__name__}."
            )
            continue

        job = match.job

        if not job.job_id.strip():
            issues.append(f"{prefix}: job_id is empty.")
        elif job.job_id in seen_job_ids:
            issues.append(f"{prefix}: duplicate job_id {job.job_id!r}.")
        seen_job_ids.add(job.job_id)

        for field_name in (
            "company",
            "title",
            "location",
            "description",
            "source_url",
        ):
            value = getattr(job, field_name)
            if not value.strip():
                issues.append(f"{prefix}: job.{field_name} is empty.")

        if not match.match_reasons:
            issues.append(
                f"{prefix}: match_reasons is empty; manual review is recommended."
            )

    return issues


def validate_material_draft(
    draft: MaterialDraft,
    context: TargetContext,
) -> list[str]:
    """Check C's draft-job association and whether referenced fact IDs exist."""
    issues: list[str] = []

    if not isinstance(draft, MaterialDraft):
        return [
            f"C output: expected MaterialDraft, got {type(draft).__name__}."
        ]

    if draft.job_id != context.job.job_id:
        issues.append(
            f"C draft job_id {draft.job_id!r} does not match "
            f"target job_id {context.job.job_id!r}."
        )

    valid_fact_ids = {fact.fact_id for fact in context.profile.facts}

    for section_name, lines in (
        ("resume", draft.resume),
        ("cover_letter", draft.cover_letter),
    ):
        for index, line in enumerate(lines):
            prefix = f"C {section_name}[{index}]"

            if not line.text.strip():
                issues.append(f"{prefix}: text is empty.")

            if not line.fact_ids:
                issues.append(
                    f"{prefix}: no fact_ids supplied; manual evidence review is needed."
                )

            for fact_id in line.fact_ids:
                if fact_id not in valid_fact_ids:
                    issues.append(
                        f"{prefix}: fact_id {fact_id!r} does not exist in the profile."
                    )

    return issues


def validate_interview_prompt(
    prompt: InterviewPrompt,
    context: TargetContext,
) -> list[str]:
    """Check D's prompt structure and source metadata consistency."""
    issues: list[str] = []

    if not isinstance(prompt, InterviewPrompt):
        return [
            f"D output: expected InterviewPrompt, got {type(prompt).__name__}."
        ]

    if prompt.job_id != context.job.job_id:
        issues.append(
            f"D prompt job_id {prompt.job_id!r} does not match "
            f"target job_id {context.job.job_id!r}."
        )

    if not prompt.question.strip():
        issues.append("D prompt: question is empty.")

    if (
        prompt.source_kind == QuestionSource.COMPANY
        and not prompt.source_url
    ):
        issues.append(
            "D prompt: company_source has no source_url; manual review is needed."
        )

    return issues
