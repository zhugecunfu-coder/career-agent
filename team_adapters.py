"""Teammate adapters loaded with `python -m career_agent --integration team_adapters`.

B (job search): SingaporeJobMatcher (Careers@Gov / mock).
C (materials):  EvidenceMaterials from career_agent.materials.
D (interview):  InterviewEngine over the manually imported question bank.
"""

from pathlib import Path

from career_agent.interview import InterviewEngine, ManualImportSource, QuestionBank
from career_agent.interview.evaluator import LLMAnswerEvaluator
from career_agent.materials import materials  # noqa: F401  (exported for the workflow)

QUESTION_FILE = Path(__file__).resolve().parent / "data" / "manual_questions.json"


def build_interviews(extra_sources=()) -> InterviewEngine:
    """The team's interview engine. Tests and tools can add more question sources."""
    return InterviewEngine(
        QuestionBank([ManualImportSource.from_json(QUESTION_FILE), *extra_sources]),
        LLMAnswerEvaluator(),  # OpenAI judges the answer when configured, otherwise the rules do
        question_count=4,
        max_follow_ups=1,  # one follow-up per question keeps a round short enough to finish
    )


interviews = build_interviews()

from team_job_search import matcher  # noqa: F401  (exported for the workflow)
#
# D: a source whose terms allow automated access can be added to the bank as
#     PublicApiSource(
#         "Source name",
#         "https://api.example.org/questions?company={company}&role={role}",
#         mapper,  # turns the JSON payload into QuestionRecord objects
#         terms_reviewed=True,
#     )
