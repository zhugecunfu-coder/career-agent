"""Small, deterministic metrics for Career Agent evaluation.

All functions operate on already-collected observations. They do not fetch
jobs, call an LLM, rate CVs, or verify URLs.
"""


def calculate_mean_rating(ratings: list[int | float]) -> float:
    """Return the arithmetic mean of 1–5 ratings."""
    if not ratings:
        raise ValueError("ratings must contain at least one value")
    if any(not 1 <= rating <= 5 for rating in ratings):
        raise ValueError("every rating must be between 1 and 5")
    return sum(ratings) / len(ratings)


def calculate_keyword_coverage(
    matched_keywords: int,
    total_relevant_keywords: int,
) -> float:
    """Return keyword coverage as a percentage from 0 to 100."""
    if total_relevant_keywords <= 0:
        raise ValueError("total_relevant_keywords must be greater than zero")
    if not 0 <= matched_keywords <= total_relevant_keywords:
        raise ValueError(
            "matched_keywords must be between zero and total_relevant_keywords"
        )
    return matched_keywords / total_relevant_keywords * 100


def calculate_fabrication_rate(
    unsupported_lines: int,
    total_cv_lines: int,
) -> float:
    """Return unsupported CV-line rate as a percentage.

    'Unsupported' must be determined by the evidence review, not by this
    function. This function only calculates the rate from supplied counts.
    """
    if total_cv_lines <= 0:
        raise ValueError("total_cv_lines must be greater than zero")
    if not 0 <= unsupported_lines <= total_cv_lines:
        raise ValueError(
            "unsupported_lines must be between zero and total_cv_lines"
        )
    return unsupported_lines / total_cv_lines * 100


def calculate_grounding_rate(
    verified_questions: int,
    total_questions: int,
) -> float:
    """Return the percentage of questions with independently verified sources."""
    if total_questions <= 0:
        raise ValueError("total_questions must be greater than zero")
    if not 0 <= verified_questions <= total_questions:
        raise ValueError(
            "verified_questions must be between zero and total_questions"
        )
    return verified_questions / total_questions * 100
