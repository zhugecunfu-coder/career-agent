"""Deterministic adapters and synthetic fixtures for the first integration milestone."""

from .contracts import (
    AdapterError,
    CandidateFact,
    ConfirmedProfile,
    DraftLine,
    InterviewAssessment,
    InterviewPrompt,
    Job,
    JobMatch,
    JobPreferences,
    MaterialDraft,
    QuestionSource,
    TargetContext,
)


DEMO_FACTS = (
    CandidateFact(
        "F01",
        "Built a SQL dashboard for a university retail analytics project.",
        "Built a SQL dashboard for a university retail analytics project.",
    ),
    CandidateFact(
        "F02",
        "Cleaned and reconciled survey data with Python and pandas.",
        "Cleaned and reconciled survey data with Python and pandas.",
    ),
)
DEMO_CV = "Jordan Tan\nUniversity projects\n" + "\n".join(
    f"- {fact.source_excerpt}" for fact in DEMO_FACTS
)
DEMO_PROFILE = ConfirmedProfile(
    candidate_id="demo-candidate",
    facts=DEMO_FACTS,
    preferences=JobPreferences(
        role="Junior Data Analyst", location="Singapore", minimum_monthly_salary_sgd=3500
    ),
)

DEMO_MATCHES = (
    JobMatch(
        job=Job(
            job_id="demo-sg-retail-001",
            company="Example Retail Analytics",
            title="Junior Data Analyst",
            location="Singapore",
            description=(
                "Maintain weekly retail dashboards, write SQL queries for sales reporting "
                "and validate data in Python. University projects are accepted as experience. "
                "Familiarity with stakeholder presentations is desirable."
            ),
            source_url="https://example.com/jobs/demo-sg-retail-001",
        ),
        match_reasons=("SQL dashboard project (F01)", "Python data cleaning (F02)"),
        gaps=("Stakeholder presentation experience is unconfirmed.",),
        unknown_fields=("monthly_salary_sgd", "visa_sponsorship"),
    ),
    JobMatch(
        job=Job(
            job_id="demo-sg-ops-002",
            company="Example Operations Lab",
            title="Junior Operations Data Analyst",
            location="Singapore",
            description=(
                "Clean survey data and investigate inconsistencies with Python and pandas. "
                "Produce weekly summaries for operations. Experience with a BI platform is desirable."
            ),
            source_url="https://example.com/jobs/demo-sg-ops-002",
        ),
        match_reasons=("Python and pandas survey data cleaning (F02)",),
        gaps=("BI platform experience is unconfirmed.",),
        unknown_fields=("monthly_salary_sgd", "visa_sponsorship"),
    ),
)


class DemoJobMatcher:
    def search(self, profile: ConfirmedProfile) -> tuple[JobMatch, ...]:
        if profile != DEMO_PROFILE:
            raise AdapterError("The demo matcher supports the synthetic profile.")
        return DEMO_MATCHES


class DemoMaterials:
    def generate(self, context: TargetContext) -> MaterialDraft:
        fact = context.profile.facts[0]
        if context.profile == DEMO_PROFILE and context.job.job_id == DEMO_MATCHES[1].job.job_id:
            fact = DEMO_PROFILE.facts[1]
        return MaterialDraft(
            job_id=context.job.job_id,
            resume=(DraftLine(fact.text, (fact.fact_id,)),),
            cover_letter=(
                DraftLine(
                    f"I'm applying for the {context.job.title} role at {context.job.company}. "
                    f"Relevant experience from my profile: {fact.text}",
                    (fact.fact_id,),
                ),
            ),
            pending_items=("Review the draft before submitting it.",),
        )


class DemoInterviews:
    def question(self, context: TargetContext) -> InterviewPrompt:
        if context.job.job_id == DEMO_MATCHES[0].job.job_id:
            question = "How would you validate a SQL query used in a weekly retail dashboard?"
        elif context.job.job_id == DEMO_MATCHES[1].job.job_id:
            question = "How would you find inconsistent answers in a survey dataset using pandas?"
        else:
            question = f"Which experience from your profile best prepares you for {context.job.title}?"
        return InterviewPrompt(context.job.job_id, question, QuestionSource.GENERAL)

    def assess(
        self, context: TargetContext, prompt: InterviewPrompt, answer: str
    ) -> InterviewAssessment:
        if prompt == self.question(context):
            return InterviewAssessment(
                "Name a specific check and explain how its result would guide your next step.",
                "What data quality issue would you check first, and how would you detect it?",
            )
        return InterviewAssessment("Explain what you would do after detecting the issue.")
