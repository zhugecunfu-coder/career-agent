# Career Agent — Evaluation Module

## Purpose

This module provides initial structural checks and deterministic metric
calculations for the Career Agent capstone. It is designed to remain separate
from teammates' B, C and D implementations.

## Files

- `__init__.py`: exposes the public evaluation functions.
- `validators.py`: checks the shared data contracts used by B, C and D.
- `metrics.py`: calculates simple metrics from observations already collected.

## Dependencies and compatibility

The validators import data classes from `career_agent.contracts`. Run Python
commands from the repository root so that the `career_agent` package can be
imported. The project's own Python version must support the syntax used by its
existing codebase.

No additional third-party package is required by these two modules.

## Example: validate B output

```python
from evaluation import validate_job_matches

matches = matcher.search(profile)
issues = validate_job_matches(matches)

if issues:
    for issue in issues:
        print(issue)
else:
    print("B output passed structural checks.")
```

## Example: validate C output

```python
from evaluation import validate_material_draft

draft = materials.generate(context)
issues = validate_material_draft(draft, context)

for issue in issues:
    print(issue)
```

## Example: validate D output

```python
from evaluation import validate_interview_prompt

prompt = interviews.question(context)
issues = validate_interview_prompt(prompt, context)

for issue in issues:
    print(issue)
```

## Example: calculate metrics

```python
from evaluation import (
    calculate_mean_rating,
    calculate_keyword_coverage,
    calculate_fabrication_rate,
    calculate_grounding_rate,
)

mean_fit = calculate_mean_rating([4, 5, 3, 4])
keyword_coverage = calculate_keyword_coverage(8, 10)
fabrication_rate = calculate_fabrication_rate(1, 20)
grounding_rate = calculate_grounding_rate(6, 8)
```

These example values are illustrative only, not project results.

## Important limitations

- Structural validation does not prove semantic correctness.
- A valid `fact_id` does not prove that the CV sentence is supported by that fact.
- A non-empty URL does not prove that the source is genuine or relevant.
- The module does not collect data, call external APIs, run adapters, or create
  the final evaluation report.
- Human review remains necessary for blind CV ratings, fabrication assessment,
  job-fit ratings and source verification.
