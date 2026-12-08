from pathlib import Path

from career_agent.contracts import CandidateFact, ConfirmedProfile, JobPreferences
from career_agent.job_sources import JsonJobSource
from team_job_search import SingaporeJobMatcher


def profile(**overrides):
    preferences = {
        "role": "Junior Data Analyst", "location": "Singapore",
        "minimum_monthly_salary_sgd": 3500, "needs_visa_sponsorship": None,
    }
    preferences.update(overrides)
    return ConfirmedProfile(
        candidate_id="test-candidate",
        facts=(
            CandidateFact("F01", "Built a SQL dashboard and wrote SQL queries.", "Built a SQL dashboard for a university project."),
            CandidateFact("F02", "Cleaned survey data using Python and pandas.", "Used Python and pandas to clean survey data."),
        ),
        preferences=JobPreferences(**preferences),
    )


def test_mock_search_returns_ranked_singapore_jobs_and_contract_shape():
    source = JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")
    matches = SingaporeJobMatcher(source).search(profile())
    assert matches
    assert len(matches) <= 10
    assert matches[0].job.job_id == "mock-sg-data-analyst-001"
    assert all(m.job.location.lower().find("singapore") >= 0 for m in matches)
    assert all(m.job.source_url.startswith("https://") for m in matches)
    assert all(isinstance(m.match_reasons, tuple) for m in matches)


def test_unknown_salary_is_not_fabricated_or_filtered_out():
    matches = SingaporeJobMatcher(JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")).search(profile())
    assert matches
    assert "monthly_salary_sgd" in matches[0].unknown_fields
    assert any("无法判断" in gap for gap in matches[0].gaps)


def test_non_singapore_location_is_excluded():
    matches = SingaporeJobMatcher(JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")).search(profile(location="London"))
    assert matches == ()


def test_skill_evidence_is_traced_to_confirmed_fact_ids():
    matches = SingaporeJobMatcher(JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")).search(profile())
    assert any("F01" in reason or "F02" in reason for reason in matches[0].match_reasons)


def test_synonyms_map_cv_wording_to_jd_skill_without_fabricating_new_facts():
    matches = SingaporeJobMatcher(JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")).search(profile())
    first = matches[0]
    # CV says "cleaned ... survey data" while JD says "data cleaning".
    assert "data cleaning" not in " ".join(first.gaps)
    assert any("data cleaning" in reason for reason in first.match_reasons)
    assert any("F02" in reason for reason in first.match_reasons)


def test_salary_unknown_is_explicitly_classified_as_unknown_not_qualified():
    matches = SingaporeJobMatcher(JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")).search(profile())
    first = matches[0]
    assert "monthly_salary_sgd" in first.unknown_fields
    assert any("薪资资格：未知" in reason for reason in first.match_reasons)
    assert any("SGD 3,500/月" in gap for gap in first.gaps)


def test_known_salary_below_minimum_is_excluded_and_meeting_salary_is_labelled():
    from career_agent.contracts import Job

    class SalarySource:
        def fetch(self):
            return (
                Job("low", "Low Co", "Junior Data Analyst", "Singapore", "SQL, Python. Salary SGD 3,000 per month.", "https://example.com/low"),
                Job("ok", "OK Co", "Junior Data Analyst", "Singapore", "SQL, Python. Salary SGD 4,000 per month.", "https://example.com/ok"),
            )

    matches = SingaporeJobMatcher(SalarySource()).search(profile())
    assert [match.job.job_id for match in matches] == ["ok"]
    assert any("薪资资格：符合" in reason for reason in matches[0].match_reasons)


def test_score_explanation_sums_to_reported_score():
    matches = SingaporeJobMatcher(JsonJobSource(Path(__file__).parents[1] / "career_agent/data/singapore_jobs.json")).search(profile())
    for match in matches:
        score = int(match.match_reasons[0].split("：")[1].split("/")[0])
        role = int(next(x for x in match.match_reasons if x.startswith("职位名称匹配：")).split("：")[1].split("/")[0])
        skill = int(next(x for x in match.match_reasons if x.startswith("已确认技能匹配：") or x.startswith("技能匹配：")).split("：")[1].split("/")[0])
        location = 15
        experience = int(next(x for x in match.match_reasons if x.startswith("经验/级别匹配：")).split("：")[1].split("/")[0])
        assert score == role + skill + location + experience


def test_unrelated_titles_are_excluded_even_if_description_mentions_candidate_skills():
    from career_agent.contracts import Job
    class Source:
        def fetch(self):
            return (Job("pm", "GovTech", "Product Manager, Platform.AI", "Singapore",
                        "Python, SQL, dashboards and data analysis are useful.", "https://example.com/pm"),)
    assert SingaporeJobMatcher(Source()).search(profile()) == ()


def test_senior_roles_are_excluded_for_junior_target():
    from career_agent.contracts import Job
    class Source:
        def fetch(self):
            return (Job("senior", "GovTech", "Senior Data Analyst", "Singapore",
                        "SQL, Python, pandas. Requires 7+ years experience.", "https://example.com/senior"),)
    assert SingaporeJobMatcher(Source()).search(profile()) == ()


def test_cross_platform_duplicate_same_agency_and_title_is_collapsed():
    from career_agent.contracts import Job
    class Source:
        def fetch(self):
            return (
                Job("careersgov:hrp:123", "GovTech", "Junior Data Analyst", "Singapore", "SQL Python", "https://example.com/a"),
                Job("greenhouse:govtech:456", "GovTech", "Junior Data Analyst", "Singapore", "SQL Python", "https://example.com/b"),
            )
    matches = SingaporeJobMatcher(Source()).search(profile())
    assert len(matches) == 1
