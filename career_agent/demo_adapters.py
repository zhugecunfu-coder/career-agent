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
        opening_answer, follow_up_answer = self._reference_answers(context)
        response = answer.casefold().replace("’", "'").rstrip(".!?。！？")
        unsure = response in {
            "i don't know", "i do not know", "i don't know yet", "not sure", "不知道", "我不知道",
        }
        if prompt == self.question(context):
            return InterviewAssessment(
                feedback=(
                    "Use the reference answer to practice naming a specific first step."
                    if unsure else "Name a specific check and explain how its result would guide your next step."
                ),
                follow_up="What data quality issue would you check first, and how would you detect it?",
                reference_answer=opening_answer,
            )
        return InterviewAssessment(
            feedback=(
                "Start by naming one data quality issue, then describe a check that could reveal it."
                if unsure else "Explain what you would do after detecting the issue."
            ),
            reference_answer=follow_up_answer,
        )

    @staticmethod
    def _reference_answers(context: TargetContext) -> tuple[str, str]:
        if context.job.job_id == DEMO_MATCHES[0].job.job_id:
            return (
                "I'd compare the dashboard totals with the source sales table for the same week and filters. "
                "I'd test the joins and date boundaries on a small sample before trusting the report.",
                "I'd first check whether a join duplicated sales rows and inflated weekly revenue. "
                "If the query should return one row per order line, I'd group by order line ID and look "
                "for IDs that appear more than once, then reconcile the weekly total with the source table.",
            )
        if context.job.job_id == DEMO_MATCHES[1].job.job_id:
            return (
                "I'd define the allowed values for each survey field, then use pandas to flag missing "
                "responses, out-of-range values, and answers that contradict the survey's skip rules. "
                "I'd review the flagged rows against the survey instructions.",
                "I'd check for contradictory answers first. If a respondent selected 'No' for eligibility "
                "but still answered a question reserved for eligible respondents, I'd flag that row using "
                "a pandas Boolean mask and verify the skip rule before making any corrections.",
            )
        fact = context.profile.facts[0]
        return (
            f"I'd start with this confirmed experience: {fact.text} "
            "I'd explain my role in it and connect a specific action I took to a requirement in the job description.",
            "I'd start by checking for missing values in fields the task depends on. I'd count missing "
            "values by field, then inspect a few affected records before deciding how to handle them.",
        )
