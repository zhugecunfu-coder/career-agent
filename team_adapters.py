"""Teammate adapters loaded with `python -m career_agent --integration team_adapters`.

B (job search): not exported yet, so the workflow falls back to the sample matcher.
C (materials):  EvidenceMaterials from career_agent.materials.
D (interview):  InterviewEngine over the manually imported question bank.
"""

from pathlib import Path

from career_agent.interview import InterviewEngine, ManualImportSource, QuestionBank
from career_agent.materials import materials  # noqa: F401  (exported for the workflow)

QUESTION_FILE = Path(__file__).resolve().parent / "data" / "manual_questions.json"

interviews = InterviewEngine(
    QuestionBank([ManualImportSource.from_json(QUESTION_FILE)]),
    question_count=4,
    max_follow_ups=2,
)

# B: export the real job search here once it is ready, for example
#     from career_agent.job_search import matcher
#
# D: a source whose terms allow automated access can be added to the bank as
#     PublicApiSource(
#         "Source name",
#         "https://api.example.org/questions?company={company}&role={role}",
#         mapper,  # turns the JSON payload into QuestionRecord objects
#         terms_reviewed=True,
#     )
