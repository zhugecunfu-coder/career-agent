import pytest
from career_agent.contracts import Job
from career_agent.matching_policy import MatchingPolicy
from career_agent.__main__ import _ranking
from team_job_search import SingaporeJobMatcher
from test_job_matcher import profile

class Source:
    def fetch(self):
        return tuple(Job(str(i), str(i), 'Junior Data Analyst', loc, 'SQL Python. Fresh graduates welcome.', 'https://example.com/'+str(i)) for i, loc in enumerate(['Location not specified','Singapore','London']))

def test_unknown_location_retained_without_fabrication():
    m = SingaporeJobMatcher(Source())
    results = m.search(profile())
    assert {x.job.job_id for x in results} == {'0','1'}
    unknown = next(x for x in results if x.job.job_id == '0')
    assert unknown.job.location == 'Location not specified'
    assert 'location' in unknown.unknown_fields
    assert m.diagnostics['location_unknown_eligible'] == 1
    assert m.diagnostics['location_rejected_samples'] == ['London']

def test_salary_floor():
    m = SingaporeJobMatcher(Source())
    m.configure_ranking(MatchingPolicy.preset('salary', target_salary=1000))
    with pytest.raises(ValueError, match='minimum acceptable'):
        m.search(profile())
    MatchingPolicy.preset('salary', target_salary=3500).validate_minimum(3500)

def test_cli_invalid_salary_preserves_policy(monkeypatch, capsys):
    m = SingaporeJobMatcher(Source())
    answers = iter(['', '1000'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    _ranking(m, 'salary', 3500)
    assert m.policy.mode == 'classic'
    assert 'minimum acceptable' in capsys.readouterr().out
