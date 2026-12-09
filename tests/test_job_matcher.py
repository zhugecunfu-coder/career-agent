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


def _software_profile():
    from dataclasses import replace
    base = profile()
    return replace(base, preferences=replace(base.preferences, role="Software Engineer"))


def _score(match):
    return int(match.match_reasons[0].split("：")[1].split("/")[0])


def test_one_recognised_skill_is_not_full_skill_marks():
    from career_agent.contracts import Job
    class Source:
        def fetch(self):
            return (Job("se", "GovTech", "Software Engineer", "Singapore",
                        "Build services in Python.", "https://example.com/se"),)
    (match,) = SingaporeJobMatcher(Source()).search(_software_profile())
    skill = next(x for x in match.match_reasons if x.startswith("已确认技能匹配："))
    assert skill.startswith("已确认技能匹配：12/35")  # 1 of 1 skill, counted over at least 3
    assert _score(match) < 80


def test_senior_titles_rank_below_entry_titles():
    from career_agent.contracts import Job
    from team_job_search import SENIOR_TITLE_NOTE
    class Source:
        def fetch(self):
            text = "Build services in Python and SQL."
            return (Job("staff", "GovTech", "Staff Software Engineer", "Singapore", text, "https://example.com/staff"),
                    Job("either", "GovTech", "Senior/ Software Engineer", "Singapore", text, "https://example.com/either"),
                    Job("junior", "GovTech", "Junior Software Engineer", "Singapore", text, "https://example.com/junior"))
    matches = SingaporeJobMatcher(Source()).search(_software_profile())
    assert [m.job.job_id for m in matches] == ["junior", "either", "staff"]
    staff = matches[-1]
    assert any(SENIOR_TITLE_NOTE in r for r in staff.match_reasons)
    assert any("经验/级别匹配：0/10" in r for r in staff.match_reasons)


def _matches_for(role, *titles, text="Build services in Python and SQL."):
    from dataclasses import replace
    from career_agent.contracts import Job
    class Source:
        def fetch(self):
            return tuple(Job(t, "GovTech", t, "Singapore", text, f"https://example.com/{i}") for i, t in enumerate(titles))
    base = profile()
    return SingaporeJobMatcher(Source(), max_results=50).search(
        replace(base, preferences=replace(base.preferences, role=role)))


def _role_points(match):
    return int(next(x for x in match.match_reasons if x.startswith("职位名称匹配：")).split("：")[1].split("/")[0])


def test_close_titles_get_partial_role_points_and_unrelated_ones_are_dropped():
    matches = {m.job.title: _role_points(m) for m in _matches_for(
        "Cloud Engineer", "Cloud Platform Engineer", "DevOps Engineer", "Assistant Director (Cloud Platforms)", "Accountant")}
    assert matches == {"Cloud Platform Engineer": 40, "DevOps Engineer": 30}


def test_manager_titles_that_mention_developers_are_not_software_jobs():
    titles = {m.job.title for m in _matches_for(
        "Software Engineer", "Full Stack Developer", "Principal Product Manager, Developer Productivity")}
    assert titles == {"Full Stack Developer"}


def test_senior_title_keeps_part_of_the_role_points():
    (match,) = _matches_for("Data Engineer", "Senior Data Engineer")
    assert _role_points(match) == 30
    assert any("高级职位按 75% 计" in r for r in match.match_reasons)


def test_software_skills_are_recognised_and_reports_to_is_not_a_skill():
    from team_job_search import _extract_skills
    text = "Reports to the lead. Uses React, TypeScript, Docker, Kubernetes on AWS with CI/CD and C++."
    assert _extract_skills(text) == {"react", "typescript", "docker", "kubernetes", "aws", "ci/cd", "c++"}
    assert "reporting" in _extract_skills("Prepared weekly reports for the team.")
