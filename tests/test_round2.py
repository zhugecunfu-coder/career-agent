import pytest
from career_agent.contracts import Job
from career_agent.job_sources import CareersGovGitHubSource
from team_job_search import SingaporeJobMatcher, _minimum_years, _requirement_skills
from test_job_matcher import profile

@pytest.mark.parametrize('title', ['Data Engineer, Data Practice','Data Engineer (MSF)','Software Engineering, Ministry of Education (Data Programme)','Product Manager, Data Programme (MOE)','Designer, Data Programme','Threat Intelligence Analyst'])
def test_log_false_positives(title):
    class Source:
        def fetch(self):
            return (Job('x','GovTech',title,'Singapore','SQL Python pandas','https://example.com/x'),)
    assert SingaporeJobMatcher(Source()).search(profile()) == ()

@pytest.mark.parametrize('description', ['Minimum 3-5 years of experience','at least 5–8 years of relevant professional experience','3+ years of professional experience','Experience: 4 - 6 years, 7 - 9 years'])
def test_experience_gate(description):
    class Source:
        def fetch(self):
            return (Job('x','GovTech','Data Analyst','Singapore',description,'https://example.com/x'),)
    assert SingaporeJobMatcher(Source()).search(profile()) == ()

def test_html_and_optional_skills():
    job, = CareersGovGitHubSource._normalize([{'platform':'greenhouse','jobId':'1','jobTitle':'Junior Data Analyst','location':'Singapore','jobDescription':'<p>Requirements: SQL &amp; Python</p><p>Tableau is preferred.</p>'}])
    assert job.description == 'Requirements: SQL & Python\nTableau is preferred.'
    assert _requirement_skills(job.description) == ({'sql','python'},{'tableau'})
    assert _minimum_years('3 years of experience preferred') is None

def test_citizenship_unknown():
    class Source:
        def fetch(self):
            return (Job('x','GovTech','Junior Data Analyst','Singapore','SQL. Applicant must be a Singapore Citizen.','https://example.com/x'),)
    match, = SingaporeJobMatcher(Source()).search(profile())
    assert 'citizenship_eligibility' in match.unknown_fields
