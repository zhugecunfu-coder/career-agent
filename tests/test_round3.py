import pytest
from career_agent.contracts import Job
from career_agent.matching_policy import MatchingPolicy, PRESETS
from team_job_search import SingaporeJobMatcher
from test_job_matcher import profile

class Source:
    def fetch(self):
        return (
            Job('a','A','Junior Data Analyst','Singapore, Jurong East','SQL Python pandas. SGD 4000 per month.','https://example.com/a'),
            Job('b','B','Junior Data Analyst','Singapore, Central','SQL Python pandas. SGD 6000 per month.','https://example.com/b'),
            Job('c','C','Product Manager','Singapore','SGD 9000 per month.','https://example.com/c'),
            Job('d','D','Junior Data Analyst','Singapore','SQL Python pandas.','https://example.com/d'),
        )

def test_priority_changes_order():
    m = SingaporeJobMatcher(Source())
    m.configure_ranking(MatchingPolicy.preset('salary', target_salary=6000))
    assert m.search(profile())[0].job.job_id == 'b'
    m.configure_ranking(MatchingPolicy.preset('location', preferred_area='Jurong East', target_salary=6000))
    assert m.search(profile())[0].job.job_id == 'a'
    assert m.diagnostics['role'] == 1
    assert m.diagnostics['eligible'] == 3

def test_unknown_salary():
    m = SingaporeJobMatcher(Source())
    m.configure_ranking(MatchingPolicy.preset('salary', target_salary=6000))
    d = next(x for x in m.search(profile()) if x.job.job_id == 'd')
    assert 'monthly_salary_sgd' in d.unknown_fields
    assert any(x.startswith('薪酬匹配：0/40') for x in d.match_reasons)

@pytest.mark.parametrize('mode', PRESETS)
def test_score_sum(mode):
    m = SingaporeJobMatcher(Source())
    m.configure_ranking(MatchingPolicy.preset(mode))
    for x in m.search(profile()):
        import re
        nums = [int(re.search(r'：(\d+)/', r).group(1)) for r in x.match_reasons[:6]]
        assert nums[0] == sum(nums[1:]) <= 100

def test_invalid_weights():
    with pytest.raises(ValueError):
        MatchingPolicy('custom', (10,20,30,40,50))
